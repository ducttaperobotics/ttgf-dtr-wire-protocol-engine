# Review of the demo programs

A walk through each `.asm` file in this directory: what it does, how the timing works
out, and the assumptions it leans on. All six assemble without error and fit inside the
chip's 8-instruction limit.

To reproduce the assembled words quoted below:

    python3 tools/piolite_asm.py programs/<file>.asm

## Summary

| File | Words | Config | Pins | Clock | Idle state comes from |
|---|---|---|---|---|---|
| `blink.asm` | 4/8 | `pin1` | PIN1 out | 16 x flash rate | `.init set pin1,0` |
| `uart_tx.asm` | 7/8 | `pin0 lsb` | PIN0 out | 8 x baud | pins reset high (no init) |
| `uart_rx.asm` | 6/8 | `lsb` | PIN0 in | 8 x baud | input; line idles high |
| `ws2812.asm` | 4/8 | `pin1` | PIN1 out | 8 MHz | `.init set pin1,0` |
| `spi_tx.asm` | 2/8 | `pin0 pin1` | PIN0 data, PIN1 clk | 4 x bit rate | `.init set pins,0` |
| `i2c.asm` | 7/8 | `opendrain` | PIN0 SDA, PIN1 SCL | 12 x SCL rate | pins reset high (released) |

One assumption runs through several of these: the hardware resets both pins **high**
(`piolite_model.py`, `self.pins = 0b11`). `uart_tx` and `i2c` depend on that for their
idle level; the programs whose protocols rest low (`blink`, `ws2812`, `spi_tx`) set the
level explicitly with `.init`.

## blink.asm

```
    set x, 9
loop:
    nop          side 1 [7]   ; LED on,  8 clocks
    jmp x-- loop side 0 [7]   ; LED off, 8 clocks
done:
    jmp done     side 0       ; park with the LED off
```

PIN1 is never touched by `set pins`; side-set drives it the whole time. `nop side 1 [7]`
holds it high for 8 clocks and `jmp x-- loop side 0 [7]` holds it low for 8, so one flash
is 16 clocks (the "16 x flash rate" clock). `set x, 9` runs the body 10 times, because
`jmp x--` is still taken at `x == 1` and only falls through at `x == 0`. The trailing
`jmp done side 0` parks forever with the LED low.

Limit worth knowing: X is a 4-bit counter, so `set x` tops out at 15 and this pattern
can't ask for more than 16 flashes.

## uart_tx.asm

```
start:
    pull                      ; wait for a byte; line idles high meanwhile
    set pin0, 0      [6]      ; start bit
    set x, 7
bitloop:
    out pins         [6]      ; next data bit
    jmp x-- bitloop           ; 8 clocks per bit
    set pin0, 1               ; stop bit
    jmp start        [5]
```

Each bit is padded to 8 clocks: the start bit is `set pin0,0 [6]` (7) plus `set x,7` (1);
each data bit is `out pins [6]` (7) plus `jmp x--` (1). `.config lsb` sends the low bit
first, as UART expects.

Two details are easy to get wrong and are handled correctly here:

- **Stop bit length.** `set pin0,1` (1) + `jmp start [5]` (6) is only 7 clocks of high.
  The 8th clock comes from the next `pull`, which always costs at least one clock before
  the following `set pin0,0` can pull the line low again. Back-to-back frames still get a
  full 8-clock stop bit.
- **First frame.** There is no `.init`, so the idle-high level before the first byte
  relies on pins resetting high. If that reset convention ever changed, this program would
  need `.init set pin0, 1`, otherwise the first start bit's falling edge would be missing.

## uart_rx.asm

```
start:
    jmp pin start             ; spin while the line is high (idle)
    set x, 7         [7]      ; start bit seen
    nop              [1]      ; wait toward the middle of bit 0
bitloop:
    in pins          [6]      ; sample (8th `in` auto-pushes the byte)
    jmp x-- bitloop
    jmp start
```

`jmp pin start` polls PIN0 and falls through on the start bit's falling edge. The wait
before the first sample is `set x,7 [7]` (8 clocks, the rest of the start bit) plus
`nop [1]` (2), landing the first `in` a few clocks into data bit 0, near its center. Each
`bitloop` pass is `in pins [6]` (7) + `jmp x--` (1) = 8 clocks, holding every sample near
its bit center. The hardware pushes automatically on the 8th `in`, so no explicit `push`
is needed.

No parity, no stop-bit check: it resynchronizes on the next idle-high-to-low edge. That is
the expected scope for a demo receiver.

## ws2812.asm

```
bitloop:
    out x          side 0 [T3 - 1]   ; low tail; stalls here when out of data
    jmp !x do_zero side 1 [T1 - 1]   ; every bit starts high
    jmp bitloop    side 1 [T2 - 1]   ; a 1 stays high longer
do_zero:
    jmp bitloop    side 0 [T2 - 1]   ; a 0 drops low early
```

With `T1 = T2 = 3`, `T3 = 4` every bit is 10 clocks, which is 1.25 us at 8 MHz (800 kHz).
`out x` pulls the next bit into X so the program can branch on it. Every bit starts high.
A 1 stays high through `jmp bitloop side 1` (6 clocks high, 4 low); a 0 drops early via
`do_zero side 0` (3 high, 7 low). That matches the WS2812 timing (~0.35 us vs ~0.7 us
high).

The reset/latch gap between frames is free: when the FIFO drains, `out x side 0` stalls
with PIN1 held low, which is exactly the long low pulse the LEDs need. Byte order is
green, red, blue, MSB first (the default), as the part expects.

## spi_tx.asm

```
bitloop:
    out pins     side 0 [1]   ; clock low, next data bit; stalls here when out of data
    jmp bitloop  side 1 [1]   ; clock high
```

The whole SPI mode-0 transmitter is two words: data changes while the clock (PIN1) is low,
and the receiver samples on the rising edge. Four clocks per bit, two low and two high.
`.init set pins, 0` rests clock and data low at the start, and because the stall point is
`out pins side 0`, an empty FIFO parks the clock low rather than leaving it stuck high.
There is no chip-select or framing; the host would drive CS externally.

## i2c.asm

```
start:
    pull
    set x, 8
bitloop:
    out pins          [3]
    in pins    side 1 [3]
    jmp x-- bitloop side 0 [3]
    push
    jmp start
```

An open-drain byte engine: 8 data bits plus the ACK slot, so `set x, 8` gives 9 loop
passes. Side-set toggles SCL (`side 1` high to sample, `side 0` low). Per bus byte the host
writes two bytes (data, then an ACK-control byte) and reads two back (the byte seen on the
bus, then the ACK level). START and STOP are not in the program; the host executes them
with MODE-3 `set pins` instructions while the state machine is parked on `pull`.

`.config opendrain` plus the reset-high pins is what makes "drive 1 = release to the
pull-up" work, so external pull-ups on SDA and SCL are required.

## Cross-cutting notes

- **Stall point doubles as idle state.** In every program the blocking instruction
  (`out` or `pull`) sits at the protocol's idle level, with side-set holding the right pin
  value during the stall. That is why none of them need a separate "wait for idle" path.
- **Reset-high pins are load-bearing** for `uart_tx` (idle high) and `i2c` (released). A
  one-line comment in `uart_tx.asm` noting this would make the only non-obvious correctness
  assumption explicit.
- **No defensive framing.** The receivers and bus engines skip parity, stop-bit checks,
  and clock stretching / arbitration. That is appropriate for 8-instruction demos, but
  these are not drop-in production protocol stacks.
