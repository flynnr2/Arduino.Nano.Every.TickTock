#!/usr/bin/env python3
"""Run the same complete Nano checks locally and in CI; never upload firmware."""
from pathlib import Path
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from build_nano import FQBN
from nano_build_options import DEFAULT_GNSS_TARGET, GNSS_TARGETS


# Check both latency modes on each target and RMC statistics on every receiver.
BUILDS = [
    (target, profile)
    for profile in ("production", "every-event")
    for target in GNSS_TARGETS
] + [
    (target, "gnss-stats") for target in GNSS_TARGETS if target != "pps-only"
] + [
    (DEFAULT_GNSS_TARGET, profile) for profile in ("capture-only", "spike-only")
]


def main():
    output = ROOT / "build/validation"
    output.mkdir(parents=True, exist_ok=True)
    checker = "tools/capture_reconstruction/check_reconstruction.py"
    subprocess.run([sys.executable, checker, "--host-only"], cwd=ROOT, check=True)
    # Resolve the selected board core rather than guessing an Arduino home path.
    probe = subprocess.check_output([
        "arduino-cli", "compile", "--fqbn", FQBN, "--show-properties=expanded",
        str(ROOT / "Nano.Every")], cwd=ROOT, text=True)
    properties = dict(line.split("=", 1) for line in probe.splitlines() if "=" in line)
    env = dict(os.environ, PENDULUM_AVR_CORE=properties["build.core.path"],
               PENDULUM_REQUIRE_AVR_CORE="true")
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-ra",
                    "tests/test_uart_diagnostics.py::test_uart_diagnostics_core"],
                   cwd=ROOT, env=env, check=True)
    failed = False
    for target, profile in BUILDS:
        label = f"{target}-{profile}"
        build = ROOT / "build/nano-every" / label
        commands = ([sys.executable, "tools/build_nano.py", "--gnss-target", target,
                     "--profile", profile, "--build-path", str(build)],
                    [sys.executable, checker, "--linked-only", "--build-dir", str(build)])
        with (output / (label + ".txt")).open("w") as log:
            for command in commands:
                print("+ " + " ".join(command), flush=True)
                result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True)
                print(result.stdout, end="", flush=True)
                log.write(result.stdout)
                if result.returncode:
                    failed = True
                    break
    return int(failed)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Nano validation failed: {exc}")
