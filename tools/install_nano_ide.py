#!/usr/bin/env python3
"""Install the Pendulum Nano Every board in an explicit Arduino sketchbook."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from nano_build_options import (
    COMPILE_FLAGS, DEFAULT_GNSS_TARGET, F_CPU, GNSS_TARGETS, LINK_FLAGS, build_defines,
)
from nano_core_overlay import CORE_VERSION, prepare_core


ROOT = Path(__file__).resolve().parents[1]
STOCK_FQBN = "arduino:megaavr:nona4809:mode=off"
FQBN = "pendulum:megaavr:nanoevery"
PLATFORM = Path("hardware/pendulum/megaavr")
MARKER = "pendulum-nano-ide.json"
OWNER = "arduino-pendulum-timer/nano-ide"
TOOL_PATHS = ("compiler.path", "tools.avrdude.path", "tools.arduino_ota.cmd",
              "tools.avrdude.network_cmd")


def stock_properties(config_file: Path | None) -> dict[str, str]:
    """Resolve the official stock board's installed core and toolchain."""
    command = ["arduino-cli"]
    if config_file is not None:
        command += ["--config-file", str(config_file)]
    with tempfile.TemporaryDirectory(prefix="pendulum-nano-discover-") as build_dir:
        result = subprocess.run(
            command + ["compile", "--fqbn", STOCK_FQBN, "--build-path", build_dir,
                       "--show-properties=expanded", str(ROOT / "Nano.Every")],
            capture_output=True, text=True, check=False,
        )
    if result.returncode:
        raise ValueError(f"Install Arduino megaAVR Boards {CORE_VERSION} first. {result.stderr.strip()}")
    props = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    platform = Path(props.get("runtime.platform.path", ""))
    if platform.name != CORE_VERSION or platform.parent.name != "megaavr":
        raise ValueError(f"Expected Arduino megaAVR Boards {CORE_VERSION}, got {platform}")
    for name in ("build.core.path", "build.variant.path", *TOOL_PATHS):
        value = props.get(name, "")
        if not value or any(char in value for char in '"{}\r\n') or not Path(value).exists():
            raise ValueError(f"Cannot resolve installed Arduino property {name}: {value!r}")
    return props


def render_boards(stock: str) -> str:
    fields = {}
    for line in stock.splitlines():
        key, separator, value = line.partition("=")
        if separator and key.startswith("nona4809.") and not key.startswith("nona4809.menu."):
            fields[key.removeprefix("nona4809.")] = value
    if fields.get("build.mcu") != "atmega4809" or fields.get("build.variant") != "nona4809":
        raise ValueError("Could not find the Nano Every in the official boards.txt")
    fields["name"] = "Pendulum Nano Every"
    fields["build.f_cpu"] = F_CPU
    fields["build.328emulation"] = ""
    fields["upload_port.1.board"] = "nanoevery"
    rows = ["# Generated from the official Arduino Nano Every board.",
            "menu.gnss=GNSS receiver"]
    rows.extend(f"nanoevery.{key}={value}" for key, value in fields.items())
    for target in (DEFAULT_GNSS_TARGET, *(key for key in GNSS_TARGETS if key != DEFAULT_GNSS_TARGET)):
        number, label = GNSS_TARGETS[target]
        option = f"nanoevery.menu.gnss.{target}"
        rows.extend((f"{option}={label}", f"{option}.build.gnss_target={number}"))
    return "\n".join(rows) + "\n"


def render_platform_options(props: dict[str, str]) -> str:
    flags = f"{COMPILE_FLAGS} {build_defines()} -DGNSS_TARGET={{build.gnss_target}}"
    rows = ["# Generated for the installed and pinned Arduino megaAVR toolchain.",
            "name=Pendulum Nano Every Boards",
            f"compiler.c.extra_flags={flags}",
            f"compiler.cpp.extra_flags={flags}",
            f"compiler.c.elf.extra_flags={LINK_FLAGS}"]
    rows.extend(f"{key}={props[key]}" for key in TOOL_PATHS if key != "tools.avrdude.path")
    # On a manual platform CLI can assign the latest global avrdude to
    # {path}. Bind the actual uploader and config to the stock board's tools.
    avrdude = Path(props["tools.avrdude.path"]).as_posix()
    rows.extend((f"tools.avrdude.cmd.path={avrdude}/bin/avrdude",
                 f"tools.avrdude.config.path={avrdude}/etc/avrdude.conf"))
    return "\n".join(rows) + "\n"


