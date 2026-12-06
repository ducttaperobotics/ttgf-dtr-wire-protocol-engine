# Formal verification of piolite

SymbiYosys properties for the piolite core (VALIDATION.md section 6). This confirms a handful of
control-path invariants on the taped-out RTL; it is run on a branch and does not touch the frozen
tapeout submission. For the concepts, read `formal/FORMAL_PRIMER.md`.

## Run it yourself

The tools (`yosys`, `sby`, `z3`) come from the oss-cad-suite. Source its environment first — unlike
the cocotb flow, formal *wants* the suite on PATH.

    source /opt/oss-cad-suite/environment
    cd formal
    sby -f piolite.sby          # all three tasks: bmc, prove, cover
    sby -f piolite.sby prove    # just the unbounded proof
    sby -f piolite.sby bmc      # just the bounded check

Expect three passes (a few seconds each):

    [piolite_bmc]   DONE (PASS, rc=0)
    [piolite_prove] DONE (PASS, rc=0)      <- "Temporal induction successful" = unbounded proof
    [piolite_cover] DONE (PASS, rc=0)

`prove` is the one that matters: a pass there is a proof for all time, not just to some depth. A
failure instead prints `DONE (FAIL, rc=2)` and writes `piolite_<task>/engine_0/trace.vcd` — open it
in `gtkwave` and read backwards from the violated cycle. The working dirs and `*.vcd` traces are
build output (gitignored), not checked in.

## What it checks

The properties are a fenced `` `ifdef FORMAL `` block at the end of `src/piolite.v`; `piolite.sby`
turns them on with `-DFORMAL`. The LibreLane/tapeout flow never defines `FORMAL`, so the block is
compiled out there and the synthesized netlist is byte-identical — the chip RTL is not changed for
verification.

Asserted (true every cycle, no host-timing assumptions):

- open-drain never drives a pin high, and never enables + drives-high together (bus-safe);
- only MODE-0 (TX) enqueues a byte; the OSR is never loaded from an empty FIFO;
- at most one byte is accepted per WR pulse;
- the 4-deep TX FIFO never exceeds occupancy 4; the OSR bit count stays in range.

Covered (so the asserts are not vacuous): a byte can be accepted, a byte can be consumed, and the
FIFO can fill.

## Next steps (rest of VALIDATION.md §6)

Two further §6 items are not yet done; both are feasible with tools already installed. Detail and
rationale are in `docs/FUTURE_WORK.md` ("Verification depth").

**1. Gate-level equivalence with `eqy`** — prove the taped-out netlist is logically identical to the
RTL over all inputs (stronger than the 22/22 directed gate-level sim). `eqy` v0.70 is in the
oss-cad-suite. Create `formal/piolite_eqy.eqy` along these lines, then run `eqy -f formal/piolite_eqy.eqy`:

    [options]
    depth 20

    [gold]
    read_verilog -sv ../src/piolite.v ../src/project.v
    prep -flatten -top tt_um_ducttaperobotics_piolite

    [gate]
    # GF180 cell models first (confirm the variant your build used, e.g. gf180mcuC), then the netlist
    read_verilog $PDK_ROOT/gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0/verilog/primitives.v
    read_verilog $PDK_ROOT/gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0/verilog/gf180mcu_fd_sc_mcu7t5v0.v
    read_verilog ../.private/artifacts/canonical/GDS_logs/runs/wokwi/final/nl/tt_um_ducttaperobotics_piolite.nl.v
    prep -flatten -top tt_um_ducttaperobotics_piolite

    [strategy sat]
    use sby
    engine smtbmc z3

Do **not** define `FORMAL` for the gold side — equivalence checks logic, not assertions. If synthesis
renamed flops and auto-matching is incomplete, add a `[match]` file or extra `opt_clean` passes.

**2. Randomized model-vs-RTL (differential testing)** — this one lives in cocotb, not here:
`tools/piolite_model.py` is a cycle-accurate reference; drive the same random legal stimulus into it
and the RTL and compare pins every cycle, saving seeds. See `docs/FUTURE_WORK.md`.

## Layout

- `piolite.sby` — the harness (tasks, depth, engine).
- properties — in `src/piolite.v` under `` `ifdef FORMAL ``.
- `piolite_<task>/` — per-task working dirs sby creates; a `FAIL` leaves a `.vcd` trace in
  `engine_0/`. These are build output, not checked in.
