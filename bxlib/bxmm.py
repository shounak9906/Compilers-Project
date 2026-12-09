# --------------------------------------------------------------------
import contextlib as cl
import dataclasses as dc

from typing import Optional as Opt

from .bxast   import *
from .bxscope import Scope
from .bxtac   import *

# ====================================================================
# Typed maximal munch (bottom-up for integer expressions, top-down
# with labels for boolean expressions), one TAC procedure per BX
# procedure.

PRINTS = {                      # the runtime procedures for print()
    Type.INT : '@__bx_print_int',
    Type.BOOL: '@__bx_print_bool',
}

class MM:
    def __init__(self):
        self._counter = -1
        self._unit    = []
        self._tac     = None    # body of the procedure being lowered
        self._scope   = Scope()
        self._loops   = []
        self._pos     = None    # source position of the current statement
        self._names   = {}      # temporary -> source variable (debug info)
        self._pinned  = set()   # temporaries whose address is taken
        self._addressed = set() # declarations whose address is taken (ids of `Name`s)

    @staticmethod
    def mm(prgm: Program) -> TACUnit:
        mm = MM(); mm.for_program(prgm)
        return mm._unit

    def fresh_temporary(self) -> str:
        self._counter += 1
        return f'%{self._counter}'

    def fresh_label(self) -> str:
        self._counter += 1
        return f'%.L{self._counter}'

    def push(
            self,
            opcode     : str,
            *arguments : str | int,
            result     : Opt[str] = None,
    ):
        self._tac.append(TAC(opcode, list(arguments), result, position = self._pos))

    # ---- variables: a fresh temporary per declaration; variables
    # ---- whose address is taken live in memory (pinned), behind
    # ---- `addr` / `load` / `store`
    def declare(self, name: Name) -> str:
        temp = self.fresh_temporary()
        self._scope.push(name.value, temp)
        self._names[temp] = name.value
        if id(name) in self._addressed:
            self._pinned.add(temp)
        return temp

    def read_var(self, name: str) -> str:
        temp = self._scope[name]
        if temp in self._pinned:
            ref = self.fresh_temporary()
            self.push('addr', temp, 0, result = ref)
            value = self.fresh_temporary()
            self.push('load', ref, result = value)
            return value
        return temp

    def write_var(self, name: str, value: str):
        temp = self._scope[name]
        if temp in self._pinned:
            ref = self.fresh_temporary()
            self.push('addr', temp, 1, result = ref)
            self.push('store', ref, value)
        else:
            self.push('copy', value, result = temp)

    def push_label(self, label: str):
        self.push('label', label)

    @cl.contextmanager
    def in_loop(self, labels: tuple[str, str]):
        self._loops.append(labels)
        try:
            yield
        finally:
            self._loops.pop()

    # ---- programs, declarations & blocks
    def for_program(self, prgm: Program):
        # the global variables live in the outermost scope, as `@x`
        for decl in prgm:
            match decl:
                case GlobVarDecl(name, init, _):
                    match init:
                        case IntExpression(value):
                            pass
                        case BoolExpression(value):
                            value = int(value)
                        case _:
                            assert False, init
                    self._unit.append(TACVar(f'@{name.value}', value))
                    self._scope.push(name.value, f'@{name.value}')

        for decl in prgm:
            match decl:
                case ProcDecl(name, arguments, _, body):
                    self.for_procedure(name.value, arguments, body)

    def for_procedure(self, name: str, arguments, body: Statement):
        self._counter = -1
        self._tac     = []
        self._names   = {}
        self._pinned  = set()
        self._addressed = self.addressed(arguments, body)

        with self._scope.in_subscope():
            # the parameters are the named temporaries `%x`; a
            # parameter whose address is taken is copied to memory
            params = [f'%{pname.value}' for names, _ in arguments for pname in names]
            pnames = [pname for names, _ in arguments for pname in names]
            for pname, temp in zip(pnames, params):
                self._names[temp] = pname.value
                if id(pname) in self._addressed:
                    self._pos = pname.position
                    self.declare(pname)
                    self.write_var(pname.value, temp)
                else:
                    self._scope.push(pname.value, temp)
            self.for_statement(body)

        # a subroutine returns when it falls off its end; for a
        # function this `ret` is unreachable (every path returns)
        self.push('ret')
        self._unit.append(TACProc(f'@{name}', params, self._tac,
                                  names = self._names, pinned = self._pinned))

    @staticmethod
    def addressed(arguments, body: Statement) -> set[int]:
        """the declarations (parameters, `var`) whose address is taken
        (`&x`, `&mut x`) somewhere in the body, as the ids of their
        `Name` nodes. Scopes are resolved: shadowing declarations of
        the same name are told apart."""
        found  = set()
        scopes = [{pname.value: pname for names, _ in arguments for pname in names}]
        def lookup(name: str):
            for scope in reversed(scopes):
                if name in scope: return scope[name]
            return None             # a global: never addressed
        def visit(node):
            match node:
                case AddrOfExpression(name, _):
                    decl = lookup(name.value)
                    if decl is not None:
                        found.add(id(decl))
                case VarDeclStatement(name, init, _):
                    visit(init)     # lowered before the name is bound
                    scopes[-1][name.value] = name
                case BlockStatement(body):
                    scopes.append({})
                    for stmt in body: visit(stmt)
                    scopes.pop()
                case list():
                    for x in node: visit(x)
                case AST():
                    for f in dc.fields(node):
                        visit(getattr(node, f.name))
        visit(body)
        return found

    def for_block(self, block: Block):
        with self._scope.in_subscope():
            for stmt in block:
                self.for_statement(stmt)

    # ---- statements
    def for_statement(self, stmt: Statement):
        self._pos = stmt.position
        match stmt:
            case VarDeclStatement(name, init, _):
                # lower the initializer first: it may read a variable
                # of an enclosing scope that the declaration shadows
                temp = self.for_expression(init)
                self._pos = stmt.position
                self.declare(name)
                self.write_var(name.value, temp)

            case AssignStatement(lhs, rhs):
                temp = self.for_expression(rhs)
                self._pos = stmt.position
                self.write_var(lhs.value, temp)

            case StoreStatement(name, rhs):
                temp = self.for_expression(rhs)
                self._pos = stmt.position
                self.push('store', self.read_var(name.value), temp)

            case ExprStatement(expression):
                self.for_expression(expression)

            case ReturnStatement(expr):
                if expr is None:
                    self.push('ret')
                else:
                    self.push('ret', self.for_expression(expr))

            case BlockStatement(body):
                self.for_block(body)

            case IfStatement(condition, then, else_):
                tlabel = self.fresh_label()
                flabel = self.fresh_label()
                olabel = self.fresh_label()

                self.for_bexpression(condition, tlabel, flabel)
                self.push_label(tlabel)
                self.for_statement(then)
                self.push('jmp', olabel)
                self.push_label(flabel)
                if else_ is not None:
                    self.for_statement(else_)
                self.push_label(olabel)

            case WhileStatement(condition, body):
                clabel = self.fresh_label()
                blabel = self.fresh_label()
                olabel = self.fresh_label()

                with self.in_loop((clabel, olabel)):
                    self.push_label(clabel)
                    self.for_bexpression(condition, blabel, olabel)
                    self.push_label(blabel)
                    self.for_statement(body)
                    self.push('jmp', clabel)
                    self.push_label(olabel)

            case ContinueStatement():
                self.push('jmp', self._loops[-1][0])

            case BreakStatement():
                self.push('jmp', self._loops[-1][1])

            case _:
                assert False, stmt

    # ---- expressions, as values (bottom-up)
    def for_expression(self, expr: Expression) -> Opt[str]:
        # calls (and print) are lowered the same way whatever their
        # type: all the arguments are evaluated first, then passed
        # with `param`, then the call is made
        match expr:
            case CallExpression(name, arguments):
                temps = [self.for_expression(e) for e in arguments]
                for i, temp in enumerate(temps):
                    self.push('param', i+1, temp)
                target = None if expr.type_ == Type.VOID else self.fresh_temporary()
                self.push('call', f'@{name.value}', len(temps), result = target)
                return target

            case PrintExpression(argument):
                temp = self.for_expression(argument)
                self.push('param', 1, temp)
                self.push('call', PRINTS[argument.type_], 1)
                return None

        if expr.type_ == Type.BOOL:
            # materialize a boolean as 0 / 1
            target = self.fresh_temporary()
            tlabel = self.fresh_label()
            flabel = self.fresh_label()

            self.push('const', 0, result = target)
            self.for_bexpression(expr, tlabel, flabel)
            self.push_label(tlabel)
            self.push('const', 1, result = target)
            self.push_label(flabel)
            return target

        match expr:
            case VarExpression(name):
                return self.read_var(name.value)

            case AddrOfExpression(name, mutable):
                target = self.fresh_temporary()
                self.push('addr', self._scope[name.value], int(mutable), result = target)
                return target

            case DerefExpression(name):
                target = self.fresh_temporary()
                self.push('load', self.read_var(name.value), result = target)
                return target

            case IntExpression(value):
                target = self.fresh_temporary()
                self.push('const', value, result = target)
                return target

            case OpAppExpression(operator, arguments):
                target    = self.fresh_temporary()
                arguments = [self.for_expression(e) for e in arguments]
                self.push(OPCODES[operator], *arguments, result = target)
                return target

            case _:
                assert False, expr

    # ---- boolean expressions, as jumps (top-down)
    CMP_JMP = {                 # condition on (e1 - e2)
        'cmp-equal'                : 'jz'  ,
        'cmp-not-equal'            : 'jnz' ,
        'cmp-lower-than'           : 'jl'  ,
        'cmp-lower-or-equal-than'  : 'jle' ,
        'cmp-greater-than'         : 'jnle',
        'cmp-greater-or-equal-than': 'jnl' ,
    }

    def for_bexpression(self, expr: Expression, tlabel: str, flabel: str):
        assert expr.type_ == Type.BOOL, expr

        match expr:
            case VarExpression(name):
                self.push('jz', self.read_var(name.value), flabel)
                self.push('jmp', tlabel)

            case DerefExpression(name):
                temp = self.fresh_temporary()
                self.push('load', self.read_var(name.value), result = temp)
                self.push('jz', temp, flabel)
                self.push('jmp', tlabel)

            case CallExpression(_, _):
                self.push('jz', self.for_expression(expr), flabel)
                self.push('jmp', tlabel)

            case BoolExpression(True):
                self.push('jmp', tlabel)

            case BoolExpression(False):
                self.push('jmp', flabel)

            case OpAppExpression(operator, [e1, e2]) if operator in self.CMP_JMP:
                t1 = self.for_expression(e1)
                t2 = self.for_expression(e2)
                t  = self.fresh_temporary()
                self.push('sub', t1, t2, result = t)
                self.push(self.CMP_JMP[operator], t, tlabel)
                self.push('jmp', flabel)

            case OpAppExpression('boolean-and', [e1, e2]):
                olabel = self.fresh_label()
                self.for_bexpression(e1, olabel, flabel)
                self.push_label(olabel)
                self.for_bexpression(e2, tlabel, flabel)

            case OpAppExpression('boolean-or', [e1, e2]):
                olabel = self.fresh_label()
                self.for_bexpression(e1, tlabel, olabel)
                self.push_label(olabel)
                self.for_bexpression(e2, tlabel, flabel)

            case OpAppExpression('boolean-not', [e]):
                self.for_bexpression(e, flabel, tlabel)

            case _:
                assert False, expr

# ====================================================================
# Entry point used by the driver

def lower(prgm: Program) -> TACUnit:
    """Lower the (typed) AST `prgm` to a TAC program: a list of global
    variables (TACVar) and procedures (TACProc), see bxtac.py."""

    return MM.mm(prgm)
