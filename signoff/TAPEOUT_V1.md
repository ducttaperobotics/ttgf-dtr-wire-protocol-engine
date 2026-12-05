# Piolite — Tapeout V1 release evidence

Status: **Candidate verified on the 8 MHz re-harden.** Compiled 2026-12-05. See `signoff/FINDINGS.md`
for detail and `docs/FUTURE_WORK.md` for deferred items. F-002 (operating clock) is fixed and the
re-harden is signed off; remaining to close for release: merge to `main` and confirm the submitted
artifact + shuttle cutoff.

## 1. Release identity

| Item | Value |
|---|---|
| Design top module | `tt_um_ducttaperobotics_piolite` |
| Repo | `github.com/ducttaperobotics/ttgf-dtr-wire-protocol-engine` |
| Verification branch | `tapeout-verification` |
| **Candidate commit (8 MHz re-harden)** | **`2f7917f0daef6333aedce2cac001e62073768f33`** |
| GDS CI run (candidate) | `47581475529` (conclusion: success) |
| Prior build (126 ns reference) | `01cd1b7…`, GDS run `47562658659` (success) — superseded by the re-harden |
| RTL vs submission | `src/piolite.v` & `src/project.v` byte-identical to the candidate submission netlist's source |

## 2. Tool / PDK versions

| Tool | Version |
|---|---|
| Flow | LibreLane 3.0.14 (`tt-gds-action@ttgf26c`, app `Tiny Tapeout main 53ac72e4`) |
| PDK | `gf180mcuD`, open_pdks `54435919abffb937387ec956209f9cf5fd2dfbee` |
| Std cells | `gf180mcu_fd_sc_mcu7t5v0` |
| Sim (RTL regression) | Icarus Verilog 12.0 (stable), cocotb 2.1.0, Python 3.11.18 |

## 3. Artifact hashes

Candidate (`2f7917f`, under `.private/artifacts/reharden/`):

| Artifact | SHA-256 |
|---|---|
| `tt_um_ducttaperobotics_piolite.gds` | `6d4023247bd54384b6599dfe08ecc1b4f39262b7ee63cf728753c0d18650799d` |
| `tt_um_ducttaperobotics_piolite.v` (netlist) | `5dfabebea87fda673bb11b2858ed7c4c81d479455af626e573a5e1c99b5b44e8` |

The netlist hash is **unchanged** from the 126 ns build (`.private/artifacts/baseline/`, GDS
`58c96545…`): only the clock *constraint* changed, so synthesis produced the identical mapped netlist
and only placement/routing (the GDS) differs.

## 4. Physical signoff (candidate build `2f7917f`, 9 STA corners)

| Metric | Result |
|---|---|
| Clock constraint | **125 ns period = 8.00 MHz** (F-002 fixed) |
| Setup worst slack | **+47.47 ns** (`max_ss_125C_3v00`), 0 violations, TNS 0 |
| Hold worst slack | **+0.13 ns** (`max_ff_n40C_3v60`), 0 violations, TNS 0 (period-independent, unchanged) |
| DRC (magic) | **0** violations — PASS |
| LVS (netgen) | **Circuits match uniquely** — PASS |
| Antenna | PASS |
| Precheck | all checks PASS |
| Max slew / max cap | 367 / 1 at slow corner — non-blocking (F-003), unchanged from prior build |

## 5. Functional verification

| Suite | Result | Evidence |
|---|---|---|
| RTL regression (`test`, 7 tests) | **PASS 7/7**, 0 fail/err | `.private/logs/baseline-results.xml` |
| Gate-level regression (candidate netlist, all 22) | **PASS 22/22**, 0 fail/err | `.private/artifacts/reharden/gatelevel_test_results/results.xml` |
| Directed functional (§5, `test_directed`, 15 tests) | **PASS 15/15**; combined **22/22** | `.private/logs/combined-results.xml` |
| Formal (VALIDATION.md §6) | **DEFERRED** (`formal/` empty) | see `docs/FUTURE_WORK.md` |

## 6. Go / no-go checklist (VALIDATION.md §7)

- [x] RTL frozen and matches the candidate submission netlist's source.
- [x] Physical reports reviewed for the candidate build: DRC/LVS/antenna/precheck pass; setup/hold clean across 9 corners.
- [x] Regression passes (RTL 22/22 + CI gate-level 22/22 on the candidate netlist).
- [x] Artifact identity recorded (GDS/netlist SHA-256, commit, run id, tool/PDK versions).
- [x] Directed functional verification (§5) complete — 15/15 directed, 22/22 combined; no RTL defect.
- [x] **Operating clock reconciled (F-002)** — re-hardened at `CLOCK_PERIOD=125` (8 MHz); signoff re-run
      clean (run `47581475529`); `info.yaml clock_hz=8000000`.
- [ ] Merge `2f7917f` to `main` so the canonical branch carries the fix (PR open).
- [ ] Pin mapping / reset / host-timing contract confirmed and documented.
- [ ] FPGA demonstration on final RTL (optional, if feasible).
- [ ] Confirm submitted artifact matches this build and shuttle cutoff.

**Verdict: GO candidate**, conditional on the remaining checklist items (merge to `main`; confirm the
shuttle submission points at this build before cutoff). All mandatory technical gates pass on the
candidate: physical signoff clean at 8 MHz, and RTL + gate-level regressions 22/22. Residual low-risk
items (thin +0.13 ns hold margin; deferred formal §6) are recorded in FINDINGS.md / FUTURE_WORK.md.
