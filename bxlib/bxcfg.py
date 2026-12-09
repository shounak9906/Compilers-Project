# --------------------------------------------------------------------
import dataclasses as dc

from .bxtac import TAC, JUMPS

# ====================================================================
# Control flow graphs of TAC procedures
#
# A basic block starts with one or more labels, has a body of ordinary
# instructions, and ends with zero or more conditional jumps followed
# by an unconditional `jmp`, or with `ret`. Calls are ordinary
# instructions: the control flow graph is that of one procedure.

@dc.dataclass
class Block:
    labels: list[str]           # labels[0] is the canonical one
    body  : list[TAC]
    jumps : list[TAC]           # [jcc, ..., jmp] or [ret]

    name = property(lambda self: self.labels[0])

    def successors(self) -> list[str]:
        aout = []
        for instr in self.jumps:
            if instr.opcode == 'ret':
                continue
            target = instr.arguments[-1]
            if target not in aout:
                aout.append(target)
        return aout

# --------------------------------------------------------------------
# what a conditional jump tells about the sign of its argument
SIGNS = {
    'jz'  : frozenset({'zero'}),
    'jnz' : frozenset({'neg', 'pos'}),
    'jl'  : frozenset({'neg'}),
    'jnl' : frozenset({'zero', 'pos'}),
    'jle' : frozenset({'neg', 'zero'}),
    'jnle': frozenset({'pos'}),
}
ALLSIGNS = frozenset({'neg', 'zero', 'pos'})

NEGATE = {
    'jz': 'jnz', 'jnz': 'jz', 'jl': 'jnl', 'jnl': 'jl', 'jle': 'jnle', 'jnle': 'jle',
}

def is_jump(instr: TAC) -> bool:
    return instr.opcode in JUMPS or instr.opcode in ('jmp', 'ret')

