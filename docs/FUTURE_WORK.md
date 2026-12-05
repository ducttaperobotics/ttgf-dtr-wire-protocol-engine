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

- **Formal verification harness.** `formal/` is empty. Add a `piolite.sby` with named tasks and
  properties: TX FIFO occupancy <= 4 and no empty-consumption; valid OSR bit count; no duplicate TX
  acceptance per WR pulse; no enqueue for non-TX commands; open-drain output never drives high; reset
  brings control outputs to a known state. Model legal host timing as assumptions; add cover checks to
  avoid vacuous passes. Record depth/solver/assumptions.
- **Independent reference model + randomized testing.** Use the Python `Host`/device models for seeded
  randomized programs, legal host transactions, resets and FIFO boundaries, comparing observable pins
  every cycle; treat any unexpected `X` as failure. Add an independent expected-results path to catch
  shared model/RTL mistakes. Save seeds and counterexamples.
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
