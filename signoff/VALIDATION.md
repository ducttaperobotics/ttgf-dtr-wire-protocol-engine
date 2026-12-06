# Piolite — ASIC validation runbook

Purpose: maximize confidence in functional first silicon. Preserve the working design; change production RTL only for demonstrated consequential defects. This is a checklist, not a certification. Record PASS, FAIL, BLOCKED or DEFERRED with evidence for each step.

## 1. Preserve baseline and local evidence

From the repository root:

```bash
git status --short
git rev-parse HEAD
git log -5 --oneline
mkdir -p .private/logs .private/artifacts signoff
printf '\n/.private/\n/.venv/\n' >> "$(git rev-parse --git-path info/exclude)"
git check-ignore -v .private/logs/baseline-rtl.log
git ls-files .private/
```

Review and preserve any uncommitted changes before branching. If not already on a verification branch, create one with `git switch -c tapeout-verification`. Preserve the known-good commit separately. The last command above should print nothing; ignored files are not a security boundary. Do not archive or publish private notes inadvertently.

## 2. Fix the current cocotb/libpython blocker (P0)

Use a fresh shell without OSS CAD Suite activated. Identify the operating system and Python installation:

```bash
cat /etc/os-release
source .venv/bin/activate
command -v python cocotb-config iverilog vvp
python --version
cat .venv/pyvenv.cfg
cocotb-config --libpython
```

On RHEL 9, if this venv uses the distribution Python 3.11:

```bash
sudo dnf install -y python3.11 python3.11-devel python3.11-libs python3.11-pip
```

On Ubuntu with distribution Python 3.11 packages available, use `sudo apt install python3.11-dev libpython3.11`. Ubuntu 24.04 defaults to Python 3.12; do not mix libraries from different Python versions or installations. If using a custom Python build, install its matching shared library or rebuild that interpreter with shared-library support.

```bash
python - <<'PY'
import sys, sysconfig, find_libpython
print('executable:', sys.executable)
print('base prefix:', sys.base_prefix)
for k in ('LIBDIR', 'LDLIBRARY', 'Py_ENABLE_SHARED'):
    print(k, sysconfig.get_config_var(k))
print('discovered:', find_libpython.find_libpython())
PY
ldconfig -p | grep libpython
find /usr/lib64 /usr/lib /usr/local/lib -name 'libpython3.11.so*' 2>/dev/null
```

If discovery still fails but the matching library exists, pass its actual absolute path to Make, e.g. `make SIM=icarus LIBPYTHON_LOC=/usr/lib64/libpython3.11.so.1.0`. Do not use an arbitrary library from another interpreter. Check `command -v iverilog vvp` and `env | grep -E '^(PYTHON|LD_LIBRARY_PATH|VIRTUAL_ENV|OSS_CAD)'` if embedding fails. Keep formal tools in a separate shell. Time-box troubleshooting; CI can serve as a temporary baseline while physical reports are reviewed.

## 3. Reproduce baseline RTL regression (P0)

From the root, with the project venv active:

```bash
python -m pip install -r test/requirements.txt
cd test
set -o pipefail
make clean
rm -f results.xml
make SIM=icarus 2>&1 | tee ../.private/logs/baseline-rtl.log
python -m cocotb_tools.check_results results.xml
cp results.xml ../.private/logs/baseline-results.xml
cd ..
```

Stop and investigate if Make or the XML check fails. Include the library override if necessary (including for `make clean` if required). Record commit, tool versions, test names and counts. Confirm tests actually ran; stale XML is not evidence. No production RTL edits yet.

## 4. Inspect exact ASIC build artifacts (P0)

```bash
gh auth status
gh run list --workflow gds.yaml --limit 10 \
  --json databaseId,headSha,conclusion,createdAt
# Set RUN_ID to the successful run matching the candidate commit.
gh run download "$RUN_ID" --dir .private/artifacts/baseline
find .private/artifacts/baseline -type f | grep -Ei 'timing|sta|slack|metrics|drc|lvs|antenna|precheck'
```

Inspect actual post-route reports, not only workflow success. Record each required PVT corner, clock constraints, worst setup and hold slack, TNS, unconstrained paths, transition/capacitance violations, routing, DRC, LVS, antenna, power connectivity and precheck results. Verify which checks run in hardening versus precheck; record any approved waivers. Negative hold slack is not fixed by lowering frequency. Reconcile the documented operating clock with the actual constraint; earlier review observed 126 ns (7.94 MHz), which is not 8 MHz. Recheck current source. If 8 MHz is required, demonstrate timing closure at 125 ns or tighter. Functional gate simulation is not timing signoff.

## 5. Directed functional verification (P0)

- [ ] Host interface: test WR held high, exactly one acceptance, backpressure, MODE changes after WR falls (0–5 clock guard cycles), asynchronous phase sweeps, RUN around program loading. Check no unintended TX enqueue after non-TX commands. Establish a documented bundled-data timing contract and validate host drivers against it. Digital tests do not establish analog metastability MTBF.
- [ ] Reset: cold start with clocks running, reset during execution/stall/delay/host transaction, full FIFO and unread RX. Verify known control outputs after initialization; load all program words before RUN. Test repeated initialization and unknown initial storage using four-state simulation.
- [ ] ISA: every supported opcode, branch boundary, delay, side-set, bit order, program address and wraparound. Check behavior through public pins where possible.
- [ ] FIFO: ordering, wraparound, full/empty, simultaneous read/write, starvation, refill, flush, RX acknowledge/PUSH and overrun priorities.
- [ ] Protocol smoke tests: UART TX/RX, I2C, WS2812 and other supported demonstrations. Verify output-enable behavior in open-drain mode.

