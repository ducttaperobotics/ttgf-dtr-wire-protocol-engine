# piolite on TinyTapeout silicon (RP2040 host) — DRAFT

This folder drives the **real chip** (`tt_um_ducttaperobotics_piolite`) from the TinyTapeout
demo board's RP2040. It is the silicon counterpart of `fpga/` — same programs, same device
logic, different host.

> **Status: draft.** Written against the documented TinyTapeout `tt` MicroPython API before the
> chip is in hand. The host protocol and the WS2812/I2C logic are ports of code already proven
> in sim and on the FPGA; the only things to verify on real hardware are the handful of
> **`tt`-API** lines in `piolite_tt.py` (all marked with a `# TT-API` comment) and the WS2812
> streaming timing. Treat the first bring-up as "confirm the API names, then confirm timing."

## Why it's different from the FPGA

On the Cmod A7 a **bridge** ran on the FPGA fabric and spoke USB-serial to your PC. The ASIC has
no bridge — it's just the piolite core with the TinyTapeout pins. So the RP2040 has to *be* the
host: generate the chip clock, drive the host bus, and read the status pins. `piolite_tt.py`
does exactly what `fpga/piolite_bridge.v` + `fpga/fpga_host.py` did, in one MicroPython file.

**Good news:** the RP2040 drives the host bus directly (not a 115200 serial link), so it feeds
WS2812 bytes far faster than the chip consumes them. The whole 2 Mbaud saga was an FPGA-serial
artifact and does not apply here.

## Chip pins (from `src/project.v`)

| Pins | Meaning | Direction |
|---|---|---|
| `ui_in[7:0]` | host data byte | RP2040 → chip |
| `uo_out[7:0]` | RX byte / status | chip → RP2040 |
| `uio[0]` | **PIN0** — I2C SDA / UART | chip ↔ device |
| `uio[1]` | **PIN1** — I2C SCL / WS2812 DIN | chip → device |
| `uio[2]` | WR strobe | RP2040 → chip |
| `uio[3:4]` | MODE0/1 | RP2040 → chip |
| `uio[5]` | TX_TAKEN | chip → RP2040 |
| `uio[6]` | RX_VALID | chip → RP2040 |
| `uio[7]` | RUN | RP2040 → chip |

The RP2040 drives uio bits `{2,3,4,7}` and reads `{5,6}`; bits `{0,1}` belong to the chip and
the devices wired to them. That is `uio_oe_pico = 0x9C`.

## Wiring (TT demo board PMOD carrying `uio`)

- **OLED SDA → uio[0] (PIN0)**, pull-up to 3V3
- **OLED SCL → uio[1] (PIN1)**, pull-up to 3V3
- **WS2812 DIN → uio[1] (PIN1)** — directly, or through the gate below
- WS2812 **+5V from its own supply**, grounds common; a 3.3→5V level shifter on DIN is wise.

### Optional gate (keep the panel dark during the OLED phase)

Same `74HC08` AND gate as the FPGA version (`DIN = PIN1 AND enable`), but the enable comes from
a **spare RP2040 GPIO** instead of a chip pin — the RP2040 is the host, so it knows the phase.
Pass that GP number as `gate_gp`; the driver pulls it low during the OLED phase and high for the
WS2812 phase. See `fpga/README.md` for the 74HC08 pinout and the 5V-level-shift trick.

## Running it

1. Flash MicroPython + the TinyTapeout `ttboard` firmware on the demo board (standard TT setup).
2. Copy **`piolite_tt.py`** onto the Pico. For OLED *graphics*, also copy **`tools/ssd1306.py`**
   and **`tools/font8x8.py`** — `piolite_tt.Host` exposes `i2c_write_fast`, which is all they
   need. Without them the OLED phase just scans the bus to prove the panel answers.
3. In the REPL:
   ```python
   import piolite_tt
   piolite_tt.ws2812_demo(gate_gp=22)      # WS2812 only — do this first
   piolite_tt.combo(gate_gp=22)            # OLED then WS2812, looping
   ```
   Drop `gate_gp=` (or pass `None`) if you didn't fit the 74HC08; the panel will speckle during
   the OLED phase, as on the FPGA.

## Bring-up order (what to check, in order)

1. **API names.** `Chip.__init__`, `set_clock`, `reset`, `drive`, `uo`, `taken`, `rx_valid` are
   the only firmware-specific spots. Confirm `DemoBoard.get()`, the `tt.shuttle.<design>.enable()`
   name, `tt.ui_in` / `tt.uo_out` / `tt.uio_in` / `tt.uio_out` / `tt.uio_oe_pico`,
   `tt.clock_project_PWM`, and `tt.reset_project` against your firmware version; adjust in `Chip`.
2. **Host protocol.** `ws2812_demo()` with the clock at 8 MHz. If the panel shows *coherent*
   colour (even one correct pixel), the load/exec/tx path works.
3. **WS2812 timing.** The frame is streamed in software, one `tx()` per byte. The RP2040 is far
   faster than the chip's 10 µs/byte, so the FIFO shouldn't underrun — but a MicroPython GC pause
   mid-frame could tear a frame (that's why `show()` calls `gc.collect()` first). If you see
   tearing, the robust fix is to stream the frame from an **RP2040 PIO** program instead of
   software `tx()`; that's the natural next iteration.
4. **I2C/OLED.** Tolerant of clock speed; runs at 1.2 MHz here (100 kHz bus).

## What's reused vs. new

- **Reused unchanged:** the PIO programs (baked in as `WS2812`/`I2C` word lists), the I2C/OLED
  logic (`tools/ssd1306.py`), the WS2812 `Matrix`/animation logic.
- **New:** `Chip` (the `tt`-API wrapper) and the free-running-clock host in `Host` (a port of
  `tools/piolite_host.PinHost`, which the cocotb sim already drives the chip with).

This is FPGA/ASIC bring-up tooling; nothing here is part of the chip.
