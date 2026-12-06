# Future work — piolite

Deferred engineering items identified during tapeout validation (2026-12-05). None of these block the
current build on their own; they are tracked here so they are not lost. See `signoff/FINDINGS.md` for
the findings that motivated them.

## Toolchain / reproducibility

- **Make the cocotb run robust to oss-cad-suite on `PATH`.** The oss-cad-suite `vvp`/`iverilog` are
  wrapper scripts that `export PYTHONHOME`/`PYTHONEXECUTABLE` to the bundled Python, which hijacks
  cocotb's embedded interpreter (see F-001). Options: (a) a `make sim` target / `test/run.sh` that
  strips `/opt/oss-cad-suite` from `PATH` for the simulator invocation; (b) pin the simulator to
  `/usr/bin/vvp` explicitly; (c) adopt oss-cad-suite's bundled cocotb end-to-end instead of the venv.
  Document the chosen approach in `test/README.md` so CI and local runs match.

## Verification depth

- ~~**Formal verification harness.**~~ **DONE** (branch `add/formal`, post-freeze; submission
  unaffected). `formal/piolite.sby` with named `bmc`/`prove`/`cover` tasks; properties in a fenced
  `` `ifdef FORMAL `` block in `src/piolite.v` (compiled out of the tapeout flow). All seven cover the
  §6 list — TX FIFO occupancy <= 4, no empty-consumption, OSR count <= 8, no duplicate TX acceptance
  per WR, no enqueue for non-TX, open-drain never drives high, reset to a known state. `prove` returns
  an **unbounded** pass (basecase 20 + temporal induction); `bmc` pass to 20; `cover` pass (non-vacuous).
  The properties are structural, so they need no host-timing assumptions. See `formal/FORMAL_PRIMER.md`
  and the §6 Result note in `signoff/VALIDATION.md`.
- **Randomized model-vs-RTL (differential testing).** *Next step for §6 — pieces are in place.*
  `tools/piolite_model.py` (`class PioliteModel`, `step(ui_in, uio_in, rst_n=1)`) is a cycle-accurate
  reference with the same interface as the chip. Build a cocotb test (new module wired in via
  `COCOTB_TEST_MODULES`) that, for each `random.Random(seed)`: generates a random legal program
  (`tools/piolite_asm.py`) and a random legal host transaction stream (load / exec / tx / rx / flush,
  resets, FIFO boundary hammering), drives the *identical* per-cycle input to both the model and the
  RTL, and after every clock asserts `uo_out`/`uio_out`/`uio_oe` match and the RTL has no unexpected
  `X`. On mismatch, print the seed and the diverging cycle (one-command repro). Guard against a shared
  model/RTL misreading by adding one *independent* golden on at least one path — e.g. decode the
  emitted UART or WS2812 waveform with a separate decoder, not just model-vs-RTL. Save seeds and any
  counterexamples under `test/`.
- **Gate-level equivalence with `eqy`.** *Next step for §6 — `eqy` v0.70 and the inputs are on hand.*
  Prove the taped-out netlist is logically identical to the RTL, over all inputs (stronger than the
  22/22 directed gate-level sim, which only samples vectors). Gold = `src/project.v` + `src/piolite.v`
  elaborated as `tt_um_ducttaperobotics_piolite` (do **not** define `FORMAL` — no asserts in an
  equivalence run). Gate = the signoff netlist
  `.private/artifacts/canonical/GDS_logs/runs/wokwi/final/nl/tt_um_ducttaperobotics_piolite.nl.v`, read
  together with the GF180 cell models
  (`$PDK_ROOT/gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0/verilog/{gf180mcu_fd_sc_mcu7t5v0,primitives}.v`;
  confirm the variant your build used). Write `formal/piolite_eqy.eqy` with `[gold]`/`[gate]` sections
  and a `use sby` / `engine smtbmc z3` strategy, then `eqy -f formal/piolite_eqy.eqy`. Expect the
  wrinkle that synthesis may rename flops — if auto-matching is incomplete, add a match file or extra
  `opt_clean`/`clean` passes. Catches bad constraints, stray `dont_touch`, and synthesis bugs. (See
  `formal/README.md` "Next steps" for the command skeleton.)
- **Full directed ISA + host coverage (VALIDATION.md section 5).** Systematically exercise every opcode,
  branch boundary, delay, side-set, bit order, program wraparound; host-interface edge cases (WR held
  high, exactly one acceptance, backpressure, MODE change timing after WR falls, async phase sweeps);
  FIFO corners (ordering, wraparound, simultaneous r/w, starvation, flush, RX overrun priority);
  four-state reset/power-up. Wire new modules into CI via `COCOTB_TEST_MODULES`.

## Physical quality (non-blocking)

- **Max-slew / max-cap cleanup (F-003).** 367 max-slew violations at `nom_ss_125C_3v00` (worst
  ~6.48 ns vs 3.0 ns limit) and 1 max-cap on a clock buffer. Absorbed by the large setup margin and
  clean fast-corner hold, so non-blocking, but a future re-harden could reduce them (buffering, target
  density, or a tighter clock that triggers the resizer to clean slew).

## Datasheet / spec hygiene

- **Single source of truth for the operating clock (F-002).** Reconcile `info.yaml clock_hz`,
  `src/config.json CLOCK_PERIOD`, and the demo programs' assumed 8 MHz so the datasheet matches the
  signed-off silicon. If 8 MHz is to be the official spec, re-harden at `CLOCK_PERIOD` <= 125 ns and
  re-run full signoff.

## Nice-to-have

- Document the bundled-data host timing contract (setup/hold of bus/MODE around WR) and validate host
  drivers against it.
- Automated post-silicon bring-up/diagnostic sequence (loopback UART, WS2812 pattern, I2C probe).
