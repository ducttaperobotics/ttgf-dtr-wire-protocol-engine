# SPDX-License-Identifier: Apache-2.0
#
# Runs the PC-side driver (fpga/fpga_host.py) against a simulation of the FPGA harness,
# with the serial port replaced by a bit-level UART model.

import os
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

from fpga_host import ST_EMPTY, ST_STALL, BridgeError, FpgaHost   # noqa: E402
from piolite_asm import assemble_file                              # noqa: E402
from piolite_host import I2CSlaveModel, Sh1106Model, Ssd1306Model, uart_decode, uart_wave   # noqa: E402
from ssd1306 import PROFILES, Display, guess_from_status           # noqa: E402
import oled                                                        # noqa: E402

CPB = 8          # bridge clocks per serial bit in tb_fpga.v


def program(name):
    return assemble_file(os.path.join(HERE, "..", "..", "programs", name + ".asm"))


class SimLink:
    """A serial port made of simulator signals. It listens all the time, like a real one,
    so replies that come back while a long message is still being sent are not lost."""

    def __init__(self, dut):
        self.dut = dut
        self.got = []
        self.gap = 0            # idle clocks between sent bytes, to act like a slower port
        cocotb.start_soon(self._listen())

    async def _listen(self):
        d = self.dut
        while True:
            await FallingEdge(d.uart_tx)                    # start bit
            await ClockCycles(d.clk, CPB + CPB // 2)        # middle of data bit 0
            value = 0
            for i in range(8):
                # an undefined bit (uo_out before any byte has been received) reads as 0
                value |= (1 if str(d.uart_tx.value) == "1" else 0) << i
                await ClockCycles(d.clk, CPB)
            assert d.uart_tx.value == 1, "bad stop bit from the bridge"
            self.got.append(value)

    async def xfer(self, data, reply_length, patience=400000):
        d = self.dut
        for byte in data:
            for bit in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
                d.uart_rx.value = bit
                await ClockCycles(d.clk, CPB)
            if self.gap:
                await ClockCycles(d.clk, self.gap)
        for _ in range(patience):
            if len(self.got) >= reply_length:
                break
            await ClockCycles(d.clk, CPB)
        else:
            raise BridgeError("no answer from the FPGA")
        reply, self.got = self.got[:reply_length], self.got[reply_length:]
        return bytes(reply)


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 40, unit="ns").start())
    dut.rst.value = 1
    dut.uart_rx.value = 1
    dut.ext0.value = 1
    dut.ext1.value = 1
    await ClockCycles(dut.clk, 10)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 4)
    host = FpgaHost(SimLink(dut), base_hz=24_000_000)
    assert await host.ping()
    await host.reset()
    return host


async def record_pins(dut, log0, log1):
    """Sample the two pins once per chip clock, like the pin-level tests do."""
    while True:
        await RisingEdge(dut.clk_core)
        await FallingEdge(dut.clk)
        log0.append(int(dut.pin0.value))
        log1.append(int(dut.pin1.value))


@cocotb.test()
async def test_uart_tx_over_bridge(dut):
    host = await start(dut)
    assert await host.set_clock(8_000_000) == 8_000_000        # divider 3
    await host.load(program("uart_tx"))
    log0, log1 = [], []
    cocotb.start_soon(record_pins(dut, log0, log1))
    await host.run(True)
    msg = list(b"Hi!")
    for b in msg:
        assert await host.tx(b)
    await host.wait(10 * 8 * len(msg) + 40)
    got, _, ok = uart_decode(log0)
    dut._log.info("PIN0 decoded as UART: %s", bytes(got))
    assert got == msg and ok
    st = await host.status()
    assert st & ST_EMPTY and st & ST_STALL


@cocotb.test()
async def test_blink_and_pin_readback(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("blink"))
    await host.set_clock(24_000_000 / 40)                       # slow enough for the PC to watch
    log0, log1 = [], []
    cocotb.start_soon(record_pins(dut, log0, log1))
    await host.run(True)
    seen = []
    for _ in range(40):
        seen.append((await host.read())[4])                     # PIN1 as the PC sees it
    rises = [i for i in range(1, len(log1)) if log1[i - 1] == 0 and log1[i] == 1]
    assert len(rises) == 10 and all(b - a == 16 for a, b in zip(rises, rises[1:]))
    assert 0 in seen and 1 in seen, "the PC should see PIN1 both high and low while it flashes"
    assert seen[-1] == 0 and int(dut.pin1.value) == 0, "PIN1 should be low when the program is done"
    assert int(dut.led.value) & 2 == 0, "LED2 should be off when the program is done"
    assert (await host.status()) & 0x0F == 3


