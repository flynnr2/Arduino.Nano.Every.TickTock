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
- [ ] Clone the project. If you already have a clean checkout of `main`, skip the clone.

```sh
git clone https://github.com/flynnr2/Arduino.Nano.Every.TickTock.git \
  "$HOME/Arduino.Nano.Every.TickTock"
cd "$HOME/Arduino.Nano.Every.TickTock"
git pull --ff-only
git log -1 --oneline
```

- [ ] Confirm the merged revision you want to install. Check the installer and
      install its prerequisites.

```sh
bash Raspberry.Pi/deploy/install.sh --check
sudo bash Raspberry.Pi/deploy/install.sh --install-prerequisites
```

## 3. Check the hardware and prepare the release

- [ ] If fitting sensors or an OLED, power down the Pi before
      [wiring the peripherals](WIRING.md#environmental-sensors-and-oled).
      After startup, check `ls -l /dev/i2c-1`. If the device is missing,
      [enable I²C](WIRING.md#raspberry-pi-os-configuration).
- [ ] Keep the Pi on network time, or [set up GPS/PPS for Pi time](TIMEKEEPING.md#fresh-host-os-commissioning)
      **before activation**. The setup helper refuses running or enabled
      receiver services. The Nano’s PPS input works independently.
- [ ] After any reboot, reconnect to the Pi. Run the following in one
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
- [ ] Set only the options for unfitted peripherals to `false`: `sensors_enabled`
      for environmental sensors, `oled_enabled` for the display and
      `motion_enabled` for the [SEN0405 accelerometer](MOTION_LOGGER.md).
- [ ] Save and close the editor. Check the output shows the right `serial_port`.

```sh
sudo "/opt/pendulum/releases/$release/venv/bin/python" -I -m pendulum_pi check-config \
  --config "/opt/pendulum/releases/$release/config.json"
```

- [ ] Start the receiver. This first-install command skips the optional
      backup check for this activation only. If you already have a fresh
      [full backup receipt](BACKUP.md), omit `--skip-recovery-backup`. Wait
      for **Installed release**.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" \
  --activate "$release" --skip-recovery-backup
```

## 5. Check the recording

- [ ] For a new install, check the revision starts with the commit ID from
      step 2. Confirm all three services report `active`.

```sh
cat /opt/pendulum/source-revision.txt
systemctl is-active pendulum-raw pendulum-acquire pendulum-web
hostname -I
```

- [ ] On the same trusted network, open `http://PI_ADDRESS:8080/` using the
      Pi’s address from `hostname -I`.
- [ ] Under **Health → Capture & recording status**, look for **Recording**
      and **Recent captures**.
- [ ] Under **Data & storage → Recorded files**, open the current session
      and its latest segment. With PPS present and the pendulum swinging,
      click **Refresh** after several periods. Check that **Timing reference
      pulses** (`PCPS.CSV`) and **Pendulum periods** (`PCSW.CSV`) grow.
- [ ] For a new install, check the fitted sensors and display in **Health → Pi
      services**. Confirm [motion samples](MOTION_LOGGER.md#continuous-recordings)
      if enabled.

If a check fails, see [service health](INSTALL.md#check-service-health) or
[change the installed USB port](INSTALL.md#check-and-adjust-configuration).
For a full hardware test, use the [acceptance checklist](HARDWARE_TESTS.md).
