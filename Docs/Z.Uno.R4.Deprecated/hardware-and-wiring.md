# Hardware and Wiring

> Deprecated Uno R4 reference. New receiver development targets
> [Raspberry.Pi](../../Raspberry.Pi/README.md).

## UNO connections

- Nano UART output -> UNO `Serial1` RX, with a shared ground. Connect UNO `Serial1` TX to the Nano command input for metadata requests and tunables. The shared baud rate is 115200.
- External SPI SD module: chip select on digital pin 10 (`SD_CS_PIN`), plus the board SPI connections, suitable power and ground. The firmware expects a FAT32 card.
- BMP280 and SHT41 (SHT4x driver) on `Wire1`, the Qwiic bus (SDA pin 27, SCL pin 26). The BMP280 uses the library's default address through `bmp.begin()`; there is no firmware address override.
- External SSD1306 OLED on `Wire` (A4/SDA pin 18, A5/SCL pin 19): 128×64, I2C address `0x3D`, no separate reset pin (`OLED_RESET = -1`).
- The built-in 12×8 LED matrix provides a separate status display.

`Wire` runs at 400 kHz and `Wire1` at 100 kHz, both with 10 ms transaction
timeouts. Use the pull-ups and voltage levels for each bus. Qwiic is 3.3 V.
See [I²C recovery](i2c-recovery.md) for bus restoration. Hardware SD card
detection is disabled by default (`SD_CARD_DETECT_PIN = -1`).

## Nano connections

Connect Nano D1/TX1 to Uno `Serial1` RX, Uno `Serial1` TX to Nano D0/RX1,
and share ground. Build the Nano with `-DENABLE_GNSS_CONTROL=0`,
`-DDATA_SERIAL=Serial1` and `-DCMD_SERIAL=Serial1` in its C++ build flags.
Use the default capture diagnostics and every-event tracing for `canonical_pps_v1`.
Check `cps=canonical_pps_v1` in the startup CFG as described in the
[Uno protocol](protocol-and-csv.md).
See the [Nano build procedure](../Development/Development_and_Validation.md#nano-board-build)
and the [Nano hardware guides](../Nano.Every/README.md).
