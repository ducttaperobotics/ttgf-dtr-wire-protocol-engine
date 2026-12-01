# SPDX-License-Identifier: Apache-2.0
#
# cocotb tests for piolite. Each test loads a program over the host bus, exactly as an
# external microcontroller would, and checks the protocol on the two PIO pins.
#
# The Host class below is also the reference for a real driver: every method is a
# sequence of pin operations on ui_in / uo_out / uio.

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge

# ----------------------------------------------------------------------------- assembler
ALWAYS, NOTX, XDEC, PIN = 0, 1, 2, 3          # JMP conditions


def ins(op, side=None, dly=0):
    """12-bit instruction word: delay[11:9], side-set enable[8], side-set value[7], op[6:0]."""
    return (dly << 9) | ((0x100 | (side << 7)) if side is not None else 0) | op


def JMP(cond, addr): return (cond << 4) | addr
def SETX(v):         return 0x40 | v
def CFG(v):          return 0x50 | v
def PINS(mask, val): return 0x60 | (mask << 2) | val      # bit0 = pin0, bit1 = pin1


NOP, OUTP, OUTX, INP, PULL, PUSH = 0x60, 0x70, 0x71, 0x72, 0x73, 0x74

CFG_PIN0, CFG_PIN1, CFG_OD, CFG_LSB = 1, 2, 4, 8          # SET CFG bits
CMD_ACK, CMD_CLR, CMD_FLUSH = 1, 2, 4                     # MODE 3 command bits (bus[7] = 1)
ST_OVR, ST_RXV, ST_EMPTY, ST_STALL = 0x80, 0x40, 0x20, 0x10   # status byte; low nibble = pc

# ----------------------------------------------------------------------------- programs
UART_TX = [                              # 8 clocks per bit, data on pin0
    ins(PULL),                           # 0  wait for a byte, line idles high
    ins(PINS(1, 0), dly=6),              # 1  start bit
    ins(SETX(7)),                        # 2
    ins(OUTP, dly=6),                    # 3  data bit
    ins(JMP(XDEC, 3)),                   # 4
    ins(PINS(1, 1)),                     # 5  stop bit
    ins(JMP(ALWAYS, 0), dly=5),          # 6
]

UART_RX = [                              # 8 clocks per bit, data on pin0
    ins(JMP(PIN, 0)),                    # 0  spin while the line is high
    ins(SETX(7), dly=7),                 # 1
    ins(NOP, dly=1),                     # 2  land on the middle of bit 0
    ins(INP, dly=6),                     # 3  8th IN pushes the byte
    ins(JMP(XDEC, 3)),                   # 4
    ins(JMP(ALWAYS, 0)),                 # 5
]

WS_T1, WS_T2, WS_T3 = 3, 3, 4            # 10 clocks per bit: 8 MHz clock for 800 kHz
WS2812 = [                               # data on pin1 (side-set)
    ins(OUTX, side=0, dly=WS_T3 - 1),            # 0  low tail; stalls here (low) when out of data
    ins(JMP(NOTX, 3), side=1, dly=WS_T1 - 1),    # 1  high head
    ins(JMP(ALWAYS, 0), side=1, dly=WS_T2 - 1),  # 2  bit = 1: stay high
    ins(JMP(ALWAYS, 0), side=0, dly=WS_T2 - 1),  # 3  bit = 0: go low
]

I2C = [                                  # 12 clocks per bit, SDA = pin0, SCL = pin1, open-drain
    ins(PULL),                           # 0  wait for a byte with SCL held low
    ins(SETX(8)),                        # 1  8 data slots + ACK slot
    ins(OUTP, dly=3),                    # 2  SDA <= bit (9th OUT pulls the ACK-control byte)
    ins(INP, side=1, dly=3),             # 3  SCL high, sample SDA (8th IN pushes the data byte)
    ins(JMP(XDEC, 2), side=0, dly=3),    # 4  SCL low
    ins(PUSH),                           # 5  push the ACK bit (ISR bit 0)
    ins(JMP(ALWAYS, 0)),                 # 6
]


