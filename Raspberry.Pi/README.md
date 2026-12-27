# Raspberry Pi receiver

## Install on the Pi

- [First recording checklist](../Docs/Raspberry.Pi/SETUP_CHECKLIST.md) for a working Pi Zero 2 W and Nano Every
- [Updates, settings and troubleshooting](../Docs/Raspberry.Pi/INSTALL.md) for an installed receiver
- [All Pi guides](../Docs/Raspberry.Pi/README.md) for wiring, hardware checks and operation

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

## Configuration and development

- [Configuration settings, validation, and reload rules](../Docs/Raspberry.Pi/CONFIGURATION.md)
- [HTTP access and Nano commands](../Docs/Raspberry.Pi/HTTP_API.md)
- [Development environments and tests](../Docs/Development/Development_and_Validation.md)
