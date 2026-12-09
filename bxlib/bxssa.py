# --------------------------------------------------------------------
from .bxtac import TAC, is_temp, root
from .bxcfg import CFG, Block

# ====================================================================
# Crude SSA generation (provided)
#
# Turns the control flow graph of a procedure into SSA form, following
# the four steps of the lecture:
#   1. at the top of every block but the entry, a phi-function for
#      every temporary that is live-in;
#   2. every definition gets a fresh version of its temporary;
#   3. inside a block, every use refers to the most recent version;
#   4. the arguments of the phi-functions are the versions reaching
#      the end of the predecessor blocks.
#
# Step 1 needs the live-in sets: the `liveness` function is yours
# (bxlib/bxdfopt.py). The parameters of the procedure keep their names
# (they are the version in force at the entry).

# --------------------------------------------------------------------
def uses(instr: TAC) -> list[str]:
    """The temporaries read by `instr`, in order (global variables
    excluded)"""
    match instr.opcode:
        case 'label' | 'jmp' | 'const' | 'nop' | 'call':
            return []
        case 'addr':            # names a memory location, reads no value
            return []
        case 'phi':
            return [x for x in instr.arguments[1::2] if is_temp(x)]
        case _:
            return [x for x in instr.arguments if is_temp(x)]

def defs(instr: TAC) -> list[str]:
    """The temporary written by `instr`, if any"""
    return [instr.result] if is_temp(instr.result) else []

def rewrite_uses(instr: TAC, fn):
    """Replace every temporary read by `instr` by `fn(temporary)`"""
    match instr.opcode:
        case 'label' | 'jmp' | 'const' | 'nop' | 'call' | 'addr':
            pass
        case 'phi':
            instr.arguments[1::2] = [fn(x) if is_temp(x) else x for x in instr.arguments[1::2]]
        case _:
            instr.arguments = [fn(x) if is_temp(x) else x for x in instr.arguments]

# --------------------------------------------------------------------
def isolate_entry(cfg: CFG):
    """Make sure that the entry block has no predecessor (a loop may
    start at the entry): if it has, a fresh empty block that jumps to
    it becomes the entry."""
    if cfg.predecessors()[cfg.entry]:
        labels = set(cfg.alias)
        k = 0
        while f'%.Lentry{k}' in labels:
            k += 1
        block = Block([f'%.Lentry{k}'], [], [TAC('jmp', [cfg.entry])])
        cfg._add(block)
        cfg.entry = block.name

# --------------------------------------------------------------------
def crude_ssa(cfg: CFG, parameters: list[str], liveness):
    """Rewrite `cfg` in place into (crude) SSA form. `liveness(cfg)`
    must return the pair of dictionaries (livein, liveout), mapping
    every instruction of the CFG to its live-in / live-out set."""

    isolate_entry(cfg)
    livein, _ = liveness(cfg)

    # step 1: phi-functions for the live-in temporaries
    for name in cfg.order:
        if name == cfg.entry:
            continue
        block = cfg.blocks[name]
        first = (block.body + block.jumps)[0]
        for temp in sorted(livein[first]):
            block.body.insert(0, TAC('phi', [], temp))

    # steps 2 and 3: version the definitions, update the uses
    counter = {}                # root -> last version number
    reaching = {}               # block -> {root: version reaching its end}

    def fresh(temp):
        counter[temp] = counter.get(temp, 0) + 1
        return f'{temp}.{counter[temp]}'

    for name in cfg.order:
        block   = cfg.blocks[name]
        current = {p: p for p in parameters} if name == cfg.entry else {}
        for instr in block.body + block.jumps:
            if instr.opcode != 'phi':
                rewrite_uses(instr, lambda x: current.get(x, x))
            for temp in defs(instr):
                current[temp] = instr.result = fresh(temp)
        reaching[name] = current

    # step 4: the arguments of the phi-functions
    for name in cfg.order:
        for instr in cfg.blocks[name].body:
            if instr.opcode != 'phi':
                break
            r = root(instr.result)
            for pred in sorted(cfg.predecessors()[name]):
                instr.arguments += [pred, reaching[pred].get(r, r)]
