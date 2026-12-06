# Formal verification, with piolite as the worked example

This is the chapter-6 reading: what formal verification actually does, the few concepts you
need, and how it is set up for this chip. It is written to be read start to finish, not skimmed.
The companion is `formal/piolite.sby` and the `` `ifdef FORMAL `` block at the end of
`src/piolite.v`, which hold the real properties this describes.

## What formal does that a testbench does not

The cocotb simulation in `tb/` drives the chip with *particular* inputs and checks the outputs
against those stimuli. It is only as good as the cases you thought to write. Formal verification
is the complement: you state a property that must hold for *every* input sequence, and a solver
either proves it or hands you a concrete counterexample — a waveform that reaches a state where
the property is false. There is no stimulus to write and nothing to forget. If a property holds,
it holds for inputs you never imagined; if it fails, you get the shortest trace that breaks it.

The cost is that you have to say what "correct" means as a logical property, and that some true
properties are hard to prove even when they hold. Most of this chapter is about those two things.

## The tools

- **SymbiYosys** (`sby`) is the front end. It reads a `.sby` file that names the design, the
  mode, the depth, and the engine, and it orchestrates the run.
- **yosys** reads the Verilog and turns it into a transition system the solver can reason about.
- **z3** (here) is the SMT solver that does the actual proving. `boolector` and `yices` are
  interchangeable alternatives; the `.sby` picks one in its `[engines]` section.

All three ship in the oss-cad-suite. `source /opt/oss-cad-suite/environment` puts them on PATH.
(Note: that same suite's `iverilog`/cocotb do *not* get along with the system ones, which is why
the cocotb flow strips oss-cad-suite from PATH — formal is the opposite, it needs the suite.)

## The three modes

A `.sby` runs one or more *tasks*, each in a mode:

- **bmc** — bounded model check. Start from reset, step the design forward N cycles, and ask the
  solver: in any of those N cycles, on any input, can an `assert` be false? A pass means "no
  violation within N cycles of reset." It is exhaustive over inputs but bounded in time.
- **prove** — unbounded proof by *k-induction*. Two obligations: the base case (the assertions
  hold for the first k cycles out of reset, which is just a short bmc), and the inductive step
  (assume the assertions held for k consecutive cycles starting from an *arbitrary* state, then
  prove they still hold on the next cycle). If both pass, the property holds for all time, not
  just N cycles. This is the real proof.
- **cover** — the opposite of assert. A `cover` statement asks the solver to *find* an input
  sequence that reaches a given state. It is how you check that a pass is not vacuous: if nothing
  can ever make `f_wr` true, then "whenever `f_wr`, mode is 0" is trivially, uselessly true.
  A cover that fails to be reached is a warning that your design or your property is dead.

## The three statement types

- `assert (P);` — P must be true every cycle. This is the property you are proving.
- `assume (P);` — the solver may only consider inputs for which P is true. This *constrains the
  environment*. Use it to rule out input sequences the real host will never produce — but use it
  sparingly, because an over-strong assume can make an assert pass by excluding the very case
  that would break it. Every assume is a claim about the world outside the chip that you are
  taking on faith.
- `cover (P);` — described above.

The discipline: assert what the design must guarantee, assume only what the environment truly
guarantees, and cover the interesting states so you know the asserts had something to chew on.

## $past and the first-cycle trap

Many properties are about change over time: "if `tx_taken` rose, the host had `wr` high." You
express those with `$past(x)` — the value of `x` one cycle ago — and friends `$rose`, `$fell`,
`$stable`. The trap: on the very first cycle there is no "one cycle ago," so `$past` is garbage.
The idiom is a guard register:

```verilog
reg f_past_valid = 1'b0;
always @(posedge clk) f_past_valid <= 1'b1;
// ...
if (f_past_valid) assert (tx_taken |-> $past(wr));
```

piolite's current properties are all *combinational over the present state* (see below), so they
need no `$past` and no guard. The moment you add a property about a transition, you need this.

## Induction, and why a true property can fail to prove

This is the one genuinely subtle idea. `bmc` starts at reset, so it only ever sees *reachable*
states. `prove`'s inductive step starts from an *arbitrary* state — including states the design
can never actually be in. If your property is true in all reachable states but you assert it
starting from an unreachable one, the step fails and hands you a counterexample that begins in a
state the real chip never occupies.

The fix is not to weaken the property; it is to *strengthen the invariant* — add more asserts
that pin down which states are legal, until the reachable set is fully described. A property that
proves by induction on its own is called *self-inductive* or *inductive*; one that needs helper
invariants is not, and finding those helpers is most of the work in a hard proof.

Worked example from this chip. The FIFO occupancy invariant `(wp - rp) <= 4` is self-inductive:
the enqueue `f_wr` is gated by `~f_full`, and `f_full` is itself the function `occupancy == 4` of
`wp`/`rp`, so from any assumed state with occupancy ≤ 4, the next state is still ≤ 4 — the solver
can see that from the invariant alone. The OSR-count invariant `ocnt <= 8` is also self-inductive,
but only because of a non-obvious fact: at `ocnt == 8` the `need` signal forces `done` low for an
OUT instruction, so `do_out` cannot fire and cannot push `ocnt` to 9. If that gating were not
there, `ocnt <= 8` would be true from reset (bmc would pass) yet fail induction, and you would
have to add the gating condition as a helper invariant. That is the lesson in miniature: bmc
passing and prove failing is the signature of a true-but-not-inductive property.

## Assumptions about the host, and why this chip needs none (yet)

piolite's host inputs (`wr`, `mode`, `run`, `bus`, `pin0_i`) are asynchronous and arrive through
two-flop synchronizers before the core sees them. A property about the *protocol* — "after the
host sees `tx_taken`, it must drop `wr` within so many cycles" — would only hold if the host obeys
that contract, so you would encode the contract as `assume` statements on the inputs. Writing that
host-timing contract down is itself valuable: it is the spec the RP2040 and FPGA hosts must meet.

The properties shipped here deliberately avoid that. They are *structural*: each is a function of
the current state (`cfg`, `pin_o`, `wp`, `rp`, `ocnt`, `mode`, and the derived `f_wr`/`do_ld`),
so they must hold for *any* input sequence, well-behaved or adversarial. That makes them the
strongest possible statements — no environment assumptions to argue about — and it is why they
prove without a single `assume`. A host-timing contract is the natural next layer when you want to
verify protocol-level liveness (e.g. "every accepted byte is eventually shifted out").

## The properties on this chip

From the `` `ifdef FORMAL `` block in `src/piolite.v`:

| Property | What it rules out |
|---|---|
| `!cfg[2] \|\| pin_o == 0` | open-drain mode ever driving a pin high (would fight a bus) |
| `!cfg[2] \|\| (pin_oe & pin_o) == 0` | simultaneously enabling and driving-high a pin |
| `!f_wr \|\| mode == 0` | a byte being enqueued from any mode but TX |
| `!do_ld \|\| txv` | the OSR being loaded from an empty FIFO |
| `!(taken && f_wr)` | a second accept while one is already latched (double-count) |
| `(wp - rp) <= 4` | the 4-deep TX FIFO overflowing its pointers |
| `ocnt <= 8` | the OSR bit counter running out of range |

Plus three `cover` points — `f_wr`, `do_ld`, and `(wp - rp) == 4` — so a pass is not vacuous:
they prove a byte can be accepted, a byte can be consumed, and the FIFO can actually fill.

## Running it

```
source /opt/oss-cad-suite/environment
cd formal
sby -f piolite.sby          # bmc, prove, and cover
sby -f piolite.sby bmc      # one task
```

Read the `PASS`/`FAIL` summary at the end of each task. A `FAIL` writes a `.vcd` trace under
`piolite_<task>/engine_0/` — open it in GTKWave and read it backwards from the violated cycle;
the counterexample is a real sequence of inputs, and it is almost always shorter and stranger
than anything you would have written by hand.

## Where this fits in signoff

A bounded `bmc` pass is not an unbounded proof — record the depth, the engine, and the result,
and say which it was. For a tapeout already frozen (this one, at commit 29ac815), formal is
confirmation and documentation, not a gate: it is run on a branch and must never be allowed to
delay or alter the physical submission. Treat a surprising `FAIL` the way the project treats any
suspected defect — reproduce it as the failing trace first, understand it, and only then decide
whether it is a real bug or a missing assumption.