# ====================================================================
class CFG:
    def __init__(self, blocks: list[Block], entry: str):
        self.blocks = {}        # canonical label -> block
        self.alias  = {}        # any label -> canonical label
        self.entry  = entry
        self.order  = []        # canonical labels, in inference order
        for block in blocks:
            self._add(block)

    def _add(self, block: Block):
        self.blocks[block.name] = block
        self.order.append(block.name)
        for label in block.labels:
            self.alias[label] = block.name

    def _remove(self, name: str):
        block = self.blocks.pop(name)
        self.order.remove(name)
        for label in block.labels:
            del self.alias[label]

    def resolve(self, label: str) -> str:
        return self.alias[label]

    def successors(self, name: str) -> list[str]:
        return [self.resolve(l) for l in self.blocks[name].successors()]

    def predecessors(self) -> dict[str, set[str]]:
        preds = {name: set() for name in self.blocks}
        for name in self.order:
            for succ in self.successors(name):
                preds[succ].add(name)
        return preds

    # ---- inference ------------------------------------------------
    @classmethod
    def of_tac(cls, body: list[TAC]) -> 'CFG':
        labels = {i.arguments[0] for i in body if i.opcode == 'label'}
        counter = [0]
        def fresh():
            while True:
                counter[0] += 1
                label = f'%.Lc{counter[0]}'
                if label not in labels:
                    labels.add(label)
                    return label

        # steps 1 & 2: an entry label, and a label after every
        # terminator that is not followed by a label or a jump
        instrs = []
        if not body or body[0].opcode != 'label':
            instrs.append(TAC('label', [fresh()]))
        for i, instr in enumerate(body):
            instrs.append(instr)
            nxt = body[i+1] if i + 1 < len(body) else None
            if nxt is not None and nxt.opcode != 'label':
                # a new block starts after `jmp`/`ret`, and after a
                # conditional jump followed by an ordinary instruction
                if instr.opcode in ('jmp', 'ret') or (is_jump(instr) and not is_jump(nxt)):
                    instrs.append(TAC('label', [fresh()]))
        entry = instrs[0].arguments[0]

        # step 3: accumulate the blocks
        blocks = []
        i = 0
        while i < len(instrs):
            assert instrs[i].opcode == 'label', instrs[i]
            block = Block([], [], [])
            while i < len(instrs) and instrs[i].opcode == 'label':
                block.labels.append(instrs[i].arguments[0]); i += 1
            while i < len(instrs) and instrs[i].opcode != 'label' and not is_jump(instrs[i]):
                block.body.append(instrs[i]); i += 1
            while i < len(instrs) and is_jump(instrs[i]):
                block.jumps.append(instrs[i]); i += 1
                if block.jumps[-1].opcode in ('jmp', 'ret'):
                    break
            # step 4: no fall-through
            if not block.jumps or block.jumps[-1].opcode not in ('jmp', 'ret'):
                if i < len(instrs):
                    block.jumps.append(TAC('jmp', [instrs[i].arguments[0]]))
                else:
                    block.jumps.append(TAC('ret', []))
            blocks.append(block)

        return cls(blocks, entry)

    # ---- serialization --------------------------------------------
    def to_tac(self) -> list[TAC]:
        scheduled, schedule = set(), []
        pending = [self.entry] + [n for n in self.order if n != self.entry]
        while pending:
            current = pending.pop(0)
            if current in scheduled:
                continue
            while current is not None:
                schedule.append(current); scheduled.add(current)
                # prefer the target of the final jmp, so that it falls through
                current = next(
                    (s for s in reversed(self.successors(current)) if s not in scheduled),
                    None)

        aout = []
        for k, name in enumerate(schedule):
            block = self.blocks[name]
            nxt   = schedule[k+1] if k + 1 < len(schedule) else None
            jumps = [TAC(j.opcode, list(j.arguments), j.result, position = j.position) for j in block.jumps]
            # fall-through simplifications (not for an empty block: its
            # labels would merge with the next block's, see bxtacrun.py)
            if not block.body and len(jumps) == 1:
                pass
            elif jumps[-1].opcode == 'jmp' and self.resolve(jumps[-1].arguments[0]) == nxt:
                jumps.pop()
                if len(jumps) == 1 and jumps[0].opcode in JUMPS:
                    pass
            elif (len(jumps) == 2 and jumps[0].opcode in JUMPS
                  and self.resolve(jumps[0].arguments[1]) == nxt):
                jcc, jmp = jumps
                jumps = [TAC(NEGATE[jcc.opcode], [jcc.arguments[0], jmp.arguments[0]])]
            for label in block.labels:
                aout.append(TAC('label', [label]))
            aout.extend(block.body)
            aout.extend(jumps)
        return aout

    # ---- simplifications ------------------------------------------
    def uce(self) -> bool:
        seen, stack = set(), [self.entry]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            stack.extend(self.successors(name))
        dead = [name for name in self.order if name not in seen]
        for name in dead:
            self._remove(name)
        return bool(dead)

    def coalesce(self) -> bool:
        changed = False
        preds = self.predecessors()
        for name in list(self.order):
            if name not in self.blocks:
                continue
            b1 = self.blocks[name]
            succ = self.successors(name)
            if len(succ) != 1 or succ[0] == name:
                continue
            b2name = succ[0]
            if b2name == self.entry or preds[b2name] != {name}:
                continue
            b2 = self.blocks[b2name]
            b1.body.extend(b2.body)
            b1.jumps = b2.jumps
            self._remove(b2name)
            preds = self.predecessors()
            changed = True
        return changed

    def _final_target(self, label: str) -> str:
        """follow chains of jump blocks (empty body, single `jmp`)"""
        seen = set()
        while True:
            name  = self.resolve(label)
            block = self.blocks[name]
            if name in seen or block.body or len(block.jumps) != 1 \
               or block.jumps[0].opcode != 'jmp':
                return label
            seen.add(name)
            label = block.jumps[0].arguments[0]

    def thread_jumps(self) -> bool:
        changed = False
        for name in self.order:
            for instr in self.blocks[name].jumps:
                if instr.opcode == 'ret':
                    continue
                target = self._final_target(instr.arguments[-1])
                if self.resolve(target) != self.resolve(instr.arguments[-1]):
                    instr.arguments[-1] = target
                    changed = True
        return changed

    def thread_conditionals(self) -> bool:
        changed = False
        preds = self.predecessors()
        for name in self.order:
            if name == self.entry or len(preds[name]) != 1:
                continue
            (pname,) = preds[name]
            facts = self._facts_on_entry(pname, name)
            if not facts:
                continue
            block   = self.blocks[name]
            written = {i.result for i in block.body if i.result is not None}
            # a call may write any global variable
            calls   = any(i.opcode == 'call' for i in block.body)
            facts   = {t: s for t, s in facts.items()
                       if t not in written and not (calls and t.startswith('@'))}
            newjumps = []
            for instr in block.jumps:
                if instr.opcode in JUMPS and instr.arguments[0] in facts:
                    known = facts[instr.arguments[0]]
                    cond  = SIGNS[instr.opcode]
                    if known <= cond:               # always taken
                        newjumps.append(TAC('jmp', [instr.arguments[1]]))
                        changed = True
                        break
                    if not (known & cond):          # never taken
                        changed = True
                        continue
                    facts[instr.arguments[0]] = known - cond
                newjumps.append(instr)
            block.jumps = newjumps
        return changed

    def _facts_on_entry(self, pname: str, name: str) -> dict[str, frozenset]:
        """what the single edge pname -> name tells about temporaries"""
        jumps = self.blocks[pname].jumps
        edges = [k for k, j in enumerate(jumps)
                 if j.opcode != 'ret' and self.resolve(j.arguments[-1]) == name]
        if len(edges) != 1:
            return {}
        k = edges[0]
        facts = {}
        for j in jumps[:k]:
            if j.opcode in JUMPS:       # not taken
                t = j.arguments[0]
                facts[t] = facts.get(t, ALLSIGNS) - SIGNS[j.opcode]
        if jumps[k].opcode in JUMPS:    # taken
            t = jumps[k].arguments[0]
            facts[t] = facts.get(t, ALLSIGNS) & SIGNS[jumps[k].opcode]
        return facts

    def simplify(self):
        for _ in range(1000):
            changed = self.uce()
            changed = self.coalesce() or changed
            changed = self.thread_jumps() or changed
            changed = self.thread_conditionals() or changed
            if not changed:
                break

# ====================================================================
def optimize(body: list[TAC]) -> list[TAC]:
    """Build the CFG of a procedure body, simplify it, and serialize
    it back to TAC."""
    cfg = CFG.of_tac(body)
    cfg.simplify()
    return cfg.to_tac()
