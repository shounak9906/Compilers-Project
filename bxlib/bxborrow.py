# --------------------------------------------------------------------
import contextlib as cl
import dataclasses as dc

from typing import Optional as Opt

from .bxast    import *
from .bxerrors import Reporter
from .bxtac    import TAC, TACProc, is_temp
from .bxcfg    import CFG
from .bxssa    import uses, defs
from .bxdfopt  import liveness

# ====================================================================
# Borrow checking for BX
#
# Part 1 checks the typed syntax tree. Part 2 checks the TAC instructions.
# Both use the course Reporter to show errors and return True on success.

# --------------------------------------------------------------------
# Part 1: lexical borrow checking
def lexical(prgm: Program, reporter: Reporter, aliasing: bool = True) -> bool:
    """Check BX borrows. With aliasing=False, only check lifetimes."""
    from .bxscope import Scope

    @dc.dataclass(eq=False)
    class Variable:
        name: str
        depth: int

    scope = Scope()

    def declare(name):
        # A fresh object keeps an inner x distinct from an outer x.
        var = Variable(name.value, len(scope.vars) - 1)
        scope.push(var.name, var)
        return var

    # Each entry is (holder, (target, mutable, source_position)).
    # A None holder is a temporary borrow for a call.
    # A direct write or &mut needs exclusive access. A read or & can share.
    def access(node, var, exclusive, action, loans):
        for holder, (target, mutable, start) in loans:
            if aliasing and target is var and (exclusive or mutable):
                owner = f"'{holder.name}'" if holder is not None else "a call argument"
                mode = "mutably borrowed" if mutable else "borrowed"
                message = f"cannot {action} '{var.name}': {mode} by {owner} (line {start[0]})"
                reporter(message, node.position)
                return

    def block(body, loans, parameters=()):
        with scope.in_subscope():
            for names, _ in parameters:
                for name in names:
                    declare(name)
            for stmt in body:
                visit(stmt, loans)
            leaving = set(scope.vars[-1].values())
            # A legal loan's target always lives at least as long as its holder.
            loans -= {pair for pair in loans if pair[0] in leaving}

    def visit(node, loans):
        """Check a node. Only a reference value returns borrows to its caller."""
        match node:
            case AddrOfExpression(name, mutable):
                var = scope[name.value]
                action = "mutably borrow" if mutable else "borrow"
                access(node, var, mutable, action, loans)
                start = node.position.start if node.position else ("?", 0)
                return {(var, mutable, start)}

            case VarExpression(name):
                var = scope[name.value]
                if isinstance(node.type_, RefType):
                    # A copy holds the same borrow as the original reference.
                    return {borrow for holder, borrow in loans if holder is var}
                access(node, var, False, "read", loans)

            case VarDeclStatement(name, rhs, _) | AssignStatement(name, rhs):
                # Evaluate the right side before a new name appears or a write occurs.
                borrows = visit(rhs, loans)
                if isinstance(node, VarDeclStatement):
                    var = declare(name)
                else:
                    var = scope[name.value]
                    access(node, var, True, "assign to", loans)
                for borrow in borrows:
                    target, _, start = borrow
                    if target.depth > var.depth:
                        message = f"'{var.name}' would outlive '{target.name}' (borrow on line {start[0]})"
                        reporter(message, rhs.position)
                    else:
                        loans.add((var, borrow))

            case CallExpression(_, args):
                # Only this call sees these loans. Check its arguments from left to right.
                during = loans.copy()
                for arg in args:
                    borrows = visit(arg, during)
                    during |= {(None, borrow) for borrow in borrows}

            case OpAppExpression(_, args):
                for arg in args:
                    visit(arg, loans)
            case (PrintExpression(arg) | ExprStatement(arg) |
                  StoreStatement(_, arg) | ReturnStatement(arg)):
                visit(arg, loans)

            case BlockStatement(body):
                block(body, loans)
            case IfStatement(test, then_branch, else_branch):
                visit(test, loans)
                # Each branch starts with the same incoming loans.
                then_loans = loans.copy()
                visit(then_branch, then_loans)
                visit(else_branch, loans)
                loans |= then_loans
            case WhileStatement(test, body):
                # A loan stored in an outer variable may reach the next iteration.
                while True:
                    before = loans.copy()
                    visit(test, loans)
                    visit(body, loans)
                    if before == loans or not checkpoint:
                        break

        # Literals, *r, break, continue, and an absent child carry no reference.
        return set()

    with reporter.checkpoint() as checkpoint:
        for decl in prgm:
            if isinstance(decl, GlobVarDecl):
                declare(decl.name)
        for proc in prgm:
            if isinstance(proc, ProcDecl):
                block(proc.body.body, set(), proc.arguments)
        return bool(checkpoint)

# --------------------------------------------------------------------
class Loan :
    def __init__(self, instr, var, mutable, holders) : 
        self.instr : TAC = instr
        self.var : str = var
        self.mutable : bool = mutable
        self.holders : set[str] = holders

def nll(proc: TACProc, reporter: Reporter) -> bool:
    """The non-lexical borrow checker, on the control flow graph of
    one TAC procedure (part 2).

    Every `addr` instruction creates a loan, held by its result and
    by the temporaries copied from it; a loan is active wherever one
    of its holders is live. Positions come from `instr.position`, the
    names of the variables from `proc.names`."""

    with reporter.checkpoint() as checkpoint :
        cfg = CFG.of_tac(proc.body)

        loans = []
        for block in cfg.blocks.values() :
            for instr in block.body :
                if instr.opcode == 'addr' :
                    borrowed_var, borrow_type = instr.arguments
                    loans.append(Loan(instr, borrowed_var, int(borrow_type), {instr.result}))

        flag = True
        while flag :
            flag = False
            for block in cfg.blocks.values() :
                for instr in block.body :
                    for loan in loans :
                        if instr.opcode == 'copy' and instr.arguments[0] in loan.holders :
                            if instr.result not in loan.holders :
                                loan.holders.add(instr.result)
                                flag = True

        livein, _ = liveness(cfg)
        for block in cfg.blocks.values() :
            for instr in block.body :
                if instr.opcode == 'addr' :
                    borrowed_var, borrow_type = instr.arguments
                    current_live_in = livein[instr]

                    for loan in loans :
                        if loan.var != borrowed_var : continue
                        if borrow_type :
                            if any(holder in current_live_in for holder in loan.holders) :
                                # Here we sort so that it is deterimistic.
                                named = sorted(h for h in loan.holders if h in current_live_in and h in proc.names)
                                if named :
                                    reporter(f"cannot assign to or mutably borrow '{proc.names[borrowed_var]}': it is borrowed by '{proc.names[named[0]]}' (line {loan.instr.position.start[0]})", instr.position)
                                else : 
                                    reporter(f"cannot assign to or mutably borrow '{proc.names[borrowed_var]}': it is borrowed by a call argument (line {loan.instr.position.start[0]})", instr.position)

                                break 
                        else :
                            if loan.mutable and any(holder in current_live_in for holder in loan.holders) :
                                named = sorted(h for h in loan.holders if h in current_live_in and h in proc.names)
                                if named :
                                    reporter(f"cannot read '{proc.names[borrowed_var]}': it is mutably borrowed by '{proc.names[named[0]]}' (line {loan.instr.position.start[0]})", instr.position)
                                else :
                                    reporter(f"cannot read '{proc.names[borrowed_var]}': it is mutably borrowed by a call argument (line {loan.instr.position.start[0]})", instr.position)

                                break

        return bool(checkpoint)
