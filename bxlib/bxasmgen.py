# --------------------------------------------------------------------
import abc
import dataclasses as dc
import re

from .bxtac import TAC, TACVar, TACProc, TACUnit, JUMPS

# ====================================================================
# TAC programs to assembly
#
# Every global variable becomes a quadword in the data section. Every
# procedure becomes a function of the platform's calling convention:
# the parameters arrive in registers (then on the stack), the result
# leaves in a register. Inside a procedure, every temporary is given
# a slot in the stack frame and every instruction is translated in
# isolation; the parameters are copied to their slots on entry. TAC
# labels become assembler labels (made unique per procedure), jumps
# become (conditional) branches, `ret` branches to the epilogue.

class AsmGenError(Exception):
    pass

# --------------------------------------------------------------------
@dc.dataclass(frozen = True)
class Machine:
    """What the register allocator needs to know about a target"""
    name        : str
    registers   : tuple[str, ...]   # allocatable, in order of preference
    callee_save : frozenset[str]    # preserved by calls
    caller_save : frozenset[str]    # clobbered by calls (allocatable ones)
    arguments   : tuple[str, ...]   # where the arguments arrive, in order
                                    # (not all of them are allocatable)

# --------------------------------------------------------------------
class AsmGen(abc.ABC):
    BACKENDS = {}
    NAME     = None
    SYSTEM   = None
    MACHINE  = None

    # the straightline TAC instructions: opcode -> (#arguments, has a result)
    OPCODES = {
        'nop'  : (0, False),
        'const': (1, True ),
        'copy' : (1, True ),
        'neg'  : (1, True ),
        'not'  : (1, True ),
        'add'  : (2, True ),
        'sub'  : (2, True ),
        'mul'  : (2, True ),
        'div'  : (2, True ),
        'mod'  : (2, True ),
        'and'  : (2, True ),
        'or'   : (2, True ),
        'xor'  : (2, True ),
        'shl'  : (2, True ),
        'shr'  : (2, True ),
        'print': (1, False),
        'label': (1, False),
        'jmp'  : (1, False),
        'jz'   : (2, False),
        'jnz'  : (2, False),
        'jl'   : (2, False),
        'jnl'  : (2, False),
        'jle'  : (2, False),
        'jnle' : (2, False),
        'ret'  : (None, False),     # 0 or 1 argument
        'param': (2, False),
        'call' : (2, None),         # optional result
        'addr' : (2, True ),        # REF = addr TEMP, MUT
        'load' : (1, True ),
        'store': (2, False),
    }

    TEMP   = re.compile(r'%(0|[1-9][0-9]*|[A-Za-z_][A-Za-z0-9_]*)(\.[0-9]+)?\Z')
    GLOBAL = re.compile(r'@[A-Za-z_][A-Za-z0-9_]*\Z')
    LABEL  = re.compile(r'%\.L(0|[1-9][0-9]*|[A-Za-z_][A-Za-z0-9_]*)\Z')

    TARGET : Machine = None    # what the register allocator needs (lab 5)

    def __init__(self, name: str, alloc: dict = None):
        self._name   = name     # the procedure being translated (w/o @)
        self._alloc  = alloc or {}  # temporary -> register (None: spilled)
        self._saved  = sorted({r for r in self._alloc.values() if r in self.TARGET.callee_save})
        self._temps  = dict()   # spilled temporaries -> slot index
        self._params = []       # the operands of the pending `param`s
        self._asm    = []

    # ---- temporaries are mapped to their register, or to a stack
    # ---- slot on first use; global variables to their symbol
    def _register(self, temp: str):
        return self._alloc.get(temp)

    def _temp(self, temp: str) -> str:
        if temp.startswith('@'):
            prelude, temp = self._format_global(temp[1:])
        elif self._register(temp) is not None:
            return self._register(temp)
        else:
            index = self._temps.setdefault(temp, len(self._temps))
            prelude, temp = self._format_temp(len(self._saved) + index)
        for i in prelude:
            self._emit(*i)
        return temp

    def _is_register(self, operand: str) -> bool:
        return operand in self.TARGET.registers

    # ---- parallel moves (prologue, calls): no source is overwritten
    # ---- before being read; `scratch` breaks the cycles
    @staticmethod
    def _sequentialize(moves: list[tuple[str, str]], scratch: str):
        pending = [(d, s) for d, s in moves if d != s]
        aout = []
        while pending:
            ready = [p for p in pending if all(p[0] != s for q, s in pending if q != p[0])]
            if ready:
                dst, src = ready[0]
            else:
                dst, src = pending[0]
                aout.append((scratch, dst))
                pending = [(d, scratch if s == dst else s) for d, s in pending]
                continue
            aout.append((dst, src))
            pending.remove((dst, src))
        return aout

    @abc.abstractmethod
    def _format_temp(self, index: int):
        pass

    @abc.abstractmethod
    def _format_global(self, name: str):
        pass

    # ---- assembly output
    @staticmethod
    def _get_asm(opcode, *args):
        if not args:
            return f'\t{opcode}'
        return f'\t{opcode}\t{", ".join(args)}'

    @staticmethod
    def _get_label(lbl):
        return f'{lbl}:'

    def _emit(self, opcode, *args):
        self._asm.append(self._get_asm(opcode, *args))

    def _label(self, lbl):
        return f'.L{self._name}.{lbl[3:]}'  # %.L42 in @f -> .Lf.42

    def _emit_label(self, lbl):
        self._asm.append(self._get_label(self._label(lbl)))

    def _end_label(self):
        return f'.Lbx.end.{self._name}'

    @classmethod
    @abc.abstractmethod
    def _symbol(cls, name: str) -> str:
        """the assembler symbol of the BX procedure `name`"""
        pass

    @classmethod
    def _varsymbol(cls, name: str) -> str:
        """the assembler symbol of the BX global variable `name`:
        procedures and variables are in different name spaces in BX,
        but not in assembly (and `bx.` keeps them away from the C
        library's symbols)"""
        return cls._symbol(f'bx.{name}')

    # ---- validation of one TAC instruction
    @classmethod
    def _check(cls, instr):
        def error(msg):
            raise AsmGenError(f'{msg}: {instr!r}')

        def is_temp(x):
            return isinstance(x, str) and \
                (cls.TEMP.match(x) is not None or cls.GLOBAL.match(x) is not None)

        def is_proc(x):
            return isinstance(x, str) and cls.GLOBAL.match(x) is not None

        def is_label(x):
            return isinstance(x, str) and cls.LABEL.match(x) is not None

        def is_int64(x):
            return isinstance(x, int) and not isinstance(x, bool) \
                and -(1 << 63) <= x < (1 << 63)

        if not isinstance(instr, TAC):
            error('not a TAC instruction (see bxlib/bxtac.py)')

        opcode, args, result = instr.opcode, instr.arguments, instr.result

        if opcode == 'phi':
            error('phi-functions must be eliminated (SSA destruction) before the backend')

        if opcode not in cls.OPCODES:
            error(f"unsupported TAC opcode `{opcode}'")

        nargs, hasresult = cls.OPCODES[opcode]

        if not isinstance(args, (list, tuple)):
            error(f"the arguments of `{opcode}' must be a list")

        if nargs is None:       # ret
            if len(args) > 1:
                error(f"`{opcode}' expects at most one argument")
        elif len(args) != nargs:
            error(f"`{opcode}' expects exactly {nargs} argument(s)")

        if hasresult is None:   # call
            if result is not None and not is_temp(result):
                error(f"`{opcode}' expects a temporary as result")
        elif hasresult:
            if not is_temp(result):
                error(f"`{opcode}' expects a temporary as result")
        elif result is not None:
            error(f"`{opcode}' does not produce a result")

        for i, arg in enumerate(args):
            if opcode == 'const':
                if not is_int64(arg):
                    error("`const' expects a 64-bit integer argument")
            elif opcode in ('label', 'jmp') or (opcode in JUMPS and i == 1):
                if not is_label(arg):
                    error(f"`{opcode}' expects a label (%.Lxxx) as argument")
            elif opcode == 'param' and i == 0:
                if not (isinstance(arg, int) and arg >= 1):
                    error("`param' expects a position (1, 2, ...) as first argument")
            elif opcode == 'call' and i == 0:
                if not is_proc(arg):
                    error("`call' expects a procedure name (@xxx) as first argument")
            elif opcode == 'call' and i == 1:
                if not (isinstance(arg, int) and arg >= 0):
                    error("`call' expects a number of arguments as second argument")
            elif opcode == 'addr' and i == 1:
                if arg not in (0, 1):
                    error("`addr' expects 0 (shared) or 1 (mutable) as second argument")
            elif not is_temp(arg):
                error(f"`{opcode}' expects temporaries or global variables as arguments")

        if hasresult is None:
            return opcode, list(args) + [result]
        return opcode, list(args) + ([result] if hasresult else [])

    # ---- translation of one TAC instruction
    def __call__(self, instr: TAC):
        opcode, args = self._check(instr)
        getattr(self, f'_emit_{opcode}')(*args)

    def _emit_nop(self):
        pass

    # ---- calls: the `param`s are collected, the `call` passes them
    def _emit_param(self, position, src):
        if position != len(self._params) + 1:
            raise AsmGenError(
                f'parameters out of order in @{self._name}: param {position} '
                f'after {len(self._params)} param(s)')
        self._params.append(src)

    def _emit_call(self, proc, nargs, dst):
        if nargs != len(self._params):
            raise AsmGenError(
                f'call to {proc} with {nargs} argument(s) in @{self._name}, '
                f'but {len(self._params)} param instruction(s)')
        params, self._params = self._params, []
        self._emit_call_with(proc[1:], params, dst)

    @abc.abstractmethod
    def _emit_call_with(self, proc: str, params: list[str], dst):
        pass

    @abc.abstractmethod
    def _prologue(self, nslots: int, arguments: list[str]) -> list[str]:
        """nslots: number of stack slots (spilled temporaries), saved
        callee-save registers excluded"""
        pass

    @abc.abstractmethod
    def _epilogue(self) -> list[str]:
        pass

    @abc.abstractmethod
    def _global(self, name: str, init: int) -> list[str]:
        pass

    @classmethod
    def check_labels(cls, body: list[TAC]):
        labels = set()
        for instr in body:
            if isinstance(instr, TAC) and instr.opcode == 'label':
                if instr.arguments[0] in labels:
                    raise AsmGenError(f'duplicate label: {instr}')
                labels.add(instr.arguments[0])
        for instr in body:
            if isinstance(instr, TAC) and (instr.opcode == 'jmp' or instr.opcode in JUMPS):
                if instr.arguments[-1] not in labels:
                    raise AsmGenError(f'jump to an undefined label: {instr}')

    @classmethod
    def lower_proc(cls, proc: TACProc, alloc: dict = None) -> list[str]:
        if cls.GLOBAL.match(proc.name) is None:
            raise AsmGenError(f'invalid procedure name: {proc.name}')

        for temp, reg in (alloc or {}).items():
            if reg is not None and reg not in cls.TARGET.registers:
                raise AsmGenError(f'{proc.name}: {temp} allocated to {reg}, '
                                  f'not a register of {cls.TARGET.name}')
            if reg is not None and temp in proc.pinned:
                raise AsmGenError(f'{proc.name}: {temp} has its address taken '
                                  f'and cannot be allocated to {reg}')

        emitter = cls(proc.name[1:], alloc)

        # the (spilled) parameters get the first slots
        for arg in proc.arguments:
            if cls.TEMP.match(arg) is None:
                raise AsmGenError(f'invalid parameter name in {proc.name}: {arg}')
            if emitter._register(arg) is None:
                emitter._temps[arg] = len(emitter._temps)

        for instr in proc.body:
            emitter(instr)

        if emitter._params:
            raise AsmGenError(f'param instruction(s) without a call in {proc.name}')

        cls.check_labels(proc.body)

        nslots = len(emitter._temps)
        if (nslots + len(emitter._saved)) & 1:
            nslots += 1         # keep the stack 16-bytes aligned

        return emitter._prologue(nslots, proc.arguments) + emitter._asm + emitter._epilogue()

    @classmethod
    def lower(cls, unit: TACUnit, allocs: dict = None) -> str:
        """`allocs`: procedure name -> register allocation (lab 5);
        without it, every temporary lives in a stack slot"""
        aout = []

        for decl in unit:
            match decl:
                case TACVar(name, init):
                    if cls.GLOBAL.match(name) is None:
                        raise AsmGenError(f'invalid global variable name: {name}')
                    aout.extend(cls._global(name[1:], init))
                case TACProc(name, _, _):
                    aout.extend(cls.lower_proc(decl, (allocs or {}).get(name)))
                case _:
                    raise AsmGenError(f'not a TAC declaration (see bxlib/bxtac.py): {decl!r}')

        return "\n".join(aout) + "\n"

    # ---- backends registry
    @classmethod
    def get_backend(cls, name: str):
        return cls.BACKENDS[name]

    @classmethod
    def select_backend(cls, system: str, machine: str):
        for backend in cls.BACKENDS.values():
            if system == backend.SYSTEM and machine == backend.MACHINE:
                return backend
        return None

    @classmethod
    def register(cls, backend):
        cls.BACKENDS[backend.NAME] = backend

