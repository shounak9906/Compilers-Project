# --------------------------------------------------------------------
import dataclasses as dc

from typing import Optional as Opt

from .bxast import Range

# ====================================================================
# Three-Address Code

# BX operator names (as produced by the parser) -> TAC opcodes
OPCODES = {
    'opposite'              : 'neg',
    'addition'              : 'add',
    'subtraction'           : 'sub',
    'multiplication'        : 'mul',
    'division'              : 'div',
    'modulus'               : 'mod',
    'bitwise-negation'      : 'not',
    'bitwise-and'           : 'and',
    'bitwise-or'            :  'or',
    'bitwise-xor'           : 'xor',
    'left-shift'            : 'shl',
    'arithmetic-right-shift': 'shr',
}

# Conditional jumps: opcode -> condition on the (integer) argument.
# Control also has `jmp LABEL`, `ret` / `ret VALUE` (exit from the
# procedure), and `param N, VALUE` / `RESULT = call @PROC, N` for calls.
#
# Memory (project): a variable whose address is taken is a *pinned*
# temporary, that lives in the stack and is only ever named by
# `REF = addr TEMP, MUT` (MUT is 1 for `&mut`, 0 for `&`); its value
# is read with `RESULT = load REF` and written with `store REF, VALUE`.
#
# In SSA form (lab 4), a block may start with phi-functions:
# `RESULT = phi LABEL1, VALUE1, LABEL2, VALUE2, ...` takes the value
# coming from the predecessor block the control comes from. Versioned
# temporaries are written `%x.3` (root `%x`, version 3).
JUMPS = {
    'jz'  : '== 0',
    'jnz' : '!= 0',
    'jl'  : '< 0' ,
    'jnl' : '>= 0',
    'jle' : '<= 0',
    'jnle': '> 0' ,
}

# --------------------------------------------------------------------
@dc.dataclass(eq = False)   # instructions are compared by identity
class TAC:
    opcode    : str
    arguments : list[str | int]
    result    : Opt[str] = None
    position  : Opt[Range] = dc.field(default = None, compare = False, repr = False)

    def __str__(self):
        if self.opcode == 'label':
            return f'{self.arguments[0]}:'
        aout = self.opcode
        if self.opcode == 'phi':
            pairs = zip(self.arguments[0::2], self.arguments[1::2])
            aout += ' ' + ', '.join(f'{l}:{v}' for l, v in pairs)
        elif self.arguments:
            aout += ' ' + ', '.join(str(x) for x in self.arguments)
        if self.result is not None:
            aout = f'{self.result} = {aout}'
        return aout + ';'

# --------------------------------------------------------------------
# A TAC program (compilation unit) is a list of global variables and
# procedures. Globals are named `@x` and are valid operands wherever a
# temporary is. Procedures are named `@f`; their parameters are the
# named temporaries `%x`.

@dc.dataclass
class TACVar:
    name  : str                 # @x
    init  : int

    def __str__(self):
        return f'var {self.name} = {self.init};'

@dc.dataclass
class TACProc:
    name      : str             # @f
    arguments : list[str]       # [%x, %y]
    body      : list[TAC]
    names     : dict[str, str] = dc.field(default_factory = dict)   # temporary -> source variable
    pinned    : set[str] = dc.field(default_factory = set)          # temporaries living in memory

    def __str__(self):
        head = self.name
        if self.arguments:
            head += '(' + ', '.join(self.arguments) + ')'
        lines = [f'proc {head}:']
        for instr in self.body:
            lines.append(str(instr) if instr.opcode == 'label' else f'  {instr}')
        return '\n'.join(lines)

TACUnit = list[TACVar | TACProc]

# --------------------------------------------------------------------
def is_temp(x) -> bool:
    """a temporary (`%0`, `%x`, `%x.3`), as opposed to a global variable"""
    return isinstance(x, str) and x.startswith('%') and not x.startswith('%.L')

def is_global(x) -> bool:
    return isinstance(x, str) and x.startswith('@')

def root(temp: str) -> str:
    """the root of a versioned temporary: root('%x.3') == '%x'"""
    base, _, version = temp.rpartition('.')
    return base if base and version.isdigit() else temp

# --------------------------------------------------------------------
def unit_to_string(unit: TACUnit) -> str:
    """The textual form of a TAC program"""
    return '\n\n'.join(str(decl) for decl in unit) + '\n'