# ----------------------------------------------------------------------------- host model
class Host:
    """Drives the chip one clock at a time and resolves the two PIO pins.

    uio[0] PIN0   uio[1] PIN1   uio[2] WR   uio[4:3] MODE   uio[5] TX_TAKEN
    uio[6] RX_VALID   uio[7] RUN
    """

    def __init__(self, dut):
        self.dut = dut
        self.ui = 0
        self.wr = 0
        self.mode = 0
        self.run = 0
        self.ext0 = 1          # level on pin0 / pin1 when the chip is not driving them
        self.ext1 = 1
        self.sl0 = 1           # an open-drain device on pin0 (0 = pulling low)
        self.l0 = 1            # resolved pin levels
        self.l1 = 1
        self.log0 = []
        self.log1 = []
        self.hook = None       # called once per clock, e.g. a device model
        self.t = 0

    @staticmethod
    def _int(sig):
        v = sig.value
        assert v.is_resolvable, f"{sig._name} is undefined: {v}"
        return v.to_unsigned()

    def uio_out(self): return self._int(self.dut.uio_out)
    def uio_oe(self):  return self._int(self.dut.uio_oe)
    def taken(self):   return (self.uio_out() >> 5) & 1
    def rx_valid(self): return (self.uio_out() >> 6) & 1

    def _resolve(self):
        o, oe = self.uio_out(), self.uio_oe()
        self.l0 = ((o & 1) if (oe & 1) else self.ext0) & self.sl0
        self.l1 = ((o >> 1) & 1) if (oe & 2) else self.ext1

    async def tick(self, n=1):
        for _ in range(n):
            self._resolve()
            if self.hook:
                self.hook(self)
                self._resolve()
            self.dut.ui_in.value = self.ui
            self.dut.uio_in.value = (self.l0 | (self.l1 << 1) | (self.wr << 2)
                                     | (self.mode << 3) | (self.run << 7))
            await RisingEdge(self.dut.clk)
            await FallingEdge(self.dut.clk)
            self.t += 1
            self._resolve()
            self.log0.append(self.l0)
            self.log1.append(self.l1)

    async def reset(self):
        d = self.dut
        d.ena.value = 1
        d.ui_in.value = 0
        d.uio_in.value = 0b11
        d.rst_n.value = 0
        await ClockCycles(d.clk, 10)
        d.rst_n.value = 1
        await FallingEdge(d.clk)
        await self.tick(2)
        self.log0.clear()
        self.log1.clear()

    async def strobe(self):
        self.wr = 1
        await self.tick(5)     # bus must stay valid for five clocks after WR rises
        self.wr = 0
        await self.tick(3)

    async def exec(self, op):
        """Run one instruction now (no delay, no side-set)."""
        self.mode, self.ui = 3, op & 0x7F
        await self.strobe()
        self.mode = 0

    async def cmd(self, bits):
        self.mode, self.ui = 3, 0x80 | bits
        await self.strobe()
        self.mode = 0

    async def status(self):
        self.mode = 3
        await self.tick()
        v = self._int(self.dut.uo_out)
        self.mode = 0
        await self.tick()
        return v

    async def load(self, prog):
        """Halt, write the program at address 0 and leave pc at 0."""
        self.run = 0
        await self.tick(4)
        await self.exec(JMP(ALWAYS, 0))
        for w in prog:
            self.mode, self.ui = 1, w & 0xFF
            await self.strobe()
            self.mode, self.ui = 2, w >> 8
            await self.strobe()
        self.mode = 0
        await self.exec(JMP(ALWAYS, 0))

    async def tx(self, byte, timeout=4000):
        """Queue one byte. Returns False if the FIFO stayed full for `timeout` clocks."""
        self.mode, self.ui, self.wr = 0, byte, 1
        while not self.taken() and timeout > 0:
            await self.tick()
            timeout -= 1
        ok = bool(self.taken())
        self.wr = 0
        await self.tick()
        while self.taken():
            await self.tick()
        return ok

    async def rx(self, react=0, timeout=6000):
        """Wait for RX_VALID, read the byte after `react` clocks, release the register."""
        while not self.rx_valid() and timeout > 0:
            await self.tick()
            timeout -= 1
        if not self.rx_valid():
            return None
        await self.tick(react)
        v = self._int(self.dut.uo_out)
        await self.cmd(CMD_ACK)
        return v


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 100, unit="ns").start())
    h = Host(dut)
    await h.reset()
    return h


