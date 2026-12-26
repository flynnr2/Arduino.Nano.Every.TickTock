# Raspberry Pi receiver documentation

The Pi records the Nano USB stream and serves the dashboard. You can try it with
synthetic data before connecting hardware.
[Receiver quick start](../../Raspberry.Pi/README.md) ·
[Project documentation](../README.md)

## Setup and commissioning

1. Prepare Raspberry Pi OS Lite on a Zero 2 W. [OS checklist](SETUP_CHECKLIST.md)
2. Choose breadboard or A.11 Carrier wiring and build the matching Nano firmware.
   [Pi wiring](WIRING.md) · [Nano setup](../Nano.Every/README.md)
3. Install the prerequisites, prepare and activate the application, and select
   the Nano’s USB device. [Installation and rollback](INSTALL.md)
4. Commission gpsd and chrony if using GNSS for Pi time. [Timekeeping](TIMEKEEPING.md)
5. Verify capture, peripherals and recording. [Hardware acceptance](HARDWARE_TESTS.md)

## Operation and troubleshooting

- [Pi service map, release behaviour and restart impact](SERVICES.md)
- [Observatory dashboard](OBSERVATORY.md)
- [Operator logbook](LOGBOOK.md)
- [OLED display](OLED.md)
- [Recording storage, archives and downloads](STORAGE.md)
- [Off-device recording backup](BACKUP.md)
- [Optional ThingSpeak clock diary](THINGSPEAK.md)
- [Shared I²C bus recovery](I2C_RECOVERY.md)
- [SEN0405 motion logging](MOTION_LOGGER.md)
- [Reboot diagnostics](REBOOT_DIAGNOSTICS.md)

## Reference

- [Configuration reference](CONFIGURATION.md)
- [HTTP interface](HTTP_API.md)
- [Recording format and recovery](DATA_FORMAT.md)

## Offline analysis

- [Analysis guides](../Analysis/README.md)
- [Offline response analysis](../Analysis/OFFLINE_RESPONSE.md)
- [Offline earthquake analysis](../Analysis/EARTHQUAKES.md)

## Development

- [Capture and saved-result architecture](../Development/Raspberry_Pi_Architecture.md)
- [Bounded overnight capture experiment](../Development/Raspberry_Pi_Diagnostics_Stress.md)
