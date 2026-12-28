# Record your first pendulum run on a Pi

Start with a working Raspberry Pi Zero 2 W, Raspberry Pi OS Lite, internet
access, `sudo` and a [Nano already capturing over USB](../Nano.Every/Nano_Every_Quick_Start.md).
Run the commands on the Pi. If a command fails, resolve it before continuing.

**Receiver already installed?** Go straight to [check the recording](#5-check-the-recording)
or [update the receiver](INSTALL.md). Use steps 1–4 for a first installation only.

## 1. Connect the Nano

- [ ] Close any serial monitor. Connect the Nano through an OTG host adapter
      and data cable to the Pi’s **USB** port. Use **PWR IN** for Pi power.
- [ ] Find the Nano and copy its full path, including `/dev/serial/by-id/`.

```sh
ls -1 /dev/serial/by-id/*
```

If the Nano is missing, check the [USB connection](WIRING.md#usb-between-nano-every-and-pi)
before continuing. The GPIO port `/dev/serial0` is reserved for GPS.

## 2. Get the software

- [ ] Check `python3 --version` shows 3.11 or newer. Install Git if needed
      with `sudo apt update` followed by `sudo apt install git`.
- [ ] Clone the project if you don’t already have a clean checkout of `main`.

```sh
git clone https://github.com/flynnr2/Arduino.Nano.Every.TickTock.git \
  "$HOME/Arduino.Nano.Every.TickTock"
```

- [ ] Pull the merged revision and confirm the commit ID.

```sh
cd "$HOME/Arduino.Nano.Every.TickTock"
git pull --ff-only
git status --short --branch
git log -1 --oneline
```

- [ ] Confirm the checkout is clean and on `main`. Check the installer and
      install prerequisites.

```sh
bash Raspberry.Pi/deploy/install.sh --check
sudo bash Raspberry.Pi/deploy/install.sh --install-prerequisites
```

## 3. Check the hardware and prepare the release

- [ ] [Enable I²C-1](WIRING.md#raspberry-pi-os-configuration) if fitting
      environmental sensors, motion or an OLED. A receiver with all three
      disabled can leave I²C-1 off.
- [ ] Power down before [wiring optional peripherals](WIRING.md#environmental-sensors-and-oled).
      Sensors and OLED use I²C-1. The [motion logger](MOTION_LOGGER.md) can
      share I²C-1 or use dedicated I²C-0. If fitting peripherals, verify
      `/dev/i2c-1` after reboot. For dedicated motion, verify `/dev/i2c-0` as well.
- [ ] Keep the Pi on network time, or [set up GPS/PPS for Pi time](TIMEKEEPING.md#fresh-host-os-commissioning)
      **before activation**. The setup helper refuses running or enabled
      receiver services. The Nano’s PPS input works independently.
- [ ] After any reboot, reconnect to the Pi and run `sudo -v`. Use the same
      terminal through step 4. Copy the **Prepared release** ID.

```sh
cd "$HOME/Arduino.Nano.Every.TickTock"
revision=$(git rev-parse HEAD)
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --prepare-only
```

## 4. Set the USB port and start recording

- [ ] Use the commands below in place of the installer’s suggested activation
      command. Replace `RELEASE_ID` with the ID you copied.

```sh
release=RELEASE_ID
sudoedit "/opt/pendulum/releases/$release/config.json"
```

- [ ] The settings are on one line. Find `/dev/serial0` and replace it with
      the Nano path from step 1.
      Keep the quotes around the path and leave `baudrate` at `115200`.
- [ ] Set `sensors_enabled`, `oled_enabled` or `motion_enabled` to `false`
      for any devices you left out. For motion, set `motion_bus` to `1`
      on the shared bus or `0` on the dedicated bus. With all three flags
      `false`, activation leaves I²C recovery disabled.
- [ ] Save and close the editor. In the output below, check that `serial_port`
      shows the Nano's USB path, `baudrate` is `115200`, `logging_enabled` is
      `true` and the three peripheral flags match what is fitted.

```sh
sudo "/opt/pendulum/releases/$release/venv/bin/python" -I -m pendulum_pi check-config \
  --config "/opt/pendulum/releases/$release/config.json"
```

- [ ] Start the receiver and wait for **Installed release**. This skips
      the backup check once. No backup station is needed.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" \
  --activate "$release" --skip-recovery-backup
```

## 5. Check the recording

- [ ] Confirm that each core service shows `ActiveState=active` and
      `UnitFileState=enabled`. For a new install, the installed revision and
      Git checkout should show the same full commit ID. Both release paths
      should point into the prepared release from step 3.

```sh
cat /opt/pendulum/source-revision.txt
git -C "$HOME/Arduino.Nano.Every.TickTock" rev-parse HEAD
readlink -f /opt/pendulum/venv /opt/pendulum/raw-venv
systemctl show -p Id -p ActiveState -p UnitFileState \
  pendulum-raw pendulum-acquire pendulum-analyze \
  pendulum-web pendulum-storage
hostname -I
```

- [ ] For a new install, check that `pendulum-sensors`, `pendulum-motion`
      and `pendulum-oled` are active and enabled when fitted, and inactive and
      disabled when omitted. Use `systemctl show` with the same fields as above.
      Check `pendulum-i2c-recovery` too. It should be active and enabled if any
      of those workers is enabled, and inactive and disabled otherwise.
- [ ] On the same trusted network, open `http://PI_ADDRESS:8080/` using the
      Pi’s address from `hostname -I`.
- [ ] Under **Health → Capture & recording status**, look for **Recording**
      and **Recent captures**.
- [ ] Under **Data & storage → Recorded files**, open the current session
      and its latest segment. Check that **Raw serial evidence** (`RAW.jsonl`)
      grows. With PPS present and the pendulum swinging, click **Refresh**
      after several periods and check that **Timing reference pulses**
      (`PCPS.CSV`) and **Pendulum periods** (`PCSW.CSV`) grow.
- [ ] In [Health → Pi services](SERVICES.md#pi-service-health), select **Refresh**.
      Check that enrichment's last successful operation advances and its backlog
      stays small across refreshes. A few pending receipts between commits are normal.
- [ ] Under **Acquisition health**, open **Capture, storage and transport
      details** and check for new drops.
- [ ] For fitted devices, check fresh temperature, humidity and pressure,
      an updating OLED and the next completed [motion minute](MOTION_LOGGER.md#continuous-recordings).

If a check fails, see [service health](INSTALL.md#check-service-health) or
[change the installed USB port](INSTALL.md#check-and-adjust-configuration).
For a full hardware test, use the [acceptance checklist](HARDWARE_TESTS.md).