@cocotb.test()
async def test_uart_rx_over_bridge(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("uart_rx"))
    await host.run(True)
    msg = [0x55, 0xA3, 0x00]
    got = []
    for b in msg:                                               # one byte at a time: polling over
        for level in uart_wave([b], lead=4, tail=4):            # serial is slow next to the chip clock
            dut.ext0.value = level
            await RisingEdge(dut.clk_core)
        dut.ext0.value = 1
        for _ in range(4):
            v = await host.rx()
            if v is not None:
                got.append(v)
                break
    assert got == msg, f"received {got}"


async def run_i2c_slave(dut, slave):
    """Connect the I2C device model to the two pins, stepping it once per chip clock."""
    while True:
        await RisingEdge(dut.clk_core)
        await FallingEdge(dut.clk)
        dut.ext0.value = slave.step(int(dut.pin1.value), int(dut.pin0.value))


@cocotb.test()
async def test_i2c_over_bridge(dut):
    host = await start(dut)
    assert await host.set_clock(1_200_000) == 1_200_000          # 100 kHz bus
    await host.load(program("i2c"))
    slave = I2CSlaveModel(addr=0x50, rdata=0xC5)
    cocotb.start_soon(run_i2c_slave(dut, slave))
    await host.run(True)

    assert await host.i2c_scan(0x4E, 0x52) == [0x50]
    assert await host.i2c_write(0x50, [0x3C, 0x7E])
    assert slave.wrote == [0x3C, 0x7E]
    assert not await host.i2c_write(0x23, [0x00]), "nobody is at 0x23"
    assert await host.i2c_read(0x50, 2) == bytes([0xC5, 0xC5])
    assert slave.master_ack == 1, "the last byte read should be NACKed"

    starts, stops = slave.starts, slave.stops                    # write, repeated START, read
    assert await host.i2c_write(0x50, [0x10], stop=False)
    assert await host.i2c_read(0x50, 1) == bytes([0xC5])
    assert (slave.starts, slave.stops) == (starts + 2, stops + 1)
    assert await host.i2c_read(0x23, 1) is None


@cocotb.test()
async def test_tx_fifo_full_is_reported(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("uart_tx"))                         # loaded but not started
    for b in range(4):
        assert await host.tx(b)
    assert not await host.tx(4), "a fifth byte should be refused while the FIFO is full"
    assert (await dut_reply(host, 0x7E)) == 0x3F                # unknown command


async def dut_reply(host, opcode):
    return (await host.link.xfer(bytes([opcode]), 1))[0]


# ------------------------------------------------------------------ bridge version 2
@cocotb.test()
async def test_version_and_batched_commands(dut):
    host = await start(dut)
    assert await host.version() == 3
    await host.set_clock(8_000_000)
    prog = program("blink")
    host.begin()                                                # the whole load in one message
    await host.load(prog)
    await host.flush()
    words = [int(dut.dut.chip.core.mem[i].value) for i in range(8)]
    assert words == prog.padded(8), "the program store should hold what was sent"


@cocotb.test()
async def test_bulk_tx(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("uart_tx"))
    log0, log1 = [], []
    cocotb.start_soon(record_pins(dut, log0, log1))
    await host.run(True)
    msg = list(b"Many bytes, one command.")                     # far more than the 4-byte FIFO
    await host.bulk_tx(msg)
    await host.wait_status(ST_EMPTY | ST_STALL, ST_EMPTY | ST_STALL)
    got, _, ok = uart_decode(log0)
    dut._log.info("PIN0 decoded as UART: %s", bytes(got))
    assert got == msg and ok


@cocotb.test()
async def test_bulk_tx_reports_a_stuck_program(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("uart_tx"))                         # loaded but not started
    try:
        await host.bulk_tx(range(10))
        raise AssertionError("ten bytes cannot fit while nothing takes them")
    except BridgeError as err:
        dut._log.info("as expected: %s", err)
    assert await host.ping(), "the bridge should have swallowed the rest and be ready again"
    try:
        await host.wait_status(0xFF, 0xFF)                      # a status that never appears
        raise AssertionError("the wait should give up")
    except BridgeError as err:
        dut._log.info("as expected: %s", err)
    assert await host.ping()


