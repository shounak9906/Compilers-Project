# --------------------------------------------------------------------
import contextlib as cl

from typing import Optional as Opt

from .bxast    import *
from .bxerrors import Reporter
from .bxscope  import Scope

# ====================================================================
# Type checker
#
# Phase 1 (PreTyper) collects the global variables and the signatures
# of the procedures. Phase 2 (TypeChecker) checks the initializers of
# the global variables and the bodies of the procedures: variables
# are declared before use (and only once per scope), `break' /
# `continue' appear inside loops, `return' matches the enclosing
# procedure, functions always return, and every expression is well
# typed. Sets the `type_' attribute of every expression on the way.

ProcSig = tuple[list[Type], Type]       # argument types, return type

RESERVED_PREFIX = '__bx_'               # names of the runtime procedures

# --------------------------------------------------------------------
class PreTyper:
    def __init__(self, reporter: Reporter):
        self.reporter = reporter

    def pretype(self, prgm: Program) -> tuple[Scope, dict[str, ProcSig]]:
        scope = Scope()                 # the global scope
        procs = dict()

        for decl in prgm:
            match decl:
                case ProcDecl(name, arguments, rettype, _):
                    if name.value.startswith(RESERVED_PREFIX):
                        self.reporter(
                            f"procedure names cannot start with `{RESERVED_PREFIX}'",
                            position = name.position,
                        )
                    if name.value in procs:
                        self.reporter(
                            f"duplicate procedure declaration for `{name.value}'",
                            position = name.position,
                        )
                        continue
                    atypes = [ty for names, ty in arguments for _ in names]
                    procs[name.value] = (atypes, Type.VOID if rettype is None else rettype)
                    if isinstance(rettype, RefType):
                        self.reporter(
                            'a function cannot return a reference',
                            position = name.position,
                        )

                case GlobVarDecl(name, _, type_):
                    if isinstance(type_, RefType):
                        self.reporter(
                            'a global variable cannot be a reference',
                            position = name.position,
                        )
                    if name.value in scope:
                        self.reporter(
                            f"duplicate global variable declaration for `{name.value}'",
                            position = name.position,
                        )
                        continue
                    scope.push(name.value, type_)

                case _:
                    assert False, decl

        if 'main' not in procs:
            self.reporter('this program has no `main\' procedure')
        elif procs['main'] != ([], Type.VOID):
            self.reporter(
                '`main\' must be a subroutine with no parameter',
                position = next(d.position for d in prgm
                                if isinstance(d, ProcDecl) and d.name.value == 'main'),
            )

        return scope, procs