Integrate new tests into CI explicitly. If Makefile uses `COCOTB_TEST_MODULES`, select the actual module names, e.g. `make SIM=icarus COCOTB_TEST_MODULES=test,test_host_interface,test_reset` after creating those modules. Check XML counts and names. Reproduce defects before fixing; prefer safe host mitigations where adequate. Record limitations.

## 6. Targeted formal and randomized testing (P1)

In a separate shell:

```bash
source ~/tools/oss-cad-suite/environment
yosys -V
sby --version
z3 --version
eqy --version
```

Use the existing Python reference model for seeded randomized programs, legal host transactions, resets and FIFO boundary conditions. Compare observable outputs every relevant cycle; unexpected X must fail. Save seeds, stimuli and counterexamples. Use independent expected results too, to catch shared model/RTL mistakes.

For formal, start with FIFO occupancy <= 4, no empty consumption, valid OSR count, no duplicate acceptance, no enqueue for non-TX commands, open-drain output safety and reset. Model legal host timing explicitly. Use cover checks to avoid vacuous assumptions. After creating a harness with named tasks:

```bash
cd formal
sby -f piolite.sby bmc
sby -f piolite.sby prove
sby -f piolite.sby cover
```

A bounded PASS is not an unbounded proof. Record depth, assumptions, solver and result. Defer comprehensive formal verification if it jeopardizes physical signoff.

**Result (done post-freeze on branch `add/formal`; the submission build `29ac815` is unaffected).**
Harness `formal/piolite.sby`; properties in a fenced `` `ifdef FORMAL `` block in `src/piolite.v`
(compiled out of the LibreLane flow — netlist byte-identical). Solver z3; engine `smtbmc`.

- Seven control-path properties, all **PASS**: FIFO occupancy ≤ 4, no empty-FIFO consumption,
  OSR count ≤ 8, no duplicate accept per WR, no enqueue outside TX mode, and two open-drain
  output-safety assertions. Reset is modelled with `initial assume(!rst_n)` + a first-cycle guard.
- `prove` returns **unbounded** PASS (basecase depth 20 + temporal induction successful) — a full
  proof, not merely bounded. `bmc` PASS to depth 20. `cover` PASS: a byte accepted (step 2), a byte
  consumed (step 3), FIFO full (step 9) — so no assertion is vacuous.
- The properties are structural (functions of current state), so they need **no host-timing
  assumptions**; they hold for every input sequence. A host-timing contract remains the next layer
  for protocol-level liveness. See `formal/FORMAL_PRIMER.md`.
- Randomized model-vs-RTL comparison and `eqy` equivalence (the rest of §6) are not yet done.

## 7. Final release (P0)

- [ ] Freeze production RTL; review all changes against baseline.
- [ ] Rebuild GDS from exact intended commit using manufacturing CI.
- [ ] Run original and critical new tests against the actual final netlist; verify results XML.
- [ ] Recheck physical reports and applicable precheck for this exact build.
- [ ] Confirm pin mapping, clock/reset requirements and host timing contract.
- [ ] Run existing FPGA demonstrations on final RTL if feasible.
- [ ] Archive commit SHA, GDS/netlist, timing and physical reports, test results, tool/PDK versions and hashes.
- [ ] Confirm actual submitted artifact matches verified build and confirm shuttle cutoff.

Go/no-go: no unexplained critical functional failures, no unresolved required physical/timing violations, reliable startup and host operation, final gate-level regression passing, exact release identity verified. Escalate any unresolved mandatory item; do not silently mark it passed.

## 8. Evidence and future work

Keep technical findings in `signoff/FINDINGS.md`, release evidence in `signoff/TAPEOUT_V1.md`, and neutral deferred engineering items in `docs/FUTURE_WORK.md`. For each finding record source/commit, reproduction, expected vs observed, severity, mitigation or fix, verification evidence, and remaining questions. Future work may include comprehensive formal ISA proofs, independent model, equivalence checking, coverage, robust CDC, architecture and performance improvements, and automated hardware diagnostics. Inspect staged changes before every commit.

## References

- https://librelane.readthedocs.io/en/latest/usage/timing_closure/index.html
- https://yosyshq.readthedocs.io/projects/sby/en/latest/quickstart.html
- https://formal.org/tutorials/symbiyosys
- https://github.com/YosysHQ/oss-cad-suite-build/releases
- https://docs.cocotb.org/en/stable/
- https://verilator.org/guide/latest/languages.html#unknown-states
- https://tinytapeout.com/guides/local-hardening/

This runbook is based on prior project review; commands and current repository state have not been independently executed or verified on your server. Adapt paths and test names to the checkout. Detailed physical reports remain to be inspected.