def uart_wave(data, tpb=8, lead=40, tail=40):
    w = [1] * lead
    for b in data:
        w += [0] * tpb
        for bit in range(8):
            w += [(b >> bit) & 1] * tpb
        w += [1] * tpb
    return w + [1] * tail


def uart_decode(w, begin, tpb=8):
    """Decode like a receiver: returns ([bytes], [start indices], framing_ok)."""
    got, starts, ok = [], [], True
    i = max(begin, 1)
    while i + 10 * tpb < len(w):
        if w[i - 1] == 1 and w[i] == 0:
            mid = i + tpb + tpb // 2
            got.append(sum(w[mid + tpb * b] << b for b in range(8)))
            ok = ok and w[mid + 8 * tpb] == 1
            starts.append(i)
            i += 9 * tpb + tpb // 2
        else:
            i += 1
    return got, starts, ok


def ws_decode(w, begin):
    """Returns (high time per pulse, index of each rising edge, longest low gap)."""
    highs, rises = [], []
    for i in range(max(begin, 1), len(w) - 12):
        if w[i - 1] == 0 and w[i] == 1:
            n = 0
            while w[i + n]:
                n += 1
            highs.append(n)
            rises.append(i)
    gap = max((rises[k] - rises[k - 1] - highs[k - 1] for k in range(1, len(rises))), default=0)
    return highs, rises, gap


# ----------------------------------------------------------------------------- tests
@cocotb.test()
async def test_uart_tx(dut):
    h = await start(dut)
    await h.load(UART_TX)
    await h.exec(CFG(CFG_PIN0 | CFG_LSB))
    h.run = 1
    await h.tick(20)
    mark = len(h.log0)
    msg = [0x55, 0xA3, 0x00, 0xFF, 0x3C]
    for b in msg:                        # more than the FIFO holds: tx() waits when it is full
        assert await h.tx(b)
    await h.tick(10 * 8 * len(msg) + 40)
    got, starts, ok = uart_decode(h.log0, mark)
    dut._log.info("UART TX decoded %s", [hex(v) for v in got])
    assert got == msg and ok
    assert all(b - a == 80 for a, b in zip(starts, starts[1:])), "frames are not back to back"


@cocotb.test()
async def test_uart_rx_slow_host(dut):
    """The holding register gives the host most of a frame to collect each byte."""
    h = await start(dut)
    await h.load(UART_RX)
    await h.exec(CFG(CFG_LSB))
    msg = [0x55, 0xA3, 0x00, 0xFF, 0x81]
    wave = uart_wave(msg)
    pos = [0]

    def drive(x):
        x.ext0 = wave[pos[0]] if pos[0] < len(wave) else 1
        pos[0] += 1

    h.hook = drive
    h.run = 1
    got = [await h.rx(react=50) for _ in msg]     # host takes 50 clocks (6 bit times) to react
    dut._log.info("UART RX received %s", [hex(v) if v is not None else None for v in got])
    assert got == msg
    assert not (await h.status()) & ST_OVR


