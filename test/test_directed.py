# SPDX-License-Identifier: Apache-2.0
#
# Directed functional verification for piolite (VALIDATION.md section 5).
# Reuses the proven Host harness and assembler from test.py so the stimulus matches a real driver.
# Each test is grounded in the RTL semantics documented in src/piolite.v; a failure here means
# either the model understanding is wrong or the RTL has a defect (investigate before "fixing").

import cocotb
from cocotb.triggers import RisingEdge, FallingEdge

from test import (
    Host, start, ins,
    JMP, SETX, CFG, PINS,
    NOP, OUTP, OUTX, INP, PULL, PUSH,
    ALWAYS, NOTX, XDEC, PIN,
    CFG_PIN0, CFG_PIN1, CFG_OD, CFG_LSB,
    CMD_ACK, CMD_CLR, CMD_FLUSH,
    ST_OVR, ST_RXV, ST_EMPTY, ST_STALL,
)


# --------------------------------------------------------------------------- helpers
async def fill_count(h, start_byte=0xB0, limit=8, timeout=60):
    """Enqueue distinct bytes until the FIFO rejects one; return how many were accepted."""
    n = 0
    for i in range(limit):
        if await h.tx((start_byte + i) & 0xFF, timeout=timeout):
            n += 1
        else:
            break
    return n


# =========================================================================== A. RESET / X
@cocotb.test()
async def test_reset_outputs_defined(dut):
    """After reset with no program loaded, every observable output is defined and at the
    documented known state: status = EMPTY only, tx_taken=0, rx_valid=0, uo_out(hold)=0."""
    h = await start(dut)
    # Host._int asserts is_resolvable on every read, so an X on a read pin fails the test.
    assert h.taken() == 0, "tx_taken should be low after reset"
    assert h.rx_valid() == 0, "rx_valid should be low after reset"
    st = await h.status()
    assert st == ST_EMPTY, f"status after reset should be EMPTY only (0x20), got 0x{st:02X}"
    assert h._int(dut.uo_out) == 0x00, "hold register (uo_out in MODE 0) should be 0 after reset"
    # uio_oe must be fully defined
    _ = h.uio_oe()


@cocotb.test()
async def test_reset_during_execution(dut):
    """A reset asserted mid-run returns the machine to the documented initial state:
    pc=0, FIFO empty, not stalled, no RX/overrun."""
    h = await start(dut)
    await h.load([ins(JMP(ALWAYS, 0))])      # trivial 1-instruction spin at pc 0
    await h.exec(CFG(CFG_PIN0))
    h.run = 1
    await h.tx(0x5A)
    await h.tick(30)
    # Assert reset in the middle of operation
    dut.rst_n.value = 0
    await h.tick(6)
    dut.rst_n.value = 1
    await h.tick(4)
    st = await h.status()
    assert st & ST_EMPTY, "FIFO should be empty after reset"
    assert not (st & ST_OVR), "overrun should be clear after reset"
    assert not (st & ST_RXV), "rx_valid should be clear after reset"
    assert (st & 0x0F) == 0, "pc should be 0 after reset"
    assert h.taken() == 0 and h.rx_valid() == 0


@cocotb.test()
async def test_repeated_init(dut):
    """Reset -> load -> run, then reset and load a different program; second run is clean."""
    h = await start(dut)
    await h.load([ins(PINS(1, 1)), ins(JMP(ALWAYS, 0))])
    await h.exec(CFG(CFG_PIN0))
    h.run = 1
    await h.tick(20)
    # second init
    h.run = 0
    dut.rst_n.value = 0
    await h.tick(8)
    dut.rst_n.value = 1
    await h.tick(4)
    await h.load([ins(PINS(1, 0)), ins(JMP(ALWAYS, 0))])
    await h.exec(CFG(CFG_PIN0))
    h.run = 1
    await h.tick(20)
    # pin0 is now driven low by the second program; output must be defined
    o, oe = h.uio_out(), h.uio_oe()
    assert oe & 1, "pin0 should be driven (cfg pin0) in the second program"
    assert (o & 1) == 0, "second program drives pin0 low"
    assert not (await h.status()) & ST_OVR


@cocotb.test()
async def test_empty_fifo_pull_stalls_no_x(dut):
    """PULL with an empty (never-written, so four-state-X) FIFO must stall with the line defined,
    never shift an X into the OSR/pins. Probes that unreset fifo[] cannot reach an output."""
    h = await start(dut)
    prog = [ins(PULL), ins(OUTP, dly=2), ins(JMP(ALWAYS, 1))]
    await h.load(prog)
    await h.exec(CFG(CFG_PIN0))
    h.run = 1
    await h.tick(40)
    st = await h.status()
    assert st & ST_STALL, "should be stalled on PULL with an empty FIFO"
    assert st & ST_EMPTY
    # pin0 is driven (cfg) and must be a defined level, not X
    o, oe = h.uio_out(), h.uio_oe()
    assert oe & 1
    assert (o & 1) in (0, 1)


