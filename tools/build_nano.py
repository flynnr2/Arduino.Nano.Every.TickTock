#!/usr/bin/env python3
"""Compile Nano Every firmware with a Git-derived identity; never upload it."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import shutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nano_build_options import (
    BUILD_PROFILES, COMPILE_FLAGS, DEFAULT_GNSS_TARGET, DEFAULT_PPS_UTC_WINDOW, F_CPU,
    GNSS_TARGETS, LINK_FLAGS, PROFILES, build_defines,
)
from nano_core_overlay import CORE_VERSION, prepare_core


ROOT = Path(__file__).resolve().parents[1]
# Pin IDE-equivalent board options: native ATmega4809 registers and 16 MHz.
FQBN = "arduino:megaavr:nona4809:mode=off"
MANIFEST = "nano-build-manifest.json"


def git(root: Path, *args: str) -> str:
    """Fail closed if repository identity cannot be established."""
    try:
        result = subprocess.run(["git", "-C", str(root), *args], check=True,
                                capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise ValueError(f"Cannot establish Git build identity: {detail.strip()}") from exc
    return result.stdout


def validate_build_path(root: Path, build_path: Path) -> None:
    if root == build_path or root.is_relative_to(build_path):
        raise ValueError("Build path must not be the repository or one of its parents")
    if build_path.is_relative_to(root):
        relative = build_path.relative_to(root).as_posix()
        if git(root, "ls-files", "-z", "--", f":(literal){relative}"):
            raise ValueError("Build path must not contain tracked files")
        # Git ignores are also the boundary between disposable build output and
        # untracked source/docs. Require that boundary for in-repository output.
        if not git(root, "check-ignore", "--no-index", "--", relative + "/").strip():
            raise ValueError("An in-repository build path must be Git-ignored")


def build_plan(root: Path, build_path: Path, profile: str,
               pps_utc_window=DEFAULT_PPS_UTC_WINDOW, stack_canary=True,
               buffer_diagnostics=True, gnss_target=DEFAULT_GNSS_TARGET, gps_diags=None) -> dict:
    root, build_path = root.resolve(), build_path.resolve()
    if gnss_target not in GNSS_TARGETS:
        raise ValueError(f"Unknown GNSS target: {gnss_target}")
    if profile not in PROFILES:
        raise ValueError(f"Unknown build profile: {profile}")
    target_id, _ = GNSS_TARGETS[gnss_target]
    options = BUILD_PROFILES[profile]
    if options.rmc_stats and not target_id:
        raise ValueError("The gnss-stats profile requires a GNSS receiver")
    if gps_diags is None:
        gps_diags = options.gnss_diagnostics
    gps_diags = bool(gps_diags and target_id)
    profile_flags = build_defines(profile, pps_utc_window, stack_canary, buffer_diagnostics, gps_diags)
    profile_flags += f" -DGNSS_TARGET={target_id}"
    validate_build_path(root, build_path)
    overlay_path = build_path.with_name(build_path.name + "-core")
    if buffer_diagnostics:
        validate_build_path(root, overlay_path)
    revision = git(root, "rev-parse", "--verify", "HEAD").strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", revision):
        raise ValueError("Git did not return a full hexadecimal revision")
    dirty = bool(git(root, "status", "--porcelain=v1", "--untracked-files=all"))
    # The property reaches Arduino's compiler argv without shell processing.
    # Supply the C string quotes themselves, without shell escape backslashes.
    identity_flags = f'-DGIT_SHA="{revision[:12]}" -DBUILD_DIRTY={int(dirty)}'
    command = [
        "arduino-cli", "compile", "--clean", "--fqbn", FQBN,
        "--build-property", f"build.f_cpu={F_CPU}",
        "--build-property", f"compiler.cpp.extra_flags={COMPILE_FLAGS} {profile_flags} {identity_flags}",
        "--build-property", f"compiler.c.extra_flags={COMPILE_FLAGS} {profile_flags}",
        "--build-property", f"compiler.c.elf.extra_flags={LINK_FLAGS}",
        "--build-path", str(build_path), str(root / "Nano.Every"),
    ]
    if buffer_diagnostics:
        command[3:3] = ["--build-property", f"build.core.path={overlay_path}"]
    return {"revision": revision, "git_sha": revision[:12], "dirty": dirty,
            "profile": profile, "gnss_target": gnss_target, "gnss_target_id": target_id,
            "fqbn": FQBN, "build_path": str(build_path),
            "gnss_diagnostics": gps_diags,
            "pps_utc": gnss_target != "pps-only", "pps_utc_window_ms": pps_utc_window,
            "latency_diagnostics": options.latency_diagnostics,
            "every_event_traces": options.every_event_traces, "rmc_stats": options.rmc_stats,
            "stack_canary": bool(stack_canary), "buffer_diagnostics": bool(buffer_diagnostics),
            "core_overlay_path": str(overlay_path) if buffer_diagnostics else None,
            "core_version": CORE_VERSION if buffer_diagnostics else None, "command": command}


def prepare_build_core(root: Path, plan: dict) -> dict:
    """Resolve the selected platform and generate a build-only, pinned overlay."""
    command = ["arduino-cli", "compile", "--fqbn", FQBN,
               "--build-path", plan["build_path"], "--show-properties=expanded",
               str(root / "Nano.Every")]
    properties = subprocess.run(command, cwd=root, capture_output=True, text=True, check=True)
    values = dict(line.split("=", 1) for line in properties.stdout.splitlines() if "=" in line)
    source = Path(values["build.core.path"])
    platform = Path(values["runtime.platform.path"])
    if platform.name != CORE_VERSION:
        raise ValueError(f"UART diagnostics require Arduino megaAVR {CORE_VERSION}; selected {platform}")
    output = Path(plan["core_overlay_path"])
    marker = output / "nano-core-overlay.json"
    if output.exists():
        if output.is_symlink() or not marker.is_file() or json.loads(marker.read_text()).get("owner") != "build_nano":
            raise ValueError(f"Refusing to replace an unowned core directory: {output}")
        shutil.rmtree(output)
    metadata = prepare_core(source, output)
    metadata["owner"] = "build_nano"
    marker.write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="production")
    parser.add_argument("--gps-diags", action=argparse.BooleanOptionalAction, default=None,
                        help="Override the profile default for GSA/GSV receiver output")
    parser.add_argument("--gnss-target", choices=GNSS_TARGETS, default=DEFAULT_GNSS_TARGET,
                        help=f"Receiver driver to compile (default: {DEFAULT_GNSS_TARGET})")
    parser.add_argument("--build-path", type=Path, default=ROOT / "build/nano-every")
    parser.add_argument("--pps-utc-window-ms", type=int, nargs=2, metavar=("MIN", "MAX"),
                        default=DEFAULT_PPS_UTC_WINDOW,
                        help="RMC start lag bounds in milliseconds (default: provisional 40 850)")
    parser.add_argument("--no-stack-canary", action="store_false", dest="stack_canary",
                        help="Disable stack watermark reporting for a specialized build")
    parser.add_argument("--no-buffer-diagnostics", action="store_false", dest="buffer_diagnostics",
                        help="Disable UART/queue diagnostics and use the unmodified core")
    parser.add_argument("--dry-run", action="store_true", help="Print the manifest without creating files or compiling")
    args = parser.parse_args(argv)
    try:
        plan = build_plan(ROOT, args.build_path, args.profile,
                          args.pps_utc_window_ms, args.stack_canary, args.buffer_diagnostics,
                          gnss_target=args.gnss_target, gps_diags=args.gps_diags)
        if args.dry_run:
            print(json.dumps(plan, indent=2))
            return 0
        build_path = Path(plan["build_path"])
        build_path.mkdir(parents=True, exist_ok=True)
        manifest = build_path / MANIFEST
        plan["status"] = "compiling"
        manifest.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        try:
            if plan["buffer_diagnostics"]:
                plan["core_overlay"] = prepare_build_core(ROOT, plan)
            result = subprocess.run(plan["command"], cwd=ROOT, check=False)
            plan["returncode"] = result.returncode
            plan["status"] = "succeeded" if result.returncode == 0 else "failed"
        except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
            plan["status"] = "failed"
            plan["error"] = str(exc)
            raise
        finally:
            # --clean may delete files in the build directory, so recreate this
            # record after the compiler returns, including unsuccessful builds.
            build_path.mkdir(parents=True, exist_ok=True)
            manifest.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        return result.returncode
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
        print(f"Nano build: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
