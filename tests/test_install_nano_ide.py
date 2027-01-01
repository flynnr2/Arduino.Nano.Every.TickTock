"""The IDE board matches CLI options and can replace only an owned platform."""
from __future__ import annotations

import importlib
from pathlib import Path
import re

import pytest


ROOT = Path(__file__).resolve().parents[1]
BOARD_DOCS = ROOT / "Docs/Nano.Every"
BOARD = """uno2018.name=Arduino Uno WiFi Rev2
nona4809.name=Arduino Nano Every
nona4809.build.mcu=atmega4809
nona4809.build.variant=nona4809
nona4809.build.f_cpu=16000000L
nona4809.build.extra_flags={build.328emulation}
nona4809.menu.mode.on.build.328emulation=-DAVR_NANO_4809_328MODE
nona4809.menu.clock.20internal.build.f_cpu=20000000L
nona4809.upload.maximum_size=49152
"""


@pytest.fixture
def ide(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("install_nano_ide")


@pytest.fixture
def stock(ide, tmp_path, monkeypatch):
    platform = tmp_path / "stock megaavr"
    variant = platform / "variants/nona4809"
    core = platform / "cores/arduino"
    for folder in (variant, core, *(platform / name for name in ("bootloaders", "fuses", "libraries"))):
        folder.mkdir(parents=True)
    for filename in ("platform.txt", "programmers.txt"):
        (platform / filename).write_text(f"{filename}=stock\n", encoding="utf-8")
    (platform / "boards.txt").write_text(BOARD, encoding="utf-8")
    (core / "UART.cpp").write_text("upstream", encoding="utf-8")

    def prepare(source, dest):
        assert source == core
        dest.mkdir(parents=True)
        (dest / "UART.cpp").write_text("diagnostic patch", encoding="utf-8")
        return {"version": "test"}

    monkeypatch.setattr(ide, "prepare_core", prepare)
    return {"runtime.platform.path": str(platform), "build.core.path": str(core),
            "build.variant.path": str(variant), **{key: str(platform) + "/" for key in ide.TOOL_PATHS}}


def test_nano_build_menu_has_default_and_all_choices(ide, stock):
    boards = ide.render_boards(BOARD)
    assert "nanoevery.name=Pendulum Nano Every\n" in boards
    assert "nanoevery.build.328emulation=\n" in boards
    assert "nanoevery.build.f_cpu=16000000L\n" in boards
    assert "nanoevery.upload.maximum_size=49152\n" in boards
    assert ".menu.mode." not in boards and ".menu.clock." not in boards
    choices = [line for line in boards.splitlines() if line.startswith("nanoevery.menu.gnss.")]
    assert choices == [
        f"nanoevery.menu.gnss.{target}{suffix}={value}"
        for target, number, label in (
            ("adafruit", 5, "Adafruit"), ("pps-only", 0, "PPS only"), ("neo-m8t", 1, "NEO-M8T"),
            ("neo-f10t", 2, "NEO-F10T"), ("max-m10s", 3, "MAX-M10S"), ("zed-f9t", 4, "ZED-F9T"),
            ("max-m8q", 6, "MAX-M8Q"),
        )
        for suffix, value in (("", label), (".build.gnss_target", number))
    ]
    options = ide.render_platform_options(stock)
    assert options.count("-DGNSS_TARGET={build.gnss_target}") == 2
    assert options.count("-DENABLE_TCB_LATENCY_DIAG=1") == 2
    assert options.count("-DENABLE_TCB_LATENCY_TRACE_ALL=0") == 2
    assert options.count("-DENABLE_GNSS_DIAGNOSTICS=1") == 2
    assert options.count("-DENABLE_RMC_STATS=0") == 2
    assert options.count("-DENABLE_BUFFER_DIAGNOSTICS=1") == 2
    assert f"compiler.c.elf.extra_flags={ide.LINK_FLAGS}\n" in options
    assert f"tools.avrdude.cmd.path={Path(stock['tools.avrdude.path']).as_posix()}/bin/avrdude\n" in options


def test_stock_board_override_matches_generated_menu(ide):
    stock_menu = "nona4809.menu.pendulum_gnss."
    generated_menu = "nanoevery.menu.gnss."
    override = (BOARD_DOCS / "boards.local.txt").read_text(encoding="utf-8").splitlines()
    assert "menu.pendulum_gnss=GNSS receiver" in override
    expected = [
        line.removeprefix(generated_menu) for line in ide.render_boards(BOARD).splitlines()
        if line.startswith(generated_menu)
    ]
    assert [line.removeprefix(stock_menu) for line in override if line.startswith(stock_menu)] == expected


def test_stock_board_override_matches_setup_guide_code_block():
    override = (BOARD_DOCS / "boards.local.txt").read_text(encoding="utf-8")
    guide = (BOARD_DOCS / "Nano_Every_Setup.md").read_text(encoding="utf-8")
    blocks = re.findall(r"^```text\n(.*?)^```$", guide, re.MULTILINE | re.DOTALL)
    assert override in blocks


def test_dry_run_and_owned_replacement(ide, stock, tmp_path):
    sketchbook = tmp_path / "Arduino Book"
    plan = ide.install(sketchbook, stock, replace=False, dry_run=True)
    assert not sketchbook.exists()
    destination = Path(plan["destination"])
    ide.install(sketchbook, stock, replace=False, dry_run=False)
    assert (destination / "cores/arduino/UART.cpp").read_text() == "diagnostic patch"
    assert (Path(stock["build.core.path"]) / "UART.cpp").read_text() == "upstream"
    marker = destination / ide.MARKER
    with pytest.raises(ValueError, match="already exists"):
        ide.install(sketchbook, stock, replace=False, dry_run=False)
    upgraded = ide.install(sketchbook, stock, replace=True, dry_run=False)
    previous = Path(upgraded["previous_installation"])
    assert previous.is_relative_to(sketchbook) and not previous.is_relative_to(sketchbook / "hardware")
    assert (previous / ide.MARKER).exists() and marker.exists()
    marker.unlink()
    with pytest.raises(ValueError, match="unowned"):
        ide.install(sketchbook, stock, replace=True, dry_run=False)
    assert (destination / "boards.txt").is_file()


def test_failed_overlay_preserves_installed_board(ide, stock, tmp_path, monkeypatch):
    sketchbook = tmp_path / "Arduino Book"
    plan = ide.install(sketchbook, stock, replace=False, dry_run=False)
    marker = Path(plan["destination"]) / ide.MARKER
    saved = marker.read_bytes()

    def fail(source, dest):
        raise ValueError("wrong upstream hash")

    monkeypatch.setattr(ide, "prepare_core", fail)
    with pytest.raises(ValueError, match="wrong upstream hash"):
        ide.install(sketchbook, stock, replace=True, dry_run=False)
    assert marker.read_bytes() == saved