@cocotb.test()
async def test_uart_rx_overrun(dut):
    h = await start(dut)
    await h.load(UART_RX)
    await h.exec(CFG(CFG_LSB))
    wave = uart_wave([0x55, 0xA3, 0x00], tail=300) + uart_wave([0x3C], lead=0)
    pos = [0]

    def drive(x):
        x.ext0 = wave[pos[0]] if pos[0] < len(wave) else 1
        pos[0] += 1

    h.hook = drive
    h.run = 1
    await h.tick(40 + 3 * 80 + 20)                # three frames arrive, nobody reads
    st = await h.status()
    assert st & ST_RXV and st & ST_OVR, "overrun was not flagged"
    assert h._int(dut.uo_out) == 0x55, "first byte should be kept, later ones dropped"
    await h.cmd(CMD_ACK | CMD_CLR)
    st = await h.status()
    assert not st & (ST_RXV | ST_OVR)
    assert await h.rx() == 0x3C, "reception did not recover after the overrun"


async def ws_send(h, data, pause_at, pause):
    await h.load(WS2812)
    await h.exec(PINS(2, 0))                      # DIN low
    await h.exec(CFG(CFG_PIN1))                   # pin1 push-pull, MSB first
    h.run = 1
    await h.tick(20)
    mark = len(h.log1)
    for k, b in enumerate(data):
        if k == pause_at:
            await h.tick(pause)                   # the host goes away for a while
        assert await h.tx(b)
    await h.tick(80 * 6 + 40)
    highs, rises, gap = ws_decode(h.log1, mark)
    value = 0
    for n in highs:
        assert n in (WS_T1, WS_T1 + WS_T2), f"bad pulse width {n}"
        value = (value << 1) | (n == WS_T1 + WS_T2)
    return value, len(highs), rises, gap


@cocotb.test()
async def test_ws2812_host_hiccup(dut):
    """A 300-clock host pause (37 us at 8 MHz) is absorbed by the FIFO: no stretched bit."""
    h = await start(dut)
    data = [0xA5, 0x0F, 0xC3, 0x00, 0xFF, 0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE]
    value, nbits, rises, gap = await ws_send(h, data, pause_at=7, pause=300)
    assert nbits == 96 and value == int.from_bytes(bytes(data), "big")
    assert all(b - a == 10 for a, b in zip(rises, rises[1:])), "a bit period was stretched"


@cocotb.test()
async def test_ws2812_starved(dut):
    """A pause longer than the FIFO covers stalls with the line low; the data stays intact."""
    h = await start(dut)
    data = [0xA5, 0x0F, 0xC3, 0x00, 0xFF, 0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0xDE]
    value, nbits, rises, gap = await ws_send(h, data, pause_at=7, pause=700)
    dut._log.info("WS2812 starved: longest low gap %d clocks", gap)
    assert nbits == 96 and value == int.from_bytes(bytes(data), "big")
    assert gap > 100, "expected the line to be held low while starved"


@cocotb.test()
async def test_tx_fifo_backpressure_and_flush(dut):
    h = await start(dut)
    await h.load(UART_TX)
    await h.exec(CFG(CFG_PIN0 | CFG_LSB))
    for b in (1, 2, 3, 4):                        # halted: four bytes fit
        assert await h.tx(b, timeout=40)
    assert not await h.tx(5, timeout=60), "fifth byte should not be accepted while full"
    assert not (await h.status()) & ST_EMPTY
    await h.cmd(CMD_FLUSH)
    assert (await h.status()) & ST_EMPTY
    msg = [0x11, 0x22, 0x44, 0x88]                # refill while halted, then let it drain in order
    for b in msg:
        assert await h.tx(b, timeout=40)
    mark = len(h.log0)
    h.run = 1
    await h.tick(10 * 8 * 4 + 60)
    got, _, ok = uart_decode(h.log0, mark)
    assert got == msg and ok
    st = await h.status()
    assert st & ST_EMPTY and st & ST_STALL and (st & 0x0F) == 0, "should be parked on PULL at 0"


