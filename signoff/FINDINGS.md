# Piolite — tapeout validation findings

Date started: 2026-12-05
Baseline commit: `a2be309a1a7bad0b938893bd3433b0550246b90a` (branch `tapeout-verification`)
RTL is byte-identical to the last successful GDS build `01cd1b7` (`git diff 01cd1b7 HEAD -- src/ info.yaml` is empty), so that build's physical reports apply to this RTL.

Legend: **PASS** / **FAIL** / **BLOCKED** / **DEFERRED**. Each item records source, reproduction, expected vs observed, severity, mitigation and verification.

---

## F-001 — cocotb/libpython embedding blocker (tooling) — RESOLVED

- **Severity:** P0 blocker (tooling only; no silicon impact).
- **Source:** `make SIM=icarus` in `test/` aborted before any test ran.
- **Observed:**
  ```
  ERROR pygpi  Unexpected sys.executable value
    (expected '.../.venv/bin/python', got '/opt/oss-cad-suite/bin/tabbypy3')
  TypeError: load_entry() missing 1 required positional argument: 'argv'
  ```
- **Root cause:** `/opt/oss-cad-suite/bin` precedes `/usr/bin` on `PATH`, so `vvp` resolves to
  oss-cad-suite's **wrapper script** (`/opt/oss-cad-suite/bin/vvp`), which unconditionally does
  `export PYTHONHOME=/opt/oss-cad-suite` and `export PYTHONEXECUTABLE=.../tabbypy3`. That forces the
  simulator to embed oss-cad-suite's bundled Python (3.11.x) and its bundled **dev-build** cocotb
  (`2.1.0.dev0`, installed via `.pth` egg in `/opt/oss-cad-suite/lib/python3.11/site-packages`), while
  the Makefile loads the **venv's** stable `libcocotbvpi_icarus.so` (`2.1.0`). The `load_entry()`
  signature differs between the two cocotb builds → `TypeError`.