@cocotb.test()
async def test_i2c_fast_write(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("i2c"))
    await host.set_clock(1_200_000)                             # serial is now much faster than the
    slave = I2CSlaveModel(addr=0x50, rdata=0xC5)                # bus, so bytes queue in the bridge
    cocotb.start_soon(run_i2c_slave(dut, slave))
    await host.run(True)
    data = [(7 * i + 3) & 0xFF for i in range(40)]
    await host.i2c_write_fast(0x50, data)
    assert slave.wrote == data and (slave.starts, slave.stops) == (1, 1)
    # the other way round: a bus much faster than the serial port, so the program has to
    # wait between bytes with the clock line held low
    await host.set_clock(8_000_000)
    host.link.gap = 600
    del slave.wrote[:]
    await host.i2c_write_fast(0x50, data[:12])
    assert slave.wrote == data[:12] and (slave.starts, slave.stops) == (2, 2)
    host.link.gap = 0
    await host.set_clock(1_200_000)
    del slave.wrote[:]
    # the ordinary, checked calls still work afterwards
    assert await host.i2c_write(0x50, [0xAA]) and slave.wrote == [0xAA]
    assert await host.i2c_read(0x50, 1) == bytes([0xC5])
    assert not await host.i2c_write(0x23, [0x00])


@cocotb.test()
async def test_oled_driver(dut):
    host = await start(dut)
    await host.set_clock(8_000_000)
    await host.load(program("i2c"))
    panel = Ssd1306Model(addr=0x3C, status=0x43)
    cocotb.start_soon(run_i2c_slave(dut, panel))
    await host.run(True)

    # the part of "probe" that needs no person: find it and read its status byte
    addr, status, description, profile = await oled.identify(host)
    dut._log.info("found 0x%02X, status 0x%02X: %s", addr, status, description)
    assert (addr, status, profile) == (0x3C, 0x43, "ssd1306-128x32")
    assert oled.candidates(profile)[0] == profile and set(oled.candidates(profile)) == set(PROFILES)

    display = Display(host, "ssd1306-128x32", 0x3C)
    await display.init()
    assert panel.lit() and panel.rows == 32 and panel.addressing == 0

    display.test_card()
    await display.show()
    assert bytes(panel.ram[:512]) == bytes(display.fb), "the panel should hold the test card"

    display.clear()
    display.text(8, 8, "piolite", scale=2)
    await display.show()
    assert bytes(panel.ram[:512]) == bytes(display.fb), "the second frame should replace the first"
    assert panel.data_bytes == 1024 and not any(panel.ram[512:])


class DirectPort:
    """Feeds a display model directly, with no chip in between."""

    def __init__(self, model):
        self.model = model

    async def i2c_write_fast(self, addr, data):
        self.model.on_start()
        for byte in data:
            self.model.on_write(byte)


@cocotb.test()
async def test_display_profiles(dut):
    """Every profile against a model of its controller. No chip involved, so it is quick."""
    await start(dut)
    for name, model, status in (("ssd1306-128x32", Ssd1306Model, 0x43),
                                ("ssd1306-128x64", Ssd1306Model, 0x46),
                                ("sh1106-128x64", Sh1106Model, 0x48)):
        assert guess_from_status(status)[1] == name
        panel = model()
        display = Display(DirectPort(panel), name)
        await display.init()
        assert panel.lit() and panel.rows == display.height
        display.test_card()
        await display.show()
        display.text(3, 3, "x")
        await display.show()
        shown = panel.visible(display.pages, PROFILES[name]["column_offset"])
        assert shown == bytes(display.fb), f"{name}: the panel does not show the frame"
    # the animations: one generation of Life against the obvious way of computing it
    rows = [(0x9E3779B97F4A7C15F39CC0605CEDC834 * (y + 3)) >> 7 & (2**128 - 1) for y in range(32)]
    for _ in range(4):
        slow = []
        for y in range(32):
            row = 0
            for x in range(128):
                n = sum(rows[(y + dy) % 32] >> ((x + dx) % 128) & 1
                        for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx, dy) != (0, 0))
                if n == 3 or (n == 2 and rows[y] >> x & 1):
                    row |= 1 << x
            slow.append(row)
        rows = oled.life_step(rows, 128)
        assert rows == slow


