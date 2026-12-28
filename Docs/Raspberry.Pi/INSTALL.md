# Update the Pi receiver

[First installation](SETUP_CHECKLIST.md) · [Check a running Pi](#check-service-health) ·
[Change settings](#check-and-adjust-configuration) · [Deployment reference](DEPLOYMENT.md)

Run the steps on the Pi in one terminal. Stop if a command fails or the
plan changes. Use the [separate diagnostics procedure](REBOOT_DIAGNOSTICS.md)
for the host monitor and clock-save job.

## Get committed source through Git

- [ ] Open the checkout. Confirm `git status` shows a clean `main` branch.

```sh
cd "$HOME/Arduino.Nano.Every.TickTock"
git status --short --branch
```

- [ ] Pull the merged changes. Confirm the displayed commit is the one you want.

```sh
git pull --ff-only
git log -1 --oneline
```

## Prepare without interrupting capture

- [ ] Check the installer and build the release. Keep recording.

```sh
revision=$(git rev-parse HEAD)
bash Raspberry.Pi/deploy/install.sh --check
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --prepare-only
```

- [ ] Copy the **Prepared release** ID. If the live settings change before
      activation, prepare again and use the new ID.

## Select a component deployment

- [ ] Replace `RELEASE_ID` with the ID you copied. Read the live plan.

```sh
release=RELEASE_ID
sudo python3 Raspberry.Pi/deploy/deploy-components.py \
  --release "$release" --revision "$revision" --plan
```

- [ ] Check `route`, `actions`, `restart_services` and `protected_services`.
      For `none`, you're done.
- [ ] Before either activation, record the installed revisions and uptimes in
      **Health → Pi services**. Save the following output for comparison.

```sh
systemctl show pendulum-raw pendulum-sensors pendulum-motion \
  -p Id -p MainPID -p InvocationID
```

For `full`, review `full_reasons` and skip to [full activation](#activate-the-full-application).
For a selective route, continue below.

<a id="update-web-readers-without-interrupting-capture"></a>
<a id="update-logbook-web-and-analysis-without-interrupting-capture"></a>

## Activate selected services

- [ ] Confirm the [planned interruptions](SERVICES.md#how-to-check-a-proposed-release)
      are acceptable. Selecting a route that replaces `sensors` or `motion`
      authorises a gap in that stream.
- [ ] Check `backup_status.status` is `ready`. If a receipt is required,
      follow [backup rules](DEPLOYMENT.md#backup-rules) and rerun the plan.
      If you have no backup station, [review the full update option](DEPLOYMENT.md#without-a-backup-station)
      before continuing. It can restart more services.
- [ ] Replace `ROUTE` and `PLAN_ID` with the exact `route` and `plan_id`.
      Run the check first.

```sh
route=ROUTE
plan=PLAN_ID
sudo python3 Raspberry.Pi/deploy/deploy-components.py --release "$release" \
  --revision "$revision" --route "$route" --expect-plan "$plan" --check
```

- [ ] If the check succeeds, activate. Then skip to [verify what is installed](#verify-what-is-installed).

```sh
sudo python3 Raspberry.Pi/deploy/deploy-components.py --release "$release" \
  --revision "$revision" --route "$route" --expect-plan "$plan" --activate
```

<a id="verify-recovery-then-activate-the-full-application"></a>

## Activate the full application

- [ ] On a full plan, check **all three** [recorder decisions](SERVICES.md#how-to-check-a-proposed-release).
      Schedule any interruption. Append only the flags for approved gaps.

| Plan field               | Action requiring approval | Flag                    |
| ------------------------ | ------------------------- | ----------------------- |
| `capture_mode`           | `handover` or `restart`   | `--allow-capture-gap`   |
| `recorder_modes.sensors` | `restart`                 | `--allow-sensors-gap`   |
| `recorder_modes.motion`  | `restart`                 | `--allow-motion-gap`    |

- [ ] Choose **one** command below. The backup choice applies to this
      activation only. Each recorder still needs its own gap approval.

**Without a backup station**, use the one-time waiver.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" \
  --activate "$release" --skip-recovery-backup
```

**With a [verified full backup](BACKUP.md)**, use the receipt. The snapshot
and verification must both be less than an hour old.

```sh
sudo bash Raspberry.Pi/deploy/install.sh --revision "$revision" --activate "$release"
```

- [ ] Wait for **Installed release**. Storage can take up to 15 minutes to
      finish its current pass. Motion checks can wait for a minute to close.

## Verify what is installed

- [ ] In **Health → Pi services**, select **Refresh**. Check **Recent deployments**
      for the outcome. Compare each updated service’s **Installed revision**
      with the first 12 characters of `$revision`. Preserved recorders
      can show earlier commits.
- [ ] After a full update, confirm the shared revision matches `$revision`
      and the environment path ends in `$release/venv`.

```sh
cat /opt/pendulum/source-revision.txt
readlink -f /opt/pendulum/venv
```

- [ ] Repeat the `systemctl show` check above. Preserved recorders should
      have the same PID and invocation ID. Record any gaps.
- [ ] [Check each enabled recording](SETUP_CHECKLIST.md#5-check-the-recording).
      Confirm consecutive PPS and swing sequences across the update.
      Investigate any unexpected gaps before proceeding.

## Check service health

- [ ] Open [Health → Pi services](SERVICES.md#pi-service-health). Check
      **Last successful operation** and **Backlog** for the affected stream.
- [ ] For missing Nano data, check the USB path and recent messages.

```sh
ls -1 /dev/serial/by-id/*
sudo journalctl -u pendulum-raw -u pendulum-acquire -n 50 --no-pager
```

- [ ] If receipts accumulate, run `df -h /var/lib/pendulum` and check
      [storage limits](STORAGE.md#background-maintenance-and-failure-policy).
      If sensors or motion stall, check [both I²C buses](I2C_RECOVERY.md#monitor-both-buses).
      Review [restart effects](SERVICES.md#what-a-restart-interrupts) before intervening.

## Check and adjust configuration

- [ ] For [live settings](CONFIGURATION.md), use **Configuration** and the
      [administrator token](CONFIGURATION.md#administrator-token-and-network-access).
- [ ] Set **Target full period** under **Period & timing** if you want gain/loss
      against a reference period. For optical speed and estimated angle, enter
      the station's measurements under [Optical geometry](CONFIGURATION.md#display-and-derived-history).
- [ ] For other settings, edit and validate the installed file. For a new
      Nano port, set `serial_port` to the observed USB path and keep
      `baudrate` at `115200`.

```sh
sudoedit /var/lib/pendulum/config.json
sudo -u pendulum /opt/pendulum/venv/bin/python -m pendulum_pi check-config \
  --config /var/lib/pendulum/config.json
```

- [ ] After validation, apply the [relevant service change](CONFIGURATION.md#loading-validation-and-application).
      A USB change requires `sudo systemctl restart pendulum-raw` and can
      interrupt Nano recording. Recheck the files afterwards.

## Shut down the Pi

- [ ] Schedule a gap in all three streams. Stop Nano input and enrichment,
      then wait for shutdown to finish before removing power.

```sh
sudo systemctl stop pendulum-raw pendulum-acquire
sudo poweroff
```

<a id="administrator-token-and-network-access"></a>

[Administrator token and network access](CONFIGURATION.md#administrator-token-and-network-access) ·
[Release checks and rollback](DEPLOYMENT.md#release-provenance-and-rollback)