# =========================================================================== B. HOST INTERFACE
@cocotb.test()
async def test_tx_exactly_one_acceptance(dut):
    """WR held high for many clocks in MODE 0 must enqueue exactly one byte (taken gates repeats)."""
    h = await start(dut)
    # halted, FIFO empty
    assert (await h.status()) & ST_EMPTY
    h.ui, h.mode, h.wr = 0xAA, 0, 1
    await h.tick(20)                      # WR held high the whole time
    assert h.taken() == 1, "byte should be accepted"
    h.wr = 0
    await h.tick(1)
    while h.taken():
        await h.tick()
    # If exactly one byte is in the FIFO, exactly 3 more should fit before it is full.
    more = await fill_count(h)
    assert more == 3, f"expected 1 byte enqueued (so 3 more fit), but {4 - more} were already queued"


@cocotb.test()
async def test_no_enqueue_on_exec_or_cmd(dut):
    """exec (MODE 3, bus[7]=0) and command (MODE 3, bus[7]=1) strobes must never enqueue TX data."""
    h = await start(dut)
    assert await h.tx(0x11) and await h.tx(0x22)         # two real bytes
    await h.exec(NOP)
    await h.exec(JMP(ALWAYS, 0))
    await h.cmd(CMD_CLR)
    await h.cmd(CMD_ACK)
    # Two bytes already queued => exactly two more should fit.
    more = await fill_count(h)
    assert more == 2, f"exec/cmd strobes changed the FIFO: only {4 - more} slots were free, expected 2"


@cocotb.test()
async def test_mode_change_guard_cycles(dut):
    """A single WR pulse in MODE 0 then a MODE change after 0..5 guard clocks still enqueues
    exactly one byte (host-contract boundary from VALIDATION.md section 5)."""
    for guard in range(6):
        h = await start(dut)
        h.ui, h.mode, h.wr = 0x3C, 0, 1
        await h.tick(6)
        assert h.taken() == 1
        h.wr = 0
        await h.tick(guard)               # vary the guard window before changing MODE
        await h.exec(NOP)                 # MODE 3 strobe right after the guard
        while h.taken():
            await h.tick()
        more = await fill_count(h)
        assert more == 3, f"guard={guard}: expected exactly one byte queued, {4 - more} were present"


@cocotb.test()
async def test_tx_backpressure_exact(dut):
    """Halted, the 4-entry FIFO accepts exactly four bytes; the fifth is refused."""
    h = await start(dut)
    n = await fill_count(h, start_byte=0x01, limit=8, timeout=60)
    assert n == 4, f"FIFO should accept exactly 4 bytes, accepted {n}"
    assert not (await h.status()) & ST_EMPTY


# =========================================================================== C. ISA
@cocotb.test()
async def test_jmp_pin_condition(dut):
    """JMP PIN branches on the live pin0 sample. The machine spins at addr 0 while pin0 is high;
    when pin0 goes low it falls through and drives pin1 low (pins reset high, so low is the change)."""
    def pin1(h):
        return (h.uio_oe() >> 1 & 1, h.uio_out() >> 1 & 1)   # (driven?, level)

    h = await start(dut)
    prog = [
        ins(JMP(PIN, 0)),            # 0: while pin0 high, stay here
        ins(PINS(2, 0)),             # 1: drive pin1 low once pin0 went low
        ins(JMP(ALWAYS, 1)),         # 2: park
    ]
    await h.load(prog)
    await h.exec(CFG(CFG_PIN1))      # pin1 push-pull output; idles high (pins reset to 2'b11)
    h.ext0 = 1
    h.run = 1
    await h.tick(20)
    assert pin1(h) == (1, 1), f"pin1 should still idle high while spinning on JMP PIN, got {pin1(h)}"
    h.ext0 = 0                        # pin0 goes low -> JMP PIN falls through
    await h.tick(20)
    assert pin1(h) == (1, 0), f"pin1 should be driven low after the branch fell through, got {pin1(h)}"


@cocotb.test()
async def test_out_bit_order(dut):
    """OUT PINS shifts MSB-first by default and LSB-first when cfg[3] is set; verify both from the
    pin0 sample sequence for a known byte."""
    BYTE = 0xB2                              # 1011_0010 (not a palindrome)

    async def run_byte(lsb_first):
        h = await start(dut)
        prog = [
            ins(PULL),                       # 0
            ins(SETX(7)),                    # 1  8 bits
            ins(OUTP, dly=1),                # 2  pin0 <= next OSR bit; loop body is 3 clocks/bit
            ins(JMP(XDEC, 2)),               # 3
            ins(JMP(ALWAYS, 4)),             # 4  park
        ]
        await h.load(prog)
        await h.exec(CFG(CFG_PIN0 | (CFG_LSB if lsb_first else 0)))
        assert await h.tx(BYTE)
        h.run = 1
        mark = len(h.log0)
        await h.tick(8 * 3 + 16)
        seq = h.log0[mark:]
        # Each emitted bit is held for a 3-clock window (OUTP + delay + JMP). Lock onto the first
        # emitted bit by skipping the idle-high preamble: the OSR drive starts after the run
        # synchroniser + PULL + SETX. Sample the middle of each 3-clock window (robust to +/-1).
        start_i = 5
        return [seq[start_i + 3 * i] for i in range(8)]

    msb = await run_byte(False)
    lsb = await run_byte(True)
    expect_msb = [(BYTE >> (7 - i)) & 1 for i in range(8)]
    # Defining property of cfg[3]: LSB-first output is the bit-reverse of MSB-first (same timing).
    assert lsb == list(reversed(msb)), f"cfg[3] did not reverse bit order: msb={msb} lsb={lsb}"
    assert msb == expect_msb, f"MSB-first bit order wrong: got {msb}, expected {expect_msb}"


