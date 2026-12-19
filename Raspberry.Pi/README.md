# Raspberry Pi receiver

The Raspberry Pi Zero 2 W receives timestamped PPS and pendulum records from
the Nano Every over USB serial at 115200 baud. It records measurements with
environmental readings, drives the OLED, and serves the Observatory dashboard.
Software checks cover synthetic input and serial replay. Physical Pi and
peripheral acceptance remains to be completed.

See the [Raspberry Pi documentation index](../Docs/Raspberry.Pi/README.md) for
setup, recording formats, dashboard metrics, and troubleshooting.

## Try it on the Mac without hardware

- Python 3.11 or newer with `venv` and `pip`, and the repository checkout.
- The install command adds `pendulum-pi` with `pyserial`, Flask and Waitress.
- A web browser and an available local port 8080 for the default demo URL.

From the repository root, create the environment and start synthetic acquisition.

```sh
python3 -m venv Raspberry.Pi/.venv
Raspberry.Pi/.venv/bin/python -m pip install -e ./Raspberry.Pi
Raspberry.Pi/.venv/bin/python -m pendulum_pi init --config .cache/pi-demo/config.json
Raspberry.Pi/.venv/bin/python -m pendulum_pi demo --config .cache/pi-demo/config.json
```

In a second terminal, run the web service from the repository root.

```sh
Raspberry.Pi/.venv/bin/python -m pendulum_pi web --config .cache/pi-demo/config.json
```

In a third terminal, run the analysis worker from the repository root.

```sh
Raspberry.Pi/.venv/bin/python -m pendulum_pi analyze --config .cache/pi-demo/config.json
```

Open [the local dashboard](http://127.0.0.1:8080/). Demo mode records synthetic PPS,
period, and environmental measurements under `.cache/pi-demo/data/`. Stop each
process with Ctrl+C when finished.

To try serial replay, stop demo acquisition and run this command from the
repository root.

```sh
Raspberry.Pi/.venv/bin/python -m pendulum_pi replay \
  --config .cache/pi-demo/config.json \
  --input tests/fixtures/nano_capture/valid_canonical_serial.txt \
  --pace 0.01
```

Replay reads captured Nano serial bytes, including metadata. The pace is the
delay per line. Add `--loop` for a continuous exercise.

## Install on the Pi

Follow the [OS Lite setup checklist](../Docs/Raspberry.Pi/SETUP_CHECKLIST.md) and
[wiring schedule](../Docs/Raspberry.Pi/WIRING.md). Configure acquisition for the
Nano's observed USB serial device and reserve the GPIO UART for GPS.
[GPS/PPS timekeeping](../Docs/Raspberry.Pi/TIMEKEEPING.md) has separate OS
commissioning steps.

Establish and verify an [off-device recovery backup](../Docs/Raspberry.Pi/BACKUP.md)
before updating an existing installation. Pull the merged revision on the Pi.
Run the preflight and prepare the reviewed commit from the repository root.

```sh
bash Raspberry.Pi/deploy/install.sh --check
sudo bash Raspberry.Pi/deploy/install.sh --revision REVIEWED_COMMIT --prepare-only
```

Follow the [installation guide](../Docs/Raspberry.Pi/INSTALL.md) to activate the
prepared release and verify the installed revision separately from the checkout.
Use the [hardware acceptance checks](../Docs/Raspberry.Pi/HARDWARE_TESTS.md) to
verify the physical setup. The installed dashboard listens on port 8080 on the
local network.

## Configuration and development

- [Configuration settings, validation, and reload rules](../Docs/Raspberry.Pi/CONFIGURATION.md)
- [HTTP access and Nano commands](../Docs/Raspberry.Pi/HTTP_API.md)
- [Development environments and tests](../Docs/Development/Development_and_Validation.md)
