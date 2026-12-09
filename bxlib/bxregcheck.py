# --------------------------------------------------------------------
from .bxtac    import TACProc, is_temp
from .bxcfg    import CFG
from .bxssa    import uses, defs
from .bxdfopt  import liveness
from .bxasmgen import Machine

# ====================================================================
# Validation of a register allocation (provided)
#
# `check` returns the list of the problems found in an allocation;
# an empty list means that the backend can use it safely.

def check(proc: TACProc, alloc: dict, machine: Machine) -> list[str]:
    problems = []
    cfg = CFG.of_tac(proc.body)
    livein, liveout = liveness(cfg)

    def where(x):
        return alloc.get(x)

    for temp, reg in alloc.items():
        if not is_temp(temp):
            problems.append(f'{temp!r} is not a temporary')
        elif reg is not None and reg not in machine.registers:
            problems.append(f'{temp} -> {reg}: not an allocatable register of {machine.name}')

    for temp in sorted(proc.pinned):
        if alloc.get(temp) is not None:
            problems.append(f'{temp} has its address taken and cannot be in a register ({alloc[temp]})')

    for i, x in enumerate(proc.arguments):
        for y in proc.arguments[i+1:]:
            if where(x) is not None and where(x) == where(y):
                problems.append(f'the parameters {x} and {y} share {where(x)}')

    seen = set()
    for block in cfg.blocks.values():
        for instr in block.body + block.jumps:
            live = sorted(livein[instr])
            for i, x in enumerate(live):
                for y in live[i+1:]:
                    if where(x) is not None and where(x) == where(y) and (x, y) not in seen:
                        seen.add((x, y))
                        problems.append(f'{x} and {y} are both live before `{instr}` and share {where(x)}')
            for d in defs(instr):
                for y in liveout[instr]:
                    if d != y and where(d) is not None and where(d) == where(y) and (d, y) not in seen:
                        seen.add((d, y))
                        problems.append(f'{d} is written by `{instr}` while {y} is live, both in {where(d)}')
            if instr.opcode == 'call':
                for y in sorted(liveout[instr]):
                    if where(y) in machine.caller_save:
                        problems.append(f'{y} is live across `{instr}` in the caller-save register {where(y)}')
    return problems