@cocotb.test()
async def test_serial_buffer_overflow_is_flagged(dut):
    host = await start(dut)
    await host.set_clock(24_000_000 / 700)                      # a slow chip clock...
    link = host.link
    replies = await link.xfer(bytes([0x07, 0xFF]) + bytes(2100), 2049)   # ...a long wait, 2100 pings
    assert replies[0] == 0x4B and set(replies[1:]) == {0x5A}
    await ClockCycles(dut.clk, 400)
    assert not link.got, "the pings beyond the 2048-byte buffer are lost"
    await host.read()
    assert host.buffer_overflowed
    await host.reset()
    await host.read()
    assert not host.buffer_overflowed


def ws2812_decode(log):
    """Decode a per-chip-clock sample log of the WS2812 line into bytes.

    Every bit begins with a rising edge; the line then stays high for T1H chip clocks
    (6 for a 1, 3 for a 0 with T1=T2=T3=3/3/4) before falling. Return (bytes, high_runs),
    with bits packed MSB first, which is the order the program shifts them out."""
    bits, runs = [], []
    i, n = 0, len(log)
    while i < n:
        if log[i] and (i == 0 or not log[i - 1]):           # rising edge = start of a bit
            j = i
            while j < n and log[j]:
                j += 1
            high = j - i
            runs.append(high)
            bits.append(1 if high >= 5 else 0)              # 6 -> 1, 3 -> 0 (threshold between)
            i = j
        else:
            i += 1
    out = bytearray()
    for k in range(0, len(bits) - 7, 8):
        b = 0
        for bit in bits[k:k + 8]:
            b = (b << 1) | bit
        out.append(b)
    return bytes(out), runs


@cocotb.test()
async def test_ws2812_waveform(dut):
    """programs/ws2812.asm turns bytes into the WS2812 line code: each bit is a high
    pulse, long for a 1 and short for a 0. Send a known pattern and read it back off PIN1.

    (In this sim the modelled serial outpaces the chip, so the FIFO never underruns and the
    bits are contiguous. On real hardware at 115200 the link is ~8.7x too slow and the line
    tears between bytes, which is why the Cmod bridge is built at 2 Mbaud -- see fpga/README.md.)"""
    host = await start(dut)
    assert await host.set_clock(8_000_000) == 8_000_000         # WS2812 timing needs 8 MHz
    await host.load(program("ws2812"))
    log0, log1 = [], []
    cocotb.start_soon(record_pins(dut, log0, log1))
    await host.run(True)

    msg = [0x81, 0x7E, 0x00, 0xFF, 0xAA, 0x55]                  # two LEDs' worth, varied bits
    await host.bulk_tx(msg)
    await host.wait_status(ST_EMPTY | ST_STALL, ST_EMPTY | ST_STALL)
    await ClockCycles(dut.clk, 40)                              # let the last bit's low tail land

    got, runs = ws2812_decode(log1)
    dut._log.info("PIN1 decoded as WS2812: %s  (high runs: %s)", got.hex(), runs)
    assert len(runs) == 8 * len(msg), f"expected {8 * len(msg)} bits, saw {len(runs)}"
    assert set(runs) <= {3, 6}, f"every pulse should be a 0 (3 clocks) or 1 (6 clocks): {sorted(set(runs))}"
    assert got == bytes(msg), f"sent {bytes(msg).hex()}, read back {got.hex()}"
    assert int(dut.pin1.value) == 0, "the line rests low once the data runs out"


@cocotb.test()
async def test_aux_gate(dut):
    """Command 0C drives the aux pin that enables an external WS2812 AND-gate. It resets to
    1 (gate open, data passes) and then follows bit 0 of the command byte."""
    host = await start(dut)
    assert await host.version() == 3
    assert int(dut.aux.value) == 1, "aux should reset to 1 (gate open)"
    await host.set_aux(False)
    await ClockCycles(dut.clk, 4)
    assert int(dut.aux.value) == 0, "set_aux(False) should pull the gate low"
    await host.set_aux(True)
    await ClockCycles(dut.clk, 4)
    assert int(dut.aux.value) == 1, "set_aux(True) should open the gate again"