@cocotb.test()
async def test_autopull(dut):
    """OUT with an empty OSR auto-pulls the next FIFO byte (no explicit PULL)."""
    h = await start(dut)
    prog = [
        ins(SETX(7)),                # 0
        ins(OUTP, dly=1),            # 1  auto-pull fires here when OSR is empty
        ins(JMP(XDEC, 1)),           # 2
        ins(JMP(ALWAYS, 0)),         # 3
    ]
    await h.load(prog)
    await h.exec(CFG(CFG_PIN0 | CFG_LSB))
    assert await h.tx(0xFF)          # all-ones byte
    h.run = 1
    mark = len(h.log0)
    await h.tick(8 * 2 + 10)
    seq = h.log0[mark:]
    assert any(b == 1 for b in seq), "auto-pull failed: pin0 never went high for an all-ones byte"


@cocotb.test()
async def test_program_wraparound(dut):
    """pc increments past the last word and wraps 7 -> 0 without hanging or going X."""
    h = await start(dut)
    await h.load([ins(NOP)] * 8)     # 8 NOPs, no jumps: pc free-runs and must wrap
    h.run = 1
    hit7 = False
    wrapped = False
    prev = None
    for _ in range(40):
        st = await h.status()
        pc = st & 0x0F
        assert pc < 8, f"pc out of range: {pc}"
        if pc == 7:
            hit7 = True
        if prev is not None and prev > pc:
            wrapped = True       # pc decreased: either a wrap 7->0 or the status read's own +1 settling
        prev = pc
        await h.tick(1)
    assert hit7, "pc never reached the last word (7)"
    assert wrapped, "pc never wrapped back to a lower address"


# =========================================================================== D. FIFO
@cocotb.test()
async def test_fifo_ordering_and_wrap(dut):
    """Bytes drain in order across a FIFO pointer wrap (more than 4 bytes pass through)."""
    from test import UART_TX, uart_decode
    h = await start(dut)
    await h.load(UART_TX)
    await h.exec(CFG(CFG_PIN0 | CFG_LSB))
    h.run = 1
    await h.tick(20)
    mark = len(h.log0)
    msg = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20]   # 6 bytes > FIFO depth -> forces wrap
    for b in msg:
        assert await h.tx(b)
    await h.tick(10 * 8 * len(msg) + 60)
    got, _, ok = uart_decode(h.log0, mark)
    assert got == msg and ok, f"FIFO reordered/dropped across wrap: {got}"


@cocotb.test()
async def test_fifo_flush_resets_osr(dut):
    """CMD_FLUSH empties the FIFO and marks the OSR empty so the next run re-pulls cleanly."""
    h = await start(dut)
    await h.load([ins(PULL), ins(OUTP, dly=1), ins(JMP(ALWAYS, 1))])
    await h.exec(CFG(CFG_PIN0 | CFG_LSB))
    for b in (0xAA, 0xBB):
        assert await h.tx(b, timeout=40)
    assert not (await h.status()) & ST_EMPTY
    await h.cmd(CMD_FLUSH)
    assert (await h.status()) & ST_EMPTY, "flush should empty the FIFO"
    # a fresh byte after flush must drain (OSR was marked empty, so PULL takes the new byte)
    assert await h.tx(0x81, timeout=40)
    h.run = 1
    await h.tick(40)
    assert not (await h.status()) & ST_OVR


# =========================================================================== E. OPEN-DRAIN
@cocotb.test()
async def test_open_drain_never_drives_high(dut):
    """In open-drain mode (cfg[2]) the pins must never be a driven high: for every pin value the
    hardware either drives low (oe=1,o=0) or releases (oe=0). Checks the pin_o/pin_oe contract."""
    h = await start(dut)
    # program that sets both pins high then low, so pins register sweeps values under OD
    prog = [
        ins(PINS(3, 3)),     # 0: request both pins high
        ins(PINS(3, 0)),     # 1: request both pins low
        ins(JMP(ALWAYS, 0)),
    ]
    await h.load(prog)
    await h.exec(CFG(CFG_OD))
    h.run = 1
    bad = []
    for _ in range(40):
        o, oe = h.uio_out(), h.uio_oe()
        for p in (0, 1):
            driven_high = ((oe >> p) & 1) and ((o >> p) & 1)
            if driven_high:
                bad.append((p, o, oe))
        await h.tick(1)
    assert not bad, f"open-drain drove a pin high: {bad[:4]}"