# --------------------------------------------------------------------
class AsmGen_x64_Linux(AsmGen):
    NAME    = 'x64-linux'
    SYSTEM  = 'Linux'
    MACHINE = 'x86_64'

    PARAMS = ['%rdi', '%rsi', '%rdx', '%rcx', '%r8', '%r9']

    # Allocatable registers. Reserved: RAX and RDX (imulq, idivq, the
    # result), RCX (shifts), R11 (scratch), RBP and RSP.
    TARGET = Machine(
        name        = 'x64-linux',
        registers   = ('%rsi', '%rdi', '%r8', '%r9', '%r10',
                       '%rbx', '%r12', '%r13', '%r14', '%r15'),
        callee_save = frozenset({'%rbx', '%r12', '%r13', '%r14', '%r15'}),
        caller_save = frozenset({'%rsi', '%rdi', '%r8', '%r9', '%r10'}),
        arguments   = ('%rdi', '%rsi', '%rdx', '%rcx', '%r8', '%r9'),
    )

    def _format_temp(self, index):
        return [], f'-{8*(index+1)}(%rbp)'

    def _emit_moves(self, moves):
        """parallel moves between registers and memory operands:
        %rax carries the memory-to-memory ones, %r11 breaks the cycles"""
        for dst, src in self._sequentialize(moves, '%r11'):
            if src.endswith(')') and dst.endswith(')'):     # memory to memory
                self._emit('movq', src, '%rax')
                self._emit('movq', '%rax', dst)
            else:
                self._emit('movq', src, dst)

    def _format_global(self, name):
        return [], f'{self._varsymbol(name)}(%rip)'

    @classmethod
    def _symbol(cls, name):
        return name

    def _emit_const(self, ctt, dst):
        if -(1 << 31) <= ctt < (1 << 31):
            self._emit('movq', f'${ctt}', self._temp(dst))
        else:
            self._emit('movabsq', f'${ctt}', '%r11')
            self._emit('movq', '%r11', self._temp(dst))

    def _emit_copy(self, src, dst):
        self._emit('movq', self._temp(src), '%r11')
        self._emit('movq', '%r11', self._temp(dst))

    def _emit_alu1(self, opcode, src, dst):
        self._emit('movq', self._temp(src), '%r11')
        self._emit(opcode, '%r11')
        self._emit('movq', '%r11', self._temp(dst))

    def _emit_neg(self, src, dst):
        self._emit_alu1('negq', src, dst)

    def _emit_not(self, src, dst):
        self._emit_alu1('notq', src, dst)

    def _emit_alu2(self, opcode, op1, op2, dst):
        self._emit('movq', self._temp(op1), '%r11')
        self._emit(opcode, self._temp(op2), '%r11')
        self._emit('movq', '%r11', self._temp(dst))

    def _emit_add(self, op1, op2, dst):
        self._emit_alu2('addq', op1, op2, dst)

    def _emit_sub(self, op1, op2, dst):
        self._emit_alu2('subq', op1, op2, dst)

    def _emit_mul(self, op1, op2, dst):
        self._emit('movq', self._temp(op1), '%rax')
        self._emit('imulq', self._temp(op2))
        self._emit('movq', '%rax', self._temp(dst))

    def _emit_div(self, op1, op2, dst):
        self._emit('movq', self._temp(op1), '%rax')
        self._emit('cqto')
        self._emit('idivq', self._temp(op2))
        self._emit('movq', '%rax', self._temp(dst))

    def _emit_mod(self, op1, op2, dst):
        self._emit('movq', self._temp(op1), '%rax')
        self._emit('cqto')
        self._emit('idivq', self._temp(op2))
        self._emit('movq', '%rdx', self._temp(dst))

    def _emit_and(self, op1, op2, dst):
        self._emit_alu2('andq', op1, op2, dst)

    def _emit_or(self, op1, op2, dst):
        self._emit_alu2('orq', op1, op2, dst)

    def _emit_xor(self, op1, op2, dst):
        self._emit_alu2('xorq', op1, op2, dst)

    def _emit_shift(self, opcode, op1, op2, dst):
        self._emit('movq', self._temp(op1), '%r11')
        self._emit('movq', self._temp(op2), '%rcx')
        self._emit(opcode, '%cl', '%r11')
        self._emit('movq', '%r11', self._temp(dst))

    def _emit_shl(self, op1, op2, dst):
        self._emit_shift('salq', op1, op2, dst)

    def _emit_shr(self, op1, op2, dst):
        self._emit_shift('sarq', op1, op2, dst)

    def _emit_jmp(self, lbl):
        self._emit('jmp', self._label(lbl))

    def _emit_ret(self, src = None):
        if src is not None:
            self._emit('movq', self._temp(src), '%rax')
        self._emit('jmp', self._end_label())

    def _emit_cjmp(self, cc, src, lbl):
        self._emit('cmpq', '$0', self._temp(src))
        self._emit(cc, self._label(lbl))

    def _emit_jz(self, src, lbl):
        self._emit_cjmp('jz', src, lbl)

    def _emit_jnz(self, src, lbl):
        self._emit_cjmp('jnz', src, lbl)

    def _emit_jl(self, src, lbl):
        self._emit_cjmp('jl', src, lbl)

    def _emit_jnl(self, src, lbl):
        self._emit_cjmp('jge', src, lbl)

    def _emit_jle(self, src, lbl):
        self._emit_cjmp('jle', src, lbl)

    def _emit_jnle(self, src, lbl):
        self._emit_cjmp('jg', src, lbl)

    def _emit_print(self, src):
        # the `print` instruction of labs 1-2, kept for convenience:
        # same as `param 1, src; call @__bx_print_int, 1`
        self._emit_call_with('__bx_print_int', [src], None)

    # ---- memory: the address of a (pinned) stack slot, loads and
    # ---- stores through a reference
    def _emit_addr(self, temp, mutable, dst):
        self._emit('leaq', self._temp(temp), '%r11')
        self._emit('movq', '%r11', self._temp(dst))

    def _emit_load(self, ref, dst):
        self._emit('movq', self._temp(ref), '%r11')
        self._emit('movq', '(%r11)', '%r11')
        self._emit('movq', '%r11', self._temp(dst))

    def _emit_store(self, ref, src):
        self._emit('movq', self._temp(ref), '%r11')
        self._emit('movq', self._temp(src), '%rax')
        self._emit('movq', '%rax', '(%r11)')

    def _emit_call_with(self, proc, params, dst):
        # the first 6 arguments go to registers, the others are
        # pushed on the stack, last one first; the stack must stay
        # 16-bytes aligned at the call. The stack arguments are pushed
        # first: the register moves may overwrite allocated registers
        onstack = params[len(self.PARAMS):]
        padding = 8 * (len(onstack) & 1)
        if padding:
            self._emit('subq', f'${padding}', '%rsp')
        for src in reversed(onstack):
            self._emit('pushq', self._temp(src))
        self._emit_moves([(reg, self._temp(src)) for reg, src in zip(self.PARAMS, params)])
        self._emit('callq', self._symbol(proc))
        if onstack:
            self._emit('addq', f'${8*len(onstack) + padding}', '%rsp')
        if dst is not None:
            self._emit('movq', '%rax', self._temp(dst))

    def _prologue(self, nslots, arguments):
        aout = [
            self._get_asm('.text'),
            self._get_asm('.globl', self._symbol(self._name)),
            self._get_label(self._symbol(self._name)),
            self._get_asm('pushq', '%rbp'),
            self._get_asm('movq', '%rsp', '%rbp'),
            self._get_asm('subq', f'${8*(nslots + len(self._saved))}', '%rsp'),
        ]
        # save the callee-save registers that the allocation uses, in
        # the first slots
        for k, reg in enumerate(self._saved):
            aout.append(self._get_asm('movq', reg, f'-{8*(k+1)}(%rbp)'))
        # copy the parameters to their registers or slots: the
        # register arguments, then the stack arguments, that the
        # caller left above the return address and the saved %rbp
        body, self._asm = self._asm, []
        moves  = [(self._temp(arg), reg) for reg, arg in zip(self.PARAMS, arguments)]
        moves += [(self._temp(arg), f'{16 + 8*i}(%rbp)')
                  for i, arg in enumerate(arguments[len(self.PARAMS):])]
        self._emit_moves(moves)
        aout, self._asm = aout + self._asm, body
        return aout

    def _epilogue(self):
        aout = [self._get_label(self._end_label())]
        for k, reg in enumerate(self._saved):
            aout.append(self._get_asm('movq', f'-{8*(k+1)}(%rbp)', reg))
        aout += [
            self._get_asm('movq', '%rbp', '%rsp'),
            self._get_asm('popq', '%rbp'),
        ]
        if self._name == 'main':
            aout.append(self._get_asm('xorq', '%rax', '%rax'))  # exit code 0
        aout.append(self._get_asm('retq'))
        return aout

    @classmethod
    def _global(cls, name, init):
        return [
            cls._get_asm('.data'),
            cls._get_asm('.p2align', '3'),
            cls._get_label(cls._varsymbol(name)),
            cls._get_asm('.quad', str(init)),
        ]

