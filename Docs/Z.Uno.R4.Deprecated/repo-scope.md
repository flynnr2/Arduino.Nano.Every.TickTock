# Uno Receiver Scope

> Deprecated Uno R4 reference. New receiver development targets
> [Raspberry.Pi](../../Raspberry.Pi/README.md).

## Included in this repository

- UNO R4 WiFi firmware (`Uno.R4.Deprecated/`)
- Nano Every capture firmware (`Nano.Every/`)
- Raspberry Pi receiver (`Raspberry.Pi/`)
- Offline analysis, shared protocol documentation and component tests

## Source archive

The Uno receiver was imported from `Arduino.Pendulum.Timer.Display`. Earlier
history remains there; maintained system development now belongs in this
repository. See [import provenance](IMPORT.md).

## Integration model

The Uno consumes Nano protocol v3 with `CFG`, `SCH`, `CSW`, `CPS` and `STS`
records. See the [Uno capture contract](protocol-and-csv.md). Keep the Nano
and Uno `PendulumProtocol.h` copies byte-for-byte identical.
