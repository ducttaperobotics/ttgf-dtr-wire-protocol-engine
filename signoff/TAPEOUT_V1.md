# Piolite — Tapeout V1 release evidence

Status: **Signed off on `main` (8 MHz + strengthened hold).** Compiled 2026-12-05. See
`signoff/FINDINGS.md` for detail and `docs/FUTURE_WORK.md` for deferred items. F-002 (operating clock)
is fixed, hold margin strengthened, and the canonical `main` build is signed off. Remaining to close
for release: point the TinyTapeout shuttle submission at this build and confirm the cutoff (§7).

## 1. Release identity

| Item | Value |
|---|---|
| Design top module | `tt_um_ducttaperobotics_piolite` |
| Repo | `github.com/ducttaperobotics/ttgf-dtr-wire-protocol-engine` |
| **Submission commit (`main`)** | **`29ac8159a109dd6d93ce60eb02c482e52bacd962`** (merge of PR #5) |
| Canonical GDS CI run | `47587992651` (conclusion: success) |
| Merged from | `tapeout-verification` (`e7aae0c`); PR #5 merged 2026-12-06 |
| Build history | `01cd1b7` 126 ns (superseded) → `2f7917f` 125 ns/8 MHz (hold +0.13) → `29ac815` + hold margins 0.25/0.1 (hold +0.43, this build) |
| RTL vs submission | `src/piolite.v` & `src/project.v` byte-identical to the submission netlist's source |

## 2. Tool / PDK versions

| Tool | Version |
|---|---|
| Flow | LibreLane 3.0.14 (`tt-gds-action@ttgf26c`, app `Tiny Tapeout main 53ac72e4`) |
| PDK | `gf180mcuD`, open_pdks `54435919abffb937387ec956209f9cf5fd2dfbee` |
| Std cells | `gf180mcu_fd_sc_mcu7t5v0` |
| Sim (RTL regression) | Icarus Verilog 12.0 (stable), cocotb 2.1.0, Python 3.11.18 |

## 3. Artifact hashes

Submission build (`29ac815`, under `.private/artifacts/canonical/`):

| Artifact | SHA-256 |
|---|---|
| `tt_um_ducttaperobotics_piolite.gds` | `70bf4e091dd95d4f1aadfbadf36df86083bc125f58640adbd66c845d4a2152e9` |
| `tt_um_ducttaperobotics_piolite.v` (netlist) | `a9a9d8edfb93bbffffae71ad76643e88f22ea997f0ee0ad7c07bbfdbe069ece9` |

The netlist hash reproduces exactly across independent re-hardens of this config (the trial build
`47586067268` produced the same `a9a9d8ed…`); the GDS stream is not bit-reproducible run-to-run, so the
GDS hash above is specific to the canonical run `47587992651` and is the one to match against the
shuttle submission. The netlist differs from the +0.13 ns build (`5dfabebe…`) because the stronger hold
margins add delay buffers.

## 4. Physical signoff (submission build `29ac815`, 9 STA corners)

| Metric | Result |
|---|---|
| Clock constraint | **125 ns period = 8.00 MHz** (F-002 fixed) |
| Setup worst slack | **+47.53 ns** (`max_ss_125C_3v00`), 0 violations, TNS 0 |
| Hold worst slack | **+0.43 ns** (`min_ff_n40C_3v60`), 0 violations, TNS 0 — strengthened from +0.13 ns via hold margins 0.25/0.1 |
| DRC (magic) | **0** violations — PASS |
| LVS (netgen) | **Circuits match uniquely** — PASS |
| Antenna | PASS |
| Precheck | all checks PASS |
| Max slew / max cap | 382 / 1 at slow corner — non-blocking (F-003); +15 slew warnings vs the +0.13 ns build, from the added hold buffers |

## 5. Functional verification

| Suite | Result | Evidence |
|---|---|---|
| RTL regression (`test`, 7 tests) | **PASS 7/7**, 0 fail/err | `.private/logs/baseline-results.xml` |
| Gate-level regression (submission netlist, all 22) | **PASS 22/22**, 0 fail/err | `.private/artifacts/canonical/gl/results.xml` |
| Directed functional (§5, `test_directed`, 15 tests) | **PASS 15/15**; combined **22/22** | `.private/logs/combined-results.xml` |
| FPGA harness sim (`fpga/sim`, bridge+chip, 14 tests) | **PASS 14/14** (incl. OLED/batched-cmd, WS2812 line-code, aux-gate cmd) | `.private/logs/fpga-sim.log` |
| FPGA bitstream build (ICE40UP5K, final RTL) | **PASS** — 278/5280 LC (5%), Fmax ~33 MHz (PASS @12 MHz) | CI run `47591653951` |
| Formal (VALIDATION.md §6) | **PASS** — 7 control-path properties, bmc(20) + unbounded k-induction + 3 covers (post-freeze, branch `add/formal`; submission unaffected) | `formal/`, `formal/FORMAL_PRIMER.md` |

## 6. Go / no-go checklist (VALIDATION.md §7)

- [x] RTL frozen on `main` (`29ac815`) and matches the submission netlist's source.
- [x] Physical reports reviewed for the submission build: DRC/LVS/antenna/precheck pass; setup/hold clean across 9 corners.
- [x] Regression passes (RTL 22/22 + CI gate-level 22/22 on the submission netlist).
- [x] Artifact identity recorded (GDS/netlist SHA-256, commit, run id, tool/PDK versions).
- [x] Directed functional verification (§5) complete — 15/15 directed, 22/22 combined; no RTL defect.
- [x] **Operating clock reconciled (F-002)** — `CLOCK_PERIOD=125` (8 MHz), `info.yaml clock_hz=8000000`.
- [x] Hold margin strengthened to +0.43 ns (PL 0.25 / GRT 0.1).
- [x] Merged to `main` (PR #5, merge `29ac815`); canonical GDS run `47587992651` success.
- [x] FPGA demonstration on final RTL (sim + bitstream): `fpga/sim` 12/12 and ICE40UP5K bitstream build pass; **on-board hardware run (Cmod A7: WS2812/I2C/UART) remains a bench task for the owner.**
- [ ] Pin mapping / reset / host-timing contract confirmed and documented (pins verified via LVS port match; host-timing contract still only in RTL comments + `Host`/bridge models).
- [ ] **Confirm the TinyTapeout shuttle submission points at `29ac815` and matches GDS `70bf4e09…`, before the cutoff.**

**Verdict: GO**, conditional only on the non-engineering release step — confirming the shuttle
submission points at this build (`29ac815`) before cutoff. All mandatory technical gates pass on the
submission build: physical signoff clean at 8 MHz (setup +47.5 ns, hold +0.43 ns), and RTL +
gate-level regressions 22/22. (Formal §6, previously deferred, was since completed post-freeze on
branch `add/formal`: 7 control-path properties pass bmc + unbounded induction + cover. It adds a
fenced `` `ifdef FORMAL `` block compiled out of the tapeout flow, so the submission netlist is
unchanged and the GO verdict stands.)