AsmGen.register(AsmGen_x64_Linux)

# --------------------------------------------------------------------
class AsmGen_arm64_Darwin(AsmGen):
    NAME    = 'arm64-apple-darwin'
    SYSTEM  = 'Darwin'
    MACHINE = 'arm64'

    @staticmethod
    def _sub_imm(dst, src, imm):
        # `sub` takes a 12-bits immediate, optionally shifted by 12
        # bits: larger offsets (up to 16MB) need two instructions
        assert 0 <= imm < (1 << 24)
        aout = []
        if imm >= (1 << 12):
            aout.append(('sub', dst, src, f'#{imm >> 12}', 'lsl 12'))
            src, imm = dst, imm & 0xfff
        if imm != 0 or not aout:
            aout.append(('sub', dst, src, f'#{imm}'))
        return aout

    PARAMS = [f'X{i}' for i in range(8)]

    # Allocatable registers. Reserved: X8 (indirect result), X9, X10,
    # X11 and X15 (scratch), X16-X18 (platform), FP, LR, SP. The
    # argument registers X0-X7 are allocatable: the prologue and the
    # calls move the arguments with parallel moves.
    TARGET = Machine(
        name        = 'arm64-apple-darwin',
        registers   = tuple(f'X{i}' for i in range(0, 8)) + ('X12', 'X13', 'X14')
                      + tuple(f'X{i}' for i in range(19, 29)),
        callee_save = frozenset(f'X{i}' for i in range(19, 29)),
        caller_save = frozenset(f'X{i}' for i in range(0, 8)) | {'X12', 'X13', 'X14'},
        arguments   = tuple(f'X{i}' for i in range(0, 8)),
    )

    def _format_temp(self, index):
        index = 8*(index+1)
        if index > 256:
            return self._sub_imm('X15', 'FP', index), '[X15]'
        return [], f'[FP, #-{index}]'

    def _format_global(self, name):
        symbol = self._varsymbol(name)
        return [
            ('adrp', 'X15', f'{symbol}@PAGE'),
            ('add', 'X15', 'X15', f'{symbol}@PAGEOFF'),
        ], '[X15]'

    @classmethod
    def _symbol(cls, name):
        return f'_{name}'

    # ---- a temporary is read into / written from a scratch register,
    # ---- with `mov` when it lives in a register, `ldr`/`str` otherwise
    def _load(self, reg, temp):
        if self._register(temp) is not None:
            self._emit('mov', reg, self._register(temp))
        else:
            self._emit('ldr', reg, self._temp(temp))

    def _store(self, reg, temp):
        if self._register(temp) is not None:
            self._emit('mov', self._register(temp), reg)
        else:
            self._emit('str', reg, self._temp(temp))

    def _emit_moves(self, moves):
        """parallel moves between locations: a register name, or
        ('slot', temp) for the slot of a spilled temporary, or
        ('arg', i) for an incoming stack argument; X9 carries the
        memory-to-memory moves, X10 breaks the cycles"""
        def operand(loc):
            match loc:
                case ('slot', temp): return self._temp(temp)
                case ('arg', i):     return f'[FP, #{16 + 8*i}]'
                case _:              return loc
        for dst, src in self._sequentialize(moves, 'X10'):
            match isinstance(dst, str), isinstance(src, str):
                case True, True:   self._emit('mov', dst, src)
                case True, False:  self._emit('ldr', dst, operand(src))
                case False, True:  self._emit('str', src, operand(dst))
                case False, False:
                    self._emit('ldr', 'X9', operand(src))
                    self._emit('str', 'X9', operand(dst))

    def _emit_const(self, ctt, dst):
        if ctt < 0:
            ctt = (1 << 64) + ctt
        self._emit('movz', 'X9', f'#{ctt & 0xffff}')
        ctt, i = (ctt >> 16), 1
        while ctt != 0:
            self._emit('movk', 'X9', f'#{ctt & 0xffff}', f'lsl {16*i}')
            ctt >>= 16; i += 1
        self._store('X9', dst)

    def _emit_copy(self, src, dst):
        self._load('X9', src)
        self._store('X9', dst)

    def _emit_alu1(self, opcode, src, dst):
        self._load('X9', src)
        self._emit(opcode, 'X10', 'X9')
        self._store('X10', dst)

    def _emit_neg(self, src, dst):
        self._emit_alu1('neg', src, dst)

    def _emit_not(self, src, dst):
        self._emit_alu1('mvn', src, dst)

    def _emit_alu2(self, opcode, op1, op2, dst):
        self._load('X9', op1)
        self._load('X10', op2)
        self._emit(opcode, 'X11', 'X9', 'X10')
        self._store('X11', dst)

    def _emit_add(self, op1, op2, dst):
        self._emit_alu2('add', op1, op2, dst)

    def _emit_sub(self, op1, op2, dst):
        self._emit_alu2('sub', op1, op2, dst)

    def _emit_mul(self, op1, op2, dst):
        self._emit_alu2('mul', op1, op2, dst)

    def _emit_div(self, op1, op2, dst):
        self._emit_alu2('sdiv', op1, op2, dst)

    def _emit_mod(self, op1, op2, dst):
        self._load('X9', op1)
        self._load('X10', op2)
        self._emit('sdiv', 'X11', 'X9', 'X10')
        self._emit('msub', 'X11', 'X11', 'X10', 'X9')
        self._store('X11', dst)

    def _emit_and(self, op1, op2, dst):
        self._emit_alu2('and', op1, op2, dst)

    def _emit_or(self, op1, op2, dst):
        self._emit_alu2('orr', op1, op2, dst)

    def _emit_xor(self, op1, op2, dst):
        self._emit_alu2('eor', op1, op2, dst)

    def _emit_shl(self, op1, op2, dst):
        self._emit_alu2('lsl', op1, op2, dst)

    def _emit_shr(self, op1, op2, dst):
        self._emit_alu2('asr', op1, op2, dst)

    def _emit_jmp(self, lbl):
        self._emit('b', self._label(lbl))

    def _emit_ret(self, src = None):
        if src is not None:
            self._load('X0', src)
        self._emit('b', self._end_label())

    def _emit_jz(self, src, lbl):
        self._load('X9', src)
        self._emit('cbz', 'X9', self._label(lbl))

    def _emit_jnz(self, src, lbl):
        self._load('X9', src)
        self._emit('cbnz', 'X9', self._label(lbl))

    def _emit_cjmp(self, cc, src, lbl):
        self._load('X9', src)
        self._emit('cmp', 'X9', '#0')
        self._emit(cc, self._label(lbl))

    def _emit_jl(self, src, lbl):
        self._emit_cjmp('b.lt', src, lbl)

    def _emit_jnl(self, src, lbl):
        self._emit_cjmp('b.ge', src, lbl)

    def _emit_jle(self, src, lbl):
        self._emit_cjmp('b.le', src, lbl)

    def _emit_jnle(self, src, lbl):
        self._emit_cjmp('b.gt', src, lbl)

    # ---- memory: the address of a (pinned) stack slot, loads and
    # ---- stores through a reference
    def _emit_addr(self, temp, mutable, dst):
        operand = self._temp(temp)      # [FP, #-k] or [X15] (large frames)
        if operand == '[X15]':
            self._emit('mov', 'X9', 'X15')
        else:
            offset = int(operand[len('[FP, #-'):-1])
            for i in self._sub_imm('X9', 'FP', offset):
                self._emit(*i)
        self._store('X9', dst)

    def _emit_load(self, ref, dst):
        self._load('X9', ref)
        self._emit('ldr', 'X10', '[X9]')
        self._store('X10', dst)

    def _emit_store(self, ref, src):
        self._load('X9', ref)
        self._load('X10', src)
        self._emit('str', 'X10', '[X9]')

    def _emit_print(self, src):
        # the `print` instruction of labs 1-2, kept for convenience:
        # same as `param 1, src; call @__bx_print_int, 1`
        self._emit_call_with('__bx_print_int', [src], None)

    def _location(self, temp):
        return self._register(temp) if self._register(temp) is not None else ('slot', temp)

    def _emit_call_with(self, proc, params, dst):
        # the first 8 arguments go to registers, the others are
        # stored on the stack, in order, in a 16-bytes aligned area
        onstack = params[len(self.PARAMS):]
        area    = 16 * ((len(onstack) + 1) // 2)
        if area:
            self._emit(*self._sub_imm('SP', 'SP', area)[0])
            for i, src in enumerate(onstack):
                self._load('X9', src)
                self._emit('str', 'X9', f'[SP, #{8*i}]')
        self._emit_moves([(reg, self._location(src)) for reg, src in zip(self.PARAMS, params)])
        self._emit('bl', self._symbol(proc))
        if area:
            self._emit('add', 'SP', 'SP', f'#{area}')
        if dst is not None:
            self._store('X0', dst)

    def _prologue(self, nslots, arguments):
        symbol = self._symbol(self._name)
        aout = [
            self._get_asm('.text'),
            self._get_asm('.globl', symbol),
            self._get_asm('.p2align', '2'),
            self._get_label(symbol),
            self._get_asm('stp', 'FP', 'LR', '[SP, #-16]!'),
            self._get_asm('mov', 'FP', 'SP'),
        ] + [self._get_asm(*i) for i in self._sub_imm('SP', 'SP', 8*(nslots + len(self._saved)))]
        # save the callee-save registers that the allocation uses, in
        # the first slots
        for k, reg in enumerate(self._saved):
            aout.append(self._get_asm('str', reg, f'[FP, #-{8*(k+1)}]'))
        # copy the parameters to their registers or slots: the
        # register arguments, then the stack arguments, that the
        # caller left above the saved FP and LR
        body, self._asm = self._asm, []
        moves  = [(self._location(arg), reg) for reg, arg in zip(self.PARAMS, arguments)]
        moves += [(self._location(arg), ('arg', i))
                  for i, arg in enumerate(arguments[len(self.PARAMS):])]
        self._emit_moves(moves)
        aout, self._asm = aout + self._asm, body
        return aout

    def _epilogue(self):
        aout = [self._get_label(self._end_label())]
        for k, reg in enumerate(self._saved):
            aout.append(self._get_asm('ldr', reg, f'[FP, #-{8*(k+1)}]'))
        aout += [
            self._get_asm('mov', 'SP', 'FP'),
            self._get_asm('ldp', 'FP', 'LR', '[SP]', '#16'),
        ]
        if self._name == 'main':
            aout.append(self._get_asm('mov', 'X0', '#0'))     # exit code 0
        aout.append(self._get_asm('ret'))
        return aout

    @classmethod
    def _global(cls, name, init):
        return [
            cls._get_asm('.data'),
            cls._get_asm('.p2align', '3'),
            cls._get_label(cls._varsymbol(name)),
            cls._get_asm('.quad', str(init)),
        ]

AsmGen.register(AsmGen_arm64_Darwin)

# --------------------------------------------------------------------
class AsmGen_arm64_Linux(AsmGen_arm64_Darwin):
    NAME    = 'arm64-linux'
    SYSTEM  = 'Linux'
    MACHINE = 'aarch64'

    # same calling convention as macOS for our purposes; only the
    # symbols and the addressing of the global variables differ
    TARGET = dc.replace(AsmGen_arm64_Darwin.TARGET, name = 'arm64-linux')

    @classmethod
    def _symbol(cls, name):
        return name

    def _format_global(self, name):
        symbol = self._varsymbol(name)
        return [
            ('adrp', 'X15', symbol),
            ('add', 'X15', 'X15', f':lo12:{symbol}'),
        ], '[X15]'

AsmGen.register(AsmGen_arm64_Linux)
