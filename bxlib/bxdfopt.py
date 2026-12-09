# --------------------------------------------------------------------
from .bxtac import TAC, is_temp, root
from .bxcfg import CFG, Block
from .bxssa import crude_ssa, uses, defs, rewrite_uses

# ====================================================================
# Dataflow optimizations on the control flow graph in SSA form
# (reference solution of lab 4)

# instructions that may have an effect: never deleted
EFFECTFUL = {'div', 'mod', 'call', 'param', 'ret', 'jmp', 'label', 'nop', 'store'}

# --------------------------------------------------------------------
def liveness(cfg: CFG):
    """The live-in and live-out sets of every instruction of `cfg`,
    as two dictionaries indexed by the instructions."""

    instrs = {name: cfg.blocks[name].body + cfg.blocks[name].jumps for name in cfg.order}
    livein = {i: set(uses(i)) for seq in instrs.values() for i in seq}
    liveout = {i: set() for seq in instrs.values() for i in seq}

    def block_livein(name):
        seq = instrs[name]
        return livein[seq[0]] if seq else set()

    changed = True
    while changed:
        changed = False
        for name in cfg.order:
            seq = instrs[name]
            succ = set()
            for s in cfg.successors(name):
                succ |= block_livein(s)
            for instr in reversed(seq):
                out = succ
                new = set(uses(instr)) | (out - set(defs(instr)))
                if out != liveout[instr] or new != livein[instr]:
                    liveout[instr], livein[instr] = out, new
                    changed = True
                succ = livein[instr]

    return livein, liveout

# --------------------------------------------------------------------
def dse(cfg: CFG) -> int:
    """Global dead store elimination: delete the instructions without
    effect whose result is dead. Returns the number of deletions."""
    deleted = 0
    while True:
        _, liveout = liveness(cfg)
        dead = [
            (block, instr)
            for block in cfg.blocks.values()
            for instr in block.body
            if instr.opcode not in EFFECTFUL and is_temp(instr.result)
            and instr.result not in liveout[instr]
        ]
        if not dead:
            return deleted
        for block, instr in dead:
            block.body.remove(instr)
            deleted += 1

# --------------------------------------------------------------------
def gcp(cfg: CFG) -> int:
    """Global copy propagation, in SSA form: every `%u = copy %v`
    between temporaries is deleted and %u replaced by %v everywhere.
    Returns the number of copies deleted."""
    subst = {}
    for block in cfg.blocks.values():
        for instr in list(block.body):
            if instr.opcode == 'copy' and is_temp(instr.result) and is_temp(instr.arguments[0]):
                subst[instr.result] = instr.arguments[0]
                block.body.remove(instr)

    def resolve(x):
        while x in subst:
            x = subst[x]
        return x

    for block in cfg.blocks.values():
        for instr in block.body + block.jumps:
            rewrite_uses(instr, resolve)

    return len(subst)

# --------------------------------------------------------------------
def minimize(cfg: CFG) -> int:
    """Remove the phi-functions that make no choice: all their
    arguments are the same temporary (or their own result). Returns
    the number of phi-functions removed."""
    removed = 0
    while True:
        found = False
        for block in cfg.blocks.values():
            for instr in list(block.body):
                if instr.opcode != 'phi':
                    break
                choices = set(instr.arguments[1::2]) - {instr.result}
                if len(choices) == 1:
                    (value,) = choices
                    block.body[block.body.index(instr)] = TAC('copy', [value], instr.result)
                    found = True
                    removed += 1
        if not found:
            return removed
        gcp(cfg)

# --------------------------------------------------------------------
def destruct(cfg: CFG) -> int:
    """SSA destruction: the phi-functions of a block become copies on
    the edges coming from its predecessors. The copies of an edge go
    at the end of the predecessor when it has a single successor;
    otherwise the edge is split: a fresh block holds the copies and
    jumps to the successor (so that the copies never run on the way
    to another successor). The copies of an edge are parallel: they
    are ordered so that no source is overwritten before being read,
    with a temporary to break the cycles. Returns the number of
    copies inserted."""
    inserted = 0
    moves = {}                              # (pred, succ) -> [(dst, src)]
    for name in cfg.order:
        block = cfg.blocks[name]
        while block.body and block.body[0].opcode == 'phi':
            phi = block.body.pop(0)
            for pred, value in zip(phi.arguments[0::2], phi.arguments[1::2]):
                moves.setdefault((cfg.resolve(pred), name), []).append((phi.result, value))

    counter = [0]
    def fresh(prefix):
        counter[0] += 1
        return f'{prefix}{counter[0]}'

    def sequentialize(body, pairs):
        nonlocal inserted
        pending = [(d, s) for d, s in pairs if d != s]
        while pending:
            # a copy whose destination is not read by another pending copy
            ready = [p for p in pending if all(p[0] != s for q, s in pending if q != p[0])]
            if ready:
                dst, src = ready[0]
            else:                           # a cycle: save one source
                dst, src = pending[0]
                tmp = fresh('%_swap')
                body.append(TAC('copy', [src], tmp)); inserted += 1
                pending = [(d, tmp if s == src else s) for d, s in pending]
                continue
            body.append(TAC('copy', [src], dst)); inserted += 1
            pending.remove((dst, src))

    for (pred, succ), pairs in moves.items():
        pblock = cfg.blocks[pred]
        if len(cfg.successors(pred)) == 1:
            sequentialize(pblock.body, pairs)
        else:
            # split the edge pred -> succ
            label = fresh('%.Ledge')
            while label in cfg.alias:
                label = fresh('%.Ledge')
            edge = Block([label], [], [TAC('jmp', [succ])])
            sequentialize(edge.body, pairs)
            for jump in pblock.jumps:
                if jump.opcode != 'ret' and cfg.resolve(jump.arguments[-1]) == succ:
                    jump.arguments[-1] = label
            cfg._add(edge)
    return inserted

# ====================================================================
def optimize(body: list[TAC], parameters: list[str], keep_ssa: bool = False) -> list[TAC]:
    """Optimize the body of a procedure: SSA form, dead store
    elimination, copy propagation, then back to ordinary TAC (unless
    `keep_ssa`)."""
    cfg = CFG.of_tac(body)
    crude_ssa(cfg, parameters, liveness)
    dse(cfg)
    gcp(cfg)
    minimize(cfg)
    dse(cfg)
    if not keep_ssa:
        destruct(cfg)
    return cfg.to_tac()