def check_destination(destination: Path, replace: bool) -> None:
    if not destination.exists() and not destination.is_symlink():
        return
    if not replace:
        raise ValueError(f"{destination} already exists. Use --replace to replace an owned installation.")
    try:
        marker = destination / MARKER
        if destination.is_symlink() or marker.is_symlink() or not destination.is_dir():
            raise ValueError("Unexpected installation path")
        if json.loads(marker.read_text(encoding="utf-8")).get("owner") != OWNER:
            raise ValueError("Unexpected installation owner")
    except (OSError, ValueError, AttributeError) as error:
        raise ValueError(f"Refusing to replace an unowned installation at {destination}") from error


def install(sketchbook: Path, props: dict[str, str], *, replace: bool, dry_run: bool) -> dict:
    sketchbook = sketchbook.expanduser().resolve()
    destination = sketchbook / PLATFORM
    if destination.parent.resolve() != destination.parent:
        raise ValueError(f"Refusing to install through a symbolic link at {destination.parent}")
    upstream = Path(props["runtime.platform.path"]).resolve()
    if destination.is_relative_to(upstream) or upstream.is_relative_to(destination):
        raise ValueError("The sketchbook platform must not overlap the official Arduino platform")
    check_destination(destination, replace)
    manifest = {"owner": OWNER, "destination": str(destination), "official_platform": str(upstream),
                "core_version": CORE_VERSION, "fqbn": FQBN, "default_target": DEFAULT_GNSS_TARGET,
                "targets": dict(GNSS_TARGETS), "tools": {key: props[key] for key in TOOL_PATHS}}
    if dry_run:
        return manifest

    destination.parent.mkdir(parents=True, exist_ok=True)
    # Keep the current board intact until the new configuration is complete.
    with tempfile.TemporaryDirectory(prefix=".pendulum-nano-", dir=destination.parent) as temporary:
        stage = Path(temporary) / "new"
        stage.mkdir()
        for filename in ("platform.txt", "programmers.txt"):
            shutil.copy2(upstream / filename, stage / filename)
        for folder in ("bootloaders", "fuses", "libraries"):
            shutil.copytree(upstream / folder, stage / folder)
        shutil.copytree(Path(props["build.variant.path"]), stage / "variants/nona4809")
        manifest["overlay"] = prepare_core(Path(props["build.core.path"]), stage / "cores/arduino")
        board = render_boards((upstream / "boards.txt").read_text(encoding="utf-8"))
        (stage / "boards.txt").write_text(board, encoding="utf-8")
        (stage / "platform.local.txt").write_text(render_platform_options(props), encoding="utf-8")
        check_destination(destination, replace)
        old = None
        if destination.exists():
            backup = Path(tempfile.mkdtemp(prefix=".pendulum-nano-backup-", dir=sketchbook))
            old = backup / destination.name
            manifest["previous_installation"] = str(old)
        (stage / MARKER).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        if old is not None:
            destination.rename(old)
        try:
            stage.rename(destination)
        except BaseException:
            if old is not None:
                old.rename(destination)
                old.parent.rmdir()
            raise
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sketchbook", type=Path, required=True, help="Arduino IDE sketchbook directory")
    parser.add_argument("--config-file", type=Path, help="Use this arduino-cli configuration to find the official core")
    parser.add_argument("--dry-run", action="store_true", help="Show the install plan without changing the sketchbook")
    parser.add_argument("--replace", action="store_true", help="Replace an installation created by this tool")
    args = parser.parse_args(argv)
    try:
        manifest = install(args.sketchbook, stock_properties(args.config_file), replace=args.replace,
                           dry_run=args.dry_run)
    except (OSError, ValueError) as error:
        print(f"Nano IDE: {error}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