# --------------------------------------------------------------------
class TypeChecker:
    B = Type.BOOL
    I = Type.INT

    SIGS = {
        'opposite'                 : ([I   ], I),
        'bitwise-negation'         : ([I   ], I),
        'boolean-not'              : ([B   ], B),
        'addition'                 : ([I, I], I),
        'subtraction'              : ([I, I], I),
        'multiplication'           : ([I, I], I),
        'division'                 : ([I, I], I),
        'modulus'                  : ([I, I], I),
        'arithmetic-right-shift'   : ([I, I], I),
        'left-shift'               : ([I, I], I),
        'bitwise-and'              : ([I, I], I),
        'bitwise-or'               : ([I, I], I),
        'bitwise-xor'              : ([I, I], I),
        'boolean-and'              : ([B, B], B),
        'boolean-or'               : ([B, B], B),
        'cmp-equal'                : ([I, I], B),
        'cmp-not-equal'            : ([I, I], B),
        'cmp-lower-than'           : ([I, I], B),
        'cmp-lower-or-equal-than'  : ([I, I], B),
        'cmp-greater-than'         : ([I, I], B),
        'cmp-greater-or-equal-than': ([I, I], B),
    }

    def __init__(self, scope: Scope, procs: dict[str, ProcSig], reporter: Reporter):
        self.scope    = scope
        self.procs    = procs
        self.proc     = None            # the procedure being checked
        self.loops    = 0
        self.reporter = reporter

    def report(self, msg: str, position: Opt[Range] = None):
        self.reporter(msg, position)

    @cl.contextmanager
    def in_loop(self):
        self.loops += 1
        try:
            yield self
        finally:
            self.loops -= 1

    @cl.contextmanager
    def in_proc(self, proc: ProcDecl):
        assert self.proc is None
        self.proc, self.loops = proc, 0
        try:
            with self.scope.in_subscope():
                yield self
        finally:
            self.proc = None

    # ---- variables
    def check_local_free(self, name: Name):
        if self.scope.islocal(name.value):
            self.report(
                f"duplicate variable declaration for `{name.value}'",
                position = name.position,
            )
            return False
        return True

    def check_local_bound(self, name: Name) -> Opt[Type]:
        if name.value not in self.scope:
            self.report(
                f"missing variable declaration for `{name.value}'",
                position = name.position,
            )
            return None
        return self.scope[name.value]

    def check_integer_constant_range(self, value: int, position: Opt[Range] = None):
        if value not in range(0, 1 << 63):
            self.report(
                f'integer literal out of range: {value}',
                position = position,
            )
            return False
        return True

    @staticmethod
    def coerces(type_, etype) -> bool:
        """a mutable reference can be used where a shared one is expected"""
        return isinstance(type_, RefType) and isinstance(etype, RefType) \
            and type_.mutable and not etype.mutable and type_.target == etype.target

    # ---- expressions: compute the type, check it against `etype'
    def for_expression(self, expr: Expression, etype: Opt[Type] = None):
        type_ = None

        match expr:
            case VarExpression(name):
                type_ = self.check_local_bound(name)

            case BoolExpression(_):
                type_ = Type.BOOL

            case IntExpression(value):
                self.check_integer_constant_range(value, position = expr.position)
                type_ = Type.INT

            case OpAppExpression(operator, arguments):
                atypes, type_ = self.SIGS[operator]
                for atype, argument in zip(atypes, arguments):
                    self.for_expression(argument, etype = atype)

            case AddrOfExpression(name, mutable):
                vtype = self.check_local_bound(name)
                if vtype is not None:
                    if self.scope.is_global(name.value):
                        self.report(
                            f"cannot take a reference to the global variable `{name.value}'",
                            position = expr.position,
                        )
                    elif isinstance(vtype, RefType):
                        self.report(
                            f"cannot take a reference to `{name.value}', which is a reference",
                            position = expr.position,
                        )
                    else:
                        type_ = RefType(vtype, mutable)

            case DerefExpression(name):
                vtype = self.check_local_bound(name)
                if vtype is not None:
                    if not isinstance(vtype, RefType):
                        self.report(
                            f"cannot dereference `{name.value}', which is not a reference",
                            position = expr.position,
                        )
                    else:
                        type_ = vtype.target

            case CallExpression(name, arguments):
                if name.value not in self.procs:
                    self.report(
                        f"call to the undeclared procedure `{name.value}'",
                        position = name.position,
                    )
                    atypes = [None] * len(arguments)
                else:
                    atypes, type_ = self.procs[name.value]
                    if len(atypes) != len(arguments):
                        self.report(
                            f"`{name.value}' expects {len(atypes)} argument(s), "
                            f"got {len(arguments)}",
                            position = expr.position,
                        )
                        atypes = atypes[:len(arguments)] + [None] * len(arguments)
                for atype, argument in zip(atypes, arguments):
                    self.for_expression(argument, etype = atype)

            case PrintExpression(argument):
                self.for_expression(argument)
                if argument.type_ not in (None, Type.INT, Type.BOOL):
                    self.report(
                        f"cannot print a value of type `{argument.type_}'",
                        position = argument.position,
                    )
                type_ = Type.VOID

            case _:
                assert False, expr

        if type_ is not None and etype is not None and type_ != etype \
           and not self.coerces(type_, etype):
            self.report(
                f"invalid type: expected `{etype}', got `{type_}'",
                position = expr.position,
            )

        expr.type_ = type_

    # ---- statements
    def for_statement(self, stmt: Statement):
        match stmt:
            case VarDeclStatement(name, init, type_):
                self.for_expression(init, etype = type_)
                if self.check_local_free(name):
                    self.scope.push(name.value, type_)

            case AssignStatement(lhs, rhs):
                lhstype = self.check_local_bound(lhs)
                self.for_expression(rhs, etype = lhstype)

            case StoreStatement(name, rhs):
                vtype = self.check_local_bound(name)
                if vtype is None:
                    self.for_expression(rhs)
                elif not isinstance(vtype, RefType):
                    self.report(
                        f"cannot assign through `{name.value}', which is not a reference",
                        position = stmt.position,
                    )
                    self.for_expression(rhs)
                else:
                    if not vtype.mutable:
                        self.report(
                            f"cannot assign through `{name.value}', a shared reference",
                            position = stmt.position,
                        )
                    self.for_expression(rhs, etype = vtype.target)

            case ExprStatement(expression):
                self.for_expression(expression)

            case BlockStatement(body):
                self.for_block(body)

            case IfStatement(condition, then, else_):
                self.for_expression(condition, etype = Type.BOOL)
                self.for_statement(then)
                if else_ is not None:
                    self.for_statement(else_)

            case WhileStatement(condition, body):
                self.for_expression(condition, etype = Type.BOOL)
                with self.in_loop():
                    self.for_statement(body)

            case BreakStatement() | ContinueStatement():
                if self.loops == 0:
                    self.report(
                        'break/continue statement outside of a loop',
                        position = stmt.position,
                    )

            case ReturnStatement(expr):
                rettype = self.proc.rettype
                if expr is None:
                    if rettype is not None:
                        self.report(
                            f"`return' without a value in a function returning `{rettype}'",
                            position = stmt.position,
                        )
                elif rettype is None:
                    self.report(
                        "`return' with a value in a subroutine",
                        position = stmt.position,
                    )
                else:
                    self.for_expression(expr, etype = rettype)

            case _:
                assert False, stmt

    def for_block(self, block: Block):
        with self.scope.in_subscope():
            for stmt in block:
                self.for_statement(stmt)

    # ---- declarations
    def is_literal(self, expr: Expression) -> bool:
        return isinstance(expr, (IntExpression, BoolExpression))

    def always_returns(self, stmt: Statement) -> bool:
        match stmt:
            case ReturnStatement(_):
                return True
            case BlockStatement(body):
                return any(self.always_returns(s) for s in body)
            case IfStatement(_, then, else_):
                return else_ is not None \
                    and self.always_returns(then) and self.always_returns(else_)
            case _:
                return False

    def for_topdecl(self, decl: TopDecl):
        match decl:
            case GlobVarDecl(name, init, type_):
                self.for_expression(init, etype = type_)
                if not self.is_literal(init):
                    self.report(
                        'the initializer of a global variable must be a literal',
                        position = init.position,
                    )

            case ProcDecl(name, arguments, rettype, body):
                with self.in_proc(decl):
                    for names, type_ in arguments:
                        for pname in names:
                            if self.check_local_free(pname):
                                self.scope.push(pname.value, type_)
                    # the parameters and the outermost block of the
                    # body share the same scope
                    for stmt in body.body:
                        self.for_statement(stmt)
                    if rettype is not None and not self.always_returns(body):
                        self.report(
                            f"the function `{name.value}' may not return a value",
                            position = name.position,
                        )

            case _:
                assert False, decl

    def for_program(self, prgm: Program):
        for decl in prgm:
            self.for_topdecl(decl)

# --------------------------------------------------------------------
def check(prgm: Program, reporter: Reporter) -> bool:
    with reporter.checkpoint() as checkpoint:
        scope, procs = PreTyper(reporter).pretype(prgm)
        TypeChecker(scope, procs, reporter).for_program(prgm)
        return bool(checkpoint)
