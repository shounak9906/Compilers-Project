# --------------------------------------------------------------------
from .bxtac    import TAC, TACProc, is_temp
from .bxcfg    import CFG
from .bxssa    import uses, defs
from .bxdfopt  import liveness
from .bxasmgen import Machine

# ====================================================================
# Register allocation by graph coloring (reference solution of lab 5)
#
# An allocation maps every temporary of a procedure to a register of
# the machine, or to None (the temporary is spilled: the backend gives
# it a stack slot).

Graph = dict[str, set[str]]     # node -> neighbors (symmetric)

# --------------------------------------------------------------------
def interference(cfg: CFG, parameters: list[str], machine: Machine) -> Graph:
    """The interference graph of a procedure. Its nodes are the
    temporaries, plus the caller-save registers of the machine (as
    precolored nodes): a temporary that is live across a call
    interferes with all of them. The parameters interfere with each
    other: they are all written at the entry."""
    livein, liveout = liveness(cfg)
    graph: Graph = {reg: set() for reg in machine.caller_save}

    def node(x):
        graph.setdefault(x, set())

    def edge(x, y):
        if x != y:
            node(x); node(y)
            graph[x].add(y); graph[y].add(x)

    for p in parameters:
        node(p)
    for i, p in enumerate(parameters):
        for q in parameters[i+1:]:
            edge(p, q)
    for block in cfg.blocks.values():
        for instr in block.body + block.jumps:
            for x in uses(instr) + defs(instr):
                node(x)
            live = sorted(livein[instr])
            for i, x in enumerate(live):
                for y in live[i+1:]:
                    edge(x, y)
            for d in defs(instr):
                for y in liveout[instr]:
                    edge(d, y)
            if instr.opcode == 'call':
                for y in liveout[instr]:
                    for reg in machine.caller_save:
                        edge(y, reg)
    return graph

# --------------------------------------------------------------------
def mcs(graph: Graph, machine: Machine) -> list[str]:
    """A simplicial elimination ordering of the temporaries by maximum
    cardinality search (the precolored registers count as already
    ordered)."""
    weight = {v: 0 for v in graph if v not in machine.registers}
    for reg in machine.registers:
        for w in graph.get(reg, ()):
            if w in weight:
                weight[w] += 1
    order = []
    while weight:
        v = max(weight, key = lambda x: (weight[x], x))  # ties: deterministic
        order.append(v)
        del weight[v]
        for w in graph[v]:
            if w in weight:
                weight[w] += 1
    return order

# --------------------------------------------------------------------
def color(graph: Graph, order: list[str], machine: Machine,
          wishes: dict[str, str] = {}) -> dict[str, str | None]:
    """Greedy coloring with the registers of the machine, in the given
    order; a temporary that gets no register is spilled (None).
    `wishes` (biased coloring, the extension of the assignment) maps
    temporaries to the register to try first."""
    col = {reg: reg for reg in machine.registers if reg in graph}
    for v in order:
        taken = {col[w] for w in graph[v] if col.get(w) is not None}
        candidates = machine.registers
        if wishes.get(v) in machine.registers:
            candidates = (wishes[v],) + machine.registers
        col[v] = next((reg for reg in candidates if reg not in taken), None)
    return {v: c for v, c in col.items() if v not in machine.registers}

# --------------------------------------------------------------------
def biases(proc: TACProc, cfg: CFG, machine: Machine) -> dict[str, str]:
    """The register each temporary would best live in: the i-th
    parameter in the i-th argument register; a temporary only read
    by a `param i` in the i-th argument register too."""
    wishes = {}
    for i, p in enumerate(proc.arguments[:len(machine.arguments)]):
        wishes[p] = machine.arguments[i]
    reads = {}
    for block in cfg.blocks.values():
        for instr in block.body + block.jumps:
            for x in uses(instr):
                reads.setdefault(x, []).append(instr)
    for temp, instrs in reads.items():
        if temp in wishes or len(instrs) != 1:
            continue
        instr = instrs[0]
        if instr.opcode == 'param' and instr.arguments[0] <= len(machine.arguments):
            wishes[temp] = machine.arguments[instr.arguments[0] - 1]
    return wishes

# ====================================================================
def allocate(proc: TACProc, machine: Machine) -> dict[str, str | None]:
    """The allocation of the temporaries of `proc`, including its
    parameters: temporary -> register or None (spilled)."""
    cfg   = CFG.of_tac(proc.body)
    graph = interference(cfg, proc.arguments, machine)
    alloc = color(graph, mcs(graph, machine), machine, biases(proc, cfg, machine))
    for temp in proc.pinned:        # address taken: must live in the stack
        alloc[temp] = None
    return alloc