- **Fix (no code change):** keep oss-cad-suite off `PATH` for the cocotb run so the matched standalone
  set is used — system Icarus `iverilog`/`vvp` v12 at `/usr/bin` (plain ELF binaries that respect the
  venv) + venv cocotb 2.1.0 + venv Python 3.11.18. This matches `VALIDATION.md` §2 ("use a fresh shell
  without OSS CAD Suite activated") and §6 ("keep formal tools in a separate shell").
  ```bash
  # from test/, venv active:
  export PATH="$(echo "$PATH" | tr ':' '\n' | grep -v '/opt/oss-cad-suite' | paste -sd:)"
  make clean && make SIM=icarus
  ```
- **Verification:** regression now runs end-to-end on venv cocotb 2.1.0 (see F-002-baseline). Log:
  `.private/logs/baseline-rtl.log`.
- **Note:** oss-cad-suite remains correct for the formal tools (yosys/sby/z3) in its own shell. A
  convenience wrapper and a permanent fix are proposed in `docs/FUTURE_WORK.md`.

---

## PASS — Baseline RTL regression (VALIDATION.md §3)

- **Severity:** P0.
- **Command:** `make clean && make SIM=icarus` (oss-cad-suite off `PATH`), venv cocotb 2.1.0,
  Icarus 12.0, module `test` (7 tests).
- **Result:** **PASS — TESTS=7 PASS=7 FAIL=0 SKIP=0.** `check_results results.xml` exit 0;
  XML reports `tests="7" failures="0" errors="0"` with 7 distinct named testcases (fresh,
  mtime 2026-12-05 15:56). Tests: `test_uart_tx`, `test_uart_rx_slow_host`, `test_uart_rx_overrun`,
  `test_ws2812_host_hiccup`, `test_ws2812_starved`, `test_tx_fifo_backpressure_and_flush`,
  `test_i2c_master`.
- **Evidence:** `.private/logs/baseline-rtl.log`, `.private/logs/baseline-results.xml`.

---

## PASS — CI gate-level regression on the signed-off netlist (VALIDATION.md §7)

- **Severity:** P0.
- **Source:** GDS CI run `47562658659` (`01cd1b7`), `gl_test` job; artifact `gatelevel_test_results`.
- **Result:** **PASS — tests="7" failures="0" errors="0"** against the post-layout gate-level netlist
  (same 7 cocotb tests). This is strong evidence the netlist reproduces RTL behaviour.
- **Evidence:** `.private/artifacts/baseline/gatelevel_test_results/results.xml`.
- **Remaining:** gate-level sim here was not re-run locally (needs PDK + `gate_level_netlist.v`);
  the CI result on the exact build is used. Final release must re-confirm on the exact submitted netlist.

---

## PASS — Physical signoff of the actual GDS build (VALIDATION.md §4)

- **Severity:** P0. PDK `gf180mcuD`, flow LibreLane (`tt-gds-action@ttgf26c`), 9 STA corners.
- **Static timing (constraint = 126 ns, see F-002):**
  - Setup: worst slack **+48.07 ns** (corner `max_ss_125C_3v00`), **0** setup violations, TNS 0, all corners.
  - Hold: worst slack **+0.13 ns** (corner `max_ff_n40C_3v60`), **0** hold violations, TNS 0, all corners.
- **Signoff checks:** DRC **COUNT 0** (pass); LVS **"Circuits match uniquely"** (pass);
  Antenna **pass**; manufacturability report Antenna/LVS/DRC all ✅.
- **Precheck (shuttle acceptance):** all **13** checks ✅ (Magic LEF, KLayout pin-label/zero-area/checks,
  pin, boundary, power-pin, layer, cell-name, GF180MCU DRC, antenna, analog-pin, Verilog-syntax).
- **Evidence:** `.private/artifacts/baseline/GDS_logs/runs/wokwi/55-openroad-stapostpnr/summary.rpt`
  and per-corner `ws.max.rpt`/`ws.min.rpt`; `.../62-magic-drc/reports/drc.magic.rpt`;
  `.../66-netgen-lvs/reports/lvs.netgen.rpt`; `.../72-misc-reportmanufacturability/manufacturability.rpt`;
  `.private/artifacts/baseline/precheck_reports/results.md`.

---

## F-002 — Operating-clock declarations are inconsistent (datasheet/usage) — OPEN, needs approval

- **Severity:** Medium. **Not an RTL defect** — the silicon is correctly signed off at its true rated
  speed; the risk is that the published clock is wrong, so a user clocking the part as advertised gets
  non-functional behaviour.
- **Three different clock values coexist:**
  1. **Hardening / STA signoff:** `src/config.json` → `"CLOCK_PERIOD": 126` ns = **7.94 MHz**
     (confirmed in `runs/wokwi/resolved.json` and in every `*.sdc`: `create_clock -period 126.0000`).
     This is the authoritative constraint the silicon is signed off to.
  2. **Datasheet metadata:** `info.yaml` → `clock_hz: 50000000` = **50 MHz**.
  3. **Demo programs / RTL comments:** assume **8 MHz (125 ns)** (UART 8 clk/bit; WS2812 10 clk/bit ⇒
     800 kHz only at 8 MHz; `config.json` comment even says "125ns == 8MHz" next to the value 126).
- **Expected:** one consistent, achievable operating frequency across datasheet, constraint and demos.
- **Observed / analysis:**
  - At **50 MHz (20 ns)** the design **cannot** meet setup (slow-corner longest path ≈ 126 − 48 ≈ 78 ns);
    the advertised `clock_hz` is unachievable by ~6.3×.
  - At **8 MHz (125 ns)** the part runs 1 ns *faster* than the 126 ns signoff point, but setup margin is
    **+48 ns** so real risk is nil; hold is period-independent and stays **+0.13 ns**. 8 MHz operation is
    safe in practice but is technically 1 ns outside the officially signed-off period.
  - At the signed-off **7.94 MHz** everything passes with margin.
- **Recommended fix (choose one; metadata/config only, no RTL):**
  - **(a) Lowest risk, no re-spin:** correct `info.yaml` `clock_hz` to the true rated speed (≤ 7.94 MHz),
    and document demos must run at ≤ 7.94 MHz. `clock_hz` is datasheet metadata and does not drive
    hardening, so this needs no new GDS build.
  - **(b) To make 8 MHz the official spec:** set `src/config.json` `CLOCK_PERIOD` to 125 (or tighter,
    e.g. 100 — margin allows it), set `info.yaml` `clock_hz` to match, **re-harden and re-run full
    signoff.** Only this option changes the silicon identity and must go through CI again.
- **Status:** FIXED, verified, and merged to `main`. Applied option (b): `src/config.json` `CLOCK_PERIOD`
  126 → **125**; `info.yaml` `clock_hz` 50000000 → **8000000** (no RTL change). Merged via PR #5 (merge
  commit `29ac815`). Canonical GDS run `47587992651` on `main` is clean at 125 ns: setup **+47.53 ns** /
  hold **+0.43 ns** (strengthened — see F-003), 0 violations across 9 corners; DRC 0 / LVS match /
  antenna / precheck pass; gate-level regression **22/22**. Submission GDS `70bf4e09…`, netlist
  `a9a9d8ed…`. Only the non-engineering release step remains (point the shuttle submission at `29ac815`).
  See `TAPEOUT_V1.md`.