class I2CSlave:
    """Minimal open-drain slave: ACKs its address, stores writes, returns `rdata` on reads."""

    def __init__(self, addr=0x50, rdata=0xC5):
        self.addr, self.rdata = addr, rdata
        self.pscl = self.psda = 1
        self.bit, self.sh, self.rd, self.addressed, self.drive = -1, 0, 0, 0, 1
        self.wrote, self.starts, self.stops, self.master_ack = [], 0, 0, None

    def __call__(self, x):
        scl, sda = x.l1, x.l0
        if scl and self.pscl and self.psda and not sda:          # START
            self.starts += 1
            self.bit, self.sh, self.addressed, self.rd, self.drive = 0, 0, 0, 0, 1
        elif scl and self.pscl and not self.psda and sda:        # STOP
            self.stops += 1
            self.bit, self.drive = -1, 1
        elif scl and not self.pscl and self.bit >= 0:            # rising edge: sample
            if self.bit < 8:
                self.sh = (self.sh << 1) | sda
            elif self.rd and self.addressed == 2:
                self.master_ack = sda
            self.bit += 1
        elif not scl and self.pscl and self.bit >= 0:            # falling edge: drive
            self.drive = 1
            if self.bit == 8:
                if self.addressed == 0:
                    if (self.sh >> 1) == self.addr:
                        self.addressed, self.rd, self.drive = 1, self.sh & 1, 0
                    else:
                        self.bit = -1
                elif not self.rd:
                    self.wrote.append(self.sh)
                    self.drive = 0
            elif self.bit == 9:
                self.bit, self.sh = 0, 0
                if self.addressed == 1:
                    self.addressed = 2
                if self.rd and self.addressed == 2:
                    self.drive = (self.rdata >> 7) & 1
            elif self.rd and self.addressed == 2 and self.bit < 8:
                self.drive = (self.rdata >> (7 - self.bit)) & 1
        self.pscl, self.psda = scl, sda
        x.sl0 = self.drive


@cocotb.test()
async def test_i2c_master(dut):
    h = await start(dut)
    await h.load(I2C)
    await h.exec(CFG(CFG_OD))
    s = I2CSlave()
    h.hook = s
    h.run = 1
    await h.tick(10)

    async def parked():                           # wait until the SM sits on PULL at address 0
        for _ in range(200):
            st = await h.status()
            if st & ST_STALL and (st & 0x0F) == 0:
                return
            await h.tick(2)
        assert False, "state machine never parked"

    async def i2c_start():
        await parked()
        await h.exec(PINS(1, 0))                  # SDA low while SCL is high
        await h.exec(PINS(2, 0))                  # SCL low

    async def i2c_stop():
        await parked()
        await h.exec(PINS(1, 0))                  # SDA low
        await h.exec(PINS(2, 2))                  # SCL high
        await h.exec(PINS(1, 1))                  # SDA high

    async def xfer(data, ackctl=0xFF):
        """One bus byte. Returns (byte seen on the bus, ACK bit: 0 = acknowledged)."""
        assert await h.tx(data)
        seen = await h.rx()
        assert await h.tx(ackctl)                 # bit 7: 1 = release SDA, 0 = drive ACK
        ack = await h.rx()
        return seen, ack & 1

    await i2c_start()                             # write 0x3C to device 0x50
    _, a1 = await xfer(0xA0)
    _, a2 = await xfer(0x3C)
    await i2c_stop()
    assert (a1, a2) == (0, 0) and s.wrote == [0x3C]
    assert (s.starts, s.stops) == (1, 1)

    await i2c_start()                             # read one byte and NACK it
    _, a3 = await xfer(0xA1)
    byte, _ = await xfer(0xFF, ackctl=0xFF)
    await i2c_stop()
    dut._log.info("I2C read back 0x%02X", byte)
    assert a3 == 0 and byte == 0xC5 and s.master_ack == 1
    assert (s.starts, s.stops) == (2, 2)

    await i2c_start()                             # nobody at this address
    _, a4 = await xfer(0x46)
    await i2c_stop()
    assert a4 == 1
    assert not (await h.status()) & ST_OVR
