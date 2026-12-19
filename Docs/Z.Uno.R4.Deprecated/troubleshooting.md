# Troubleshooting

> Deprecated Uno R4 reference. New receiver development targets
> [Raspberry.Pi](../../Raspberry.Pi/README.md).

## Common checks

- See the [Nano command guide](../Development/Command_Interface_Contract.md).
- Inspect the Uno OLED, LED matrix and SD logs for capture health. Use `/uno`
  for logging and OLED half-lives. See the [registered HTTP routes](http-api.md).
- If sensor values are missing, check [I²C wiring and libraries](hardware-and-wiring.md).
- If no logs appear, verify SD card format (FAT32), media health, and insertion timing.

## Build and integration notes

- Keep buffer sizes as powers of two where applicable.
- If changing Nano pins/timers, update matching EVSYS/TCB configuration in Nano firmware.
- Keep shared protocol definitions synchronized between Nano firmware and `Uno.R4.Deprecated/src/PendulumProtocol.h`.