---

## F-003 — Max-slew (367) and max-cap (1) violations at slow corner — OBSERVED, non-blocking — DEFERRED

- **Severity:** Low. Did not block the flow or precheck; mandatory gates (DRC/LVS/antenna/setup/hold) pass.
- **Observed (submission build `29ac815`):** `design__max_slew_violation__count` = 382 (331 at
  `nom_ss_125C_3v00`, 11 at tt, 0 at ff); `design__max_cap_violation__count` = 1 (clock-buffer net,
  `clkbuf_1`). Worst slew ≈ 6.5 ns vs 3.0 ns limit, concentrated at the slow/hot corner; several on
  hold-fix delay buffers (`dlyb_1`). Count rose from 367 on the +0.13 ns build because strengthening the
  hold margin added delay buffers — an accepted trade for the healthier +0.43 ns hold.
- **Why non-blocking here:** violations are at the slow corner, where hold is not the risk and setup has
  **+47.5 ns** margin to absorb slew-induced extra delay (already captured by STA, which still passes);
  the fast corner (hold-critical, now **+0.43 ns**) has **0** slew violations.
- **Residual risk:** degraded edge rates/SI at the slow corner; acceptable for this design given margins,
  but worth cleaning up. See `docs/FUTURE_WORK.md`.
- **Evidence:** `.private/artifacts/baseline/GDS_logs/runs/wokwi/final/metrics.json`;
  `.../55-openroad-stapostpnr/nom_ss_125C_3v00/checks.rpt`.

---

## PASS — Directed functional verification (VALIDATION.md §5)

- **Severity:** P0. New module `test/test_directed.py` (reuses the proven `Host` harness/assembler),
  wired into CI via `COCOTB_TEST_MODULES = test,test_directed` in `test/Makefile` and `test/Makefile.gl`.
- **Result:** **PASS — 15/15 directed, and 22/22 combined** (`make SIM=icarus`), `check_results` exit 0.
  No RTL defect surfaced. Evidence: `.private/logs/directed-rtl.log`, `.private/logs/combined-rtl.log`,
  `.private/logs/combined-results.xml`.
- **Coverage (each grounded in `src/piolite.v` semantics):**
  - *Reset / four-state:* outputs defined and at documented state after reset (status = EMPTY only,
    uo_out/taken/rx_valid = 0); reset mid-run returns to pc=0/empty/not-stalled; repeated init clean;
    PULL on an empty (unreset, four-state-X) FIFO stalls with the line defined — unreset `fifo[]` never
    reaches an output.
  - *Host interface:* WR held high enqueues **exactly one** byte; exec/command (MODE 3) strobes never
    enqueue TX data; one byte still enqueues correctly across a 0–5-clock MODE-change guard window;
    4-entry FIFO accepts exactly 4, refuses the 5th.
  - *ISA:* JMP PIN branches on the live pin0 sample; OUT bit order is MSB-first by default and the
    bit-reverse under cfg[3]; auto-pull loads the next byte with no explicit PULL; pc wraps 7→0.
  - *FIFO:* in-order drain across a pointer wrap (6 bytes > depth); CMD_FLUSH empties the FIFO and marks
    the OSR empty so the next run re-pulls cleanly.
  - *Open-drain:* in cfg[2] mode the pins are never a driven high (only drive-low or release).
- **Note:** two directed tests failed on first draft due to **test-harness** errors (pin1 idles high
  because `pins` resets to `2'b11`; OUT loop is 3 clocks/bit + a 2-clock `run` synchroniser), not RTL
  bugs; corrected and re-run green. Documented here for audit.

## Not executed / deferred

- **Formal + randomized (VALIDATION.md §6, P1):** `formal/` is **empty** (no `.sby` harness). **DEFERRED**
  (runbook permits deferring comprehensive formal if it jeopardises physical signoff). Candidate
  properties listed in `docs/FUTURE_WORK.md`.
- **Final release (VALIDATION.md §7):** pending the F-002 re-harden (new GDS build at `CLOCK_PERIOD=125`)
  and re-run of signoff + GL regression on the new netlist.
