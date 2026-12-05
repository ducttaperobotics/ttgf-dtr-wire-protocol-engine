# Piolite — Tapeout V1 release evidence

Status: **DRAFT / not yet go-no-go.** Compiled 2026-12-05. See `signoff/FINDINGS.md` for detail and
`docs/FUTURE_WORK.md` for deferred items. One item (F-002, operating clock) is open pending approval.

## 1. Release identity

| Item | Value |
|---|---|
| Design top module | `tt_um_ducttaperobotics_piolite` |
| Repo | `github.com/ducttaperobotics/ttgf-dtr-wire-protocol-engine` |
| Verification branch | `tapeout-verification` |
| Working HEAD | `a2be309a1a7bad0b938893bd3433b0550246b90a` |
| **Hardened/submitted commit** | **`01cd1b7d748c627cba92eef66c993bf9a3040670`** |
| RTL drift HEAD vs submitted | none — `git diff 01cd1b7 HEAD -- src/ info.yaml` empty; submission `src/piolite.v` & `src/project.v` byte-identical to repo |
| GDS CI run | `47562658659` (conclusion: success) |

## 2. Tool / PDK versions

| Tool | Version |
|---|---|
| Flow | LibreLane 3.0.14 (`tt-gds-action@ttgf26c`, app `Tiny Tapeout main 53ac72e4`) |
| PDK | `gf180mcuD`, open_pdks `54435919abffb937387ec956209f9cf5fd2dfbee` |
| Std cells | `gf180mcu_fd_sc_mcu7t5v0` |
| Sim (RTL regression) | Icarus Verilog 12.0 (stable), cocotb 2.1.0, Python 3.11.18 |

## 3. Artifact hashes (preserved under `.private/artifacts/baseline/`)

| Artifact | SHA-256 |
|---|---|
| `tt_um_ducttaperobotics_piolite.gds` | `58c96545492461daf6505eabb3cb0d70f123b7a1ab4a276b81373824480d66ea` |
| `tt_um_ducttaperobotics_piolite.v` (netlist) | `5dfabebea87fda673bb11b2858ed7c4c81d479455af626e573a5e1c99b5b44e8` |

## 4. Physical signoff (build `01cd1b7`, 9 STA corners)

| Metric | Result |
|---|---|
| Clock constraint | 126 ns period = **7.94 MHz** (see F-002) |
| Setup worst slack | **+48.07 ns** (`max_ss_125C_3v00`), 0 violations, TNS 0 |
| Hold worst slack | **+0.13 ns** (`max_ff_n40C_3v60`), 0 violations, TNS 0 |
| DRC (magic) | **0** violations — PASS |
| LVS (netgen) | **Circuits match uniquely** — PASS |
| Antenna | PASS |
| Precheck | **13/13** checks PASS |
| Max slew / max cap | 367 / 1 at slow corner — non-blocking (F-003) |

## 5. Functional verification

| Suite | Result | Evidence |
|---|---|---|
| RTL regression (`test`, 7 tests) | **PASS 7/7**, 0 fail/err | `.private/logs/baseline-results.xml` |
| Gate-level regression (CI, netlist) | **PASS 7/7**, 0 fail/err | `.private/artifacts/baseline/gatelevel_test_results/results.xml` |
| Directed functional (§5, `test_directed`, 15 tests) | **PASS 15/15**; combined **22/22** | `.private/logs/combined-results.xml` |
| Formal (VALIDATION.md §6) | **DEFERRED** (`formal/` empty) | see `docs/FUTURE_WORK.md` |

## 6. Go / no-go checklist (VALIDATION.md §7)

- [x] RTL frozen and matches submitted commit (`01cd1b7`), no drift to HEAD.
- [x] Physical reports reviewed for the exact build: DRC/LVS/antenna/precheck pass; setup/hold clean across 9 corners.
- [x] Original regression passes (RTL + CI gate-level on the netlist).
- [x] Artifact identity recorded (GDS/netlist SHA-256, commit, run id, tool/PDK versions).
- [x] Directed functional verification (§5) complete — 15/15 directed, 22/22 combined; no RTL defect.
- [~] **Operating clock reconciled (F-002)** — fix approved (re-harden at `CLOCK_PERIOD=125`/8 MHz);
      config edits staged; **awaiting the new GDS build + re-signoff** to close.
- [ ] Re-harden at `CLOCK_PERIOD=125` and re-run full signoff + GL regression; update this doc with the
      new build identity, hashes and slack numbers.
- [ ] Pin mapping / reset / host-timing contract confirmed and documented.
- [ ] FPGA demonstration on final RTL (optional, if feasible).
- [ ] Confirm submitted artifact matches verified build and shuttle cutoff.

**Verdict: NO-GO pending** the re-harden (F-002) and confirmation of the final build identity.
Functionally the design is in good shape: physical signoff on the current build is clean, and both the
baseline and directed regressions pass (22/22 RTL; 7/7 CI gate-level).
