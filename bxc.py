#! /usr/bin/env python3

# --------------------------------------------------------------------
# Requires Python3 >= 3.10

# --------------------------------------------------------------------
import argparse
import os
import platform
import pprint
import subprocess as sp
import sys

from bxlib.bxast        import *
from bxlib.bxerrors     import DefaultReporter
from bxlib.bxmm         import lower
from bxlib.bxcfg        import optimize
from bxlib.bxdfopt      import optimize as dfoptimize
from bxlib.bxregalloc   import allocate
from bxlib.bxregcheck   import check as regcheck
from bxlib.bxborrow     import lexical as borrowck_lexical, nll as borrowck_nll
from bxlib.bxtac        import TACProc, unit_to_string
from bxlib.bxtacrun     import run as runtac, TACError
from bxlib.bxasmgen     import AsmGen, AsmGenError
from bxlib.bxparser     import Parser
from bxlib.bxtychecker  import check as tycheck

# ====================================================================
# Parse command line arguments

def parse_args():
    parser = argparse.ArgumentParser(prog = os.path.basename(sys.argv[0]))

    parser.add_argument('input', help = 'input file (.bx)')

    parser.add_argument(
        '--dump-ast', action = 'store_true',
        help = 'print the AST on the standard output and exit')

    parser.add_argument(
        '--tac-only', action = 'store_true',
        help = 'stop after the generation of the TAC (.tac) file')

    parser.add_argument(
        '--no-cfg', action = 'store_true',
        help = 'skip the CFG simplifications (bxlib/bxcfg.py)')

    parser.add_argument(
        '-O', '--optimize', action = 'store_true',
        help = 'run the dataflow optimizations (bxlib/bxdfopt.py)')

    parser.add_argument(
        '-R', '--regalloc', action = 'store_true',
        help = 'allocate the temporaries to registers (bxlib/bxregalloc.py)')

    parser.add_argument(
        '--borrowck', choices = ('lexical', 'nll', 'none'), default = 'lexical',
        help = 'the borrow checker (bxlib/bxborrow.py): lexical (default), nll, or none')

    parser.add_argument(
        '--ssa', action = 'store_true',
        help = 'with -O: keep the TAC in SSA form (no assembly can be produced)')

    parser.add_argument(
        '--run-tac', action = 'store_true',
        help = 'interpret the TAC instead of compiling it to assembly')

    parser.add_argument(
        '--arch', choices = sorted(AsmGen.BACKENDS.keys()),
        help = 'target architecture (default: the current machine)')

    aout = parser.parse_args()

    if os.path.splitext(aout.input)[1].lower() != '.bx':
        parser.error('input filename must end with the .bx extension')

    return aout

# --------------------------------------------------------------------
def select_backend(arch):
    system, machine = platform.system(), platform.machine()

    if arch is None:
        backend = AsmGen.select_backend(system, machine)
        if backend is None:
            print(
                f'no assembly backend for this machine ({system}/{machine}): '
                f'use --arch to select one, or --tac-only',
                file = sys.stderr)
            exit(1)
    else:
        backend = AsmGen.get_backend(arch)

    native = (system, machine) == (backend.SYSTEM, backend.MACHINE)

    return backend, native

# ====================================================================
# Main entry point

