# piolite on a Digilent Cmod A7

This folder runs the exact top module that goes on the chip (`tt_um_ducttaperobotics_piolite`) on an FPGA,
with a small serial bridge so a PC can act as the host. Nothing here is part of the chip.

**Status: simulated, not yet run on a board.** `fpga/sim` runs the PC driver against the
bridge and chip in simulation, and the design elaborates for the Artix-7 with Yosys. The
Vivado build and the real board are untested.

## Wiring

| Board | Signal |
|---|---|
| USB cable | Power, programming, and the serial port to the PC |
| DIP pin 1 (`pio1`) | PIN0: UART TX or RX, SPI data, I2C SDA |
| DIP pin 2 (`pio2`) | PIN1: WS2812 data, SPI clock, I2C SCL |
| LED1 / LED2 | Follow PIN0 / PIN1 |
| BTN0 | Reset |

The pins are 3.3 V. I2C needs external pull-up resistors. WS2812 strips powered from 5 V
often accept a 3.3 V data signal, but a level shifter is the reliable way.

## Build and load

```
vivado -mode batch -source fpga/build.tcl                            # Cmod A7-35T
vivado -mode batch -source fpga/build.tcl -tclargs xc7a15tcpg236-1   # Cmod A7-15T
```

This writes `fpga/build/piolite_cmod_a7.bit`. Load it with the Vivado Hardware Manager.

## Run a program

```
pip install pyserial
python3 fpga/fpga_host.py --port COM5 programs/blink.asm --clock 16 --watch 5
python3 fpga/fpga_host.py --port COM5 programs/uart_tx.asm --clock 921600 --text Hello
python3 fpga/fpga_host.py --port COM5 programs/ws2812.asm --clock 8000000 --tx 0x20 0x00 0x00
```

Use your board's serial port in place of `COM5` (on Linux it is usually the second
`/dev/ttyUSB` device the board creates). `--clock` is the chip clock in Hz: the bridge
divides 24 MHz by a whole number, so the nearest available frequency is used and printed.
With `--clock 16` the blink program toggles LED2 once a second.

Receiving through the bridge is slow, because the PC polls over the serial port. Leave
gaps between bytes when trying `uart_rx.asm`.

## I2C

Wire the device's SDA to DIP pin 1, SCL to DIP pin 2, and its ground to the board's ground.
Use a 3.3 V device. The chip clock is 12 times the bus rate, so 1200000 gives 100 kHz.

```
python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-scan
python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-scan 0x38 0x40
python3 fpga/fpga_host.py --port /dev/ttyUSB1 programs/i2c.asm --clock 1200000 --i2c-write 0x3c 0x00 0x12
python3 fpga/fpga_host.py --port COM5 programs/i2c.asm --clock 1200000 --i2c-write 0x50 0x00 --i2c-read 0x50 4
```

- `--i2c-scan` lists the addresses that answer. Give two numbers to scan only that range.
- `--i2c-write ADDRESS BYTES...` writes the bytes to the device.
- `--i2c-read ADDRESS COUNT` reads bytes. After `--i2c-write` in the same command it uses a
repeated START, which is how a register is read: write its number, then read.

The FPGA's own pull-ups are weak. If the device's board has no pull-up resistors, add
4.7 kilohms from each line to 3.3 V, or slow the bus down (`--clock 120000` is 10 kHz).
Devices that stretch the clock (hold SCL low to make the master wait) are not supported.

## Simulate the harness

```
cd fpga/sim && make -B
```

## Bridge commands

See the header of `piolite_bridge.v`.