def _main():
    args = parse_args()

    # The frontend (and your lowering) are recursive: allow deep ASTs
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))

    # Read the source file
    try:
        with open(args.input, 'r') as stream:
            prgm = stream.read()

    except IOError as e:
        print(f'cannot read input file {args.input}: {e}', file = sys.stderr)
        exit(1)

    # Frontend (provided): lexing, parsing, type checking.
    # Errors are reported on the standard error by `reporter`.
    reporter = DefaultReporter(source = prgm)
    prgm = Parser(reporter = reporter).parse(prgm)
    basename = os.path.splitext(args.input)[0]

    if prgm is None:
        exit(1)

    if not tycheck(prgm, reporter):
        exit(1)

    # Borrow checking (yours) on the typed AST: the scope rule (a
    # reference never outlives its variable) always, and the lexical
    # version of the aliasing rule unless --borrowck nll
    if args.borrowck != 'none':
        if not borrowck_lexical(prgm, reporter, aliasing = (args.borrowck == 'lexical')):
            exit(1)

    if args.dump_ast:
        pprint.pprint(prgm)
        exit(0)

    # Lowering: AST -> TAC (a list of global variables and procedures)
    unit = lower(prgm)

    # Borrow checking (yours), NLL version: on the control flow graph
    if args.borrowck == 'nll':
        ok = True
        for decl in unit:
            if isinstance(decl, TACProc):
                ok = borrowck_nll(decl, reporter) and ok
        if not ok:
            exit(1)

    # Control flow graph: simplify the body of every procedure
    if not args.no_cfg:
        for decl in unit:
            if isinstance(decl, TACProc):
                decl.body = optimize(decl.body)

    # Dataflow optimizations (SSA form, yours) of every procedure
    if args.optimize:
        try:
            for decl in unit:
                if isinstance(decl, TACProc):
                    decl.body = dfoptimize(decl.body, decl.arguments, keep_ssa = args.ssa)

        except NotImplementedError as e:
            print(f'-O: not implemented yet in bxlib/bxdfopt.py: {e}', file = sys.stderr)
            exit(1)

    # Register allocation (yours), for the target machine
    allocs = {}
    if args.regalloc:
        backend, _ = select_backend(args.arch)
        try:
            for decl in unit:
                if isinstance(decl, TACProc):
                    allocs[decl.name] = allocate(decl, backend.TARGET)
                    problems = regcheck(decl, allocs[decl.name], backend.TARGET)
                    if problems:
                        print(f'{args.input}: invalid register allocation of {decl.name}:',
                              file = sys.stderr)
                        for problem in problems[:10]:
                            print(f'  {problem}', file = sys.stderr)
                        exit(1)
                    temps = {x for i in decl.body for x in [i.result, *i.arguments]
                             if isinstance(x, str) and x.startswith('%') and not x.startswith('%.L')}
                    temps |= set(decl.arguments)
                    inregs = sum(1 for t in temps if allocs[decl.name].get(t) is not None)
                    print(f'{decl.name}: {len(temps)} temporaries, {inregs} in registers, '
                          f'{len(temps) - inregs} in the stack', file = sys.stderr)

        except NotImplementedError as e:
            print(f'-R: not implemented yet in bxlib/bxregalloc.py: {e}', file = sys.stderr)
            exit(1)

    # Write the TAC program, in its textual form (with the allocation
    # of every procedure, as comments)
    try:
        with open(f'{basename}.tac', 'w') as stream:
            for decl in unit:
                text = str(decl)
                if isinstance(decl, TACProc) and decl.name in allocs:
                    alloc = allocs[decl.name]
                    head, _, rest = text.partition('\n')
                    text = head + ''.join(
                        f'\n  // {t} -> {reg or "stack"}' for t, reg in sorted(alloc.items())
                    ) + '\n' + rest
                stream.write(text + '\n\n')

    except IOError as e:
        print(f'cannot write output file {basename}.tac: {e}', file = sys.stderr)
        exit(1)

    if args.tac_only:
        exit(0)

    if args.run_tac:
        try:
            runtac(unit)
        except TACError as e:
            print(f'{basename}.tac: {e}', file = sys.stderr)
            exit(1)
        exit(0)

    # Backend: TAC -> assembly -> executable
    backend, native = select_backend(args.arch)

    try:
        asm = backend.lower(unit, allocs)

    except AsmGenError as e:
        print(f'{args.input}: {e}', file = sys.stderr)
        exit(1)

    try:
        with open(f'{basename}.s', 'w') as stream:
            stream.write(asm)

    except IOError as e:
        print(f'cannot write output file {basename}.s: {e}', file = sys.stderr)
        exit(1)

    if not native:
        print(
            f'{basename}.s targets {backend.NAME}, not this machine: '
            'not assembling it', file = sys.stderr)
        exit(0)

    # Link with the runtime (print)
    runtime = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bxlib', 'bxruntime.c')

    try:
        sp.check_call(['gcc', '-o', f'{basename}.exe', f'{basename}.s', runtime])

    except FileNotFoundError:
        print('cannot find gcc: the executable has not been produced', file = sys.stderr)
        exit(1)

    except sp.CalledProcessError as e:
        print(f'gcc failed with exit code {e.returncode}', file = sys.stderr)
        exit(1)

# --------------------------------------------------------------------
if __name__ == '__main__':
    _main()
