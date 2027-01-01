"""Synthetic Git repositories exercise the compile-only identity wrapper."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("nano_build_test", ROOT / "tools/build_nano.py")
assert SPEC is not None and SPEC.loader is not None
nano = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nano)


def run_git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture(autouse=True)
def synthetic_core_preparation(monkeypatch):
    # Fixture repositories have no installed-core dependency. The real overlay
    # generator has separate pinned-source and peripheral tests.
    monkeypatch.setattr(nano, "prepare_build_core", lambda root, plan: {"fixture": True})


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo with spaces"
    root.mkdir()
    run_git(root, "init", "-q")
    run_git(root, "config", "user.name", "Synthetic Test")
    run_git(root, "config", "user.email", "synthetic@example.invalid")
    (root / "Nano.Every").mkdir()
    (root / "Nano.Every/test.ino").write_text("void setup() {}\nvoid loop() {}\n")
    (root / ".gitignore").write_text("build/\n")
    run_git(root, "add", ".")
    run_git(root, "commit", "-qm", "Synthetic fixture")
    return root


def test_clean_revision_and_repeat_manifest_do_not_mark_dirty(repo):
    output = repo / "build/output with spaces"
    first = nano.build_plan(repo, output, "production")
    assert first["revision"] == run_git(repo, "rev-parse", "HEAD")
    assert first["git_sha"] == first["revision"][:12]
    assert first["dirty"] is False
    assert first["pps_utc_window_ms"] == (40, 850)
    assert first["stack_canary"] is True
    assert first["buffer_diagnostics"] is True
    assert first["gnss_target"] == "adafruit"
    assert first["core_version"] == "1.8.8"
    output.mkdir(parents=True)
    (output / nano.MANIFEST).write_text(json.dumps(first))
    (output / "generated.cpp").write_text("synthetic generated output")
    assert nano.build_plan(repo, output, "production")["dirty"] is False


@pytest.mark.parametrize("kind", ["tracked", "staged", "untracked-source", "untracked-doc"])
def test_source_and_document_changes_are_dirty(repo, kind):
    if kind in ("tracked", "staged"):
        path = repo / "Nano.Every/test.ino"
        path.write_text("// synthetic edit\n")
        if kind == "staged":
            run_git(repo, "add", str(path))
    else:
        name = "Nano.Every/new.cpp" if kind == "untracked-source" else "new-notes.md"
        (repo / name).write_text("synthetic untracked content\n")
    plan = nano.build_plan(repo, repo / "build/nano", "production")
    assert plan["dirty"] is True
    assert "-DBUILD_DIRTY=1" in " ".join(plan["command"])


@pytest.mark.parametrize("profile,latency,trace_all,gps_diags,rmc_stats", [
    ("production", 1, 0, 1, 0),
    ("capture-only", 0, 0, 0, 0),
    ("every-event", 1, 1, 1, 0),
    ("latency-trace", 1, 1, 1, 0),
    ("spike-only", 1, 0, 0, 0),
    ("gnss-stats", 0, 0, 1, 1),
])
def test_compile_profiles_and_macro_quoting(repo, profile, latency, trace_all, gps_diags, rmc_stats):
    output = repo.parent / "outside build with spaces"
    plan = nano.build_plan(repo, output, profile)
    assert plan["latency_diagnostics"] is bool(latency)
    assert plan["gnss_diagnostics"] is bool(gps_diags)
    assert plan["every_event_traces"] is bool(trace_all)
    assert plan["rmc_stats"] is bool(rmc_stats)
    command = plan["command"]
    assert command[:3] == ["arduino-cli", "compile", "--clean"]
    assert command[command.index("--fqbn") + 1] == "arduino:megaavr:nona4809:mode=off"
    assert command[command.index("--build-path") + 1] == str(output)
    assert command[-1] == str(repo / "Nano.Every")
    assert not any(flag in command for flag in ("upload", "--upload", "--port", "core", "install"))
    properties = [command[index + 1] for index, arg in enumerate(command) if arg == "--build-property"]
    assert "build.f_cpu=16000000L" in properties
    cpp = next(prop.split("=", 1)[1] for prop in properties if prop.startswith("compiler.cpp."))
    c = next(prop.split("=", 1)[1] for prop in properties if prop.startswith("compiler.c."))
    assert cpp.startswith(nano.COMPILE_FLAGS)
    assert c.startswith(nano.COMPILE_FLAGS)
    for flags in (cpp, c):
        assert "-fno-inline-functions-called-once" in flags.split()
        assert "DUAL_PPS_PROFILING" not in flags
        assert f"-DENABLE_GNSS_DIAGNOSTICS={gps_diags}" in flags
        assert f"-DENABLE_TCB_LATENCY_DIAG={latency}" in flags
        assert f"-DENABLE_TCB_LATENCY_TRACE_ALL={trace_all}" in flags
        assert f"-DENABLE_RMC_STATS={rmc_stats}" in flags
        assert "ADAFRUIT_PPS_UTC" not in flags
        assert "-DPPS_UTC_MIN_MS=40" in flags
        assert "-DPPS_UTC_MAX_MS=850" in flags
        assert "-DENABLE_STACK_CANARY_STS=1" in flags
        assert "-DENABLE_BUFFER_DIAGNOSTICS=1" in flags
    # Assert the property supplied directly to Arduino, without shell parsing:
    # literal C string quotes must survive, with no escape backslashes.
    assert f'-DGIT_SHA="{plan["git_sha"]}"' in cpp.split()
    assert "\\" not in cpp
    assert "-DBUILD_DIRTY=0" in cpp.split()
    assert "compiler.c.elf.extra_flags=-Wl,--gc-sections -Wl,--relax -flto" in properties
    assert "build.core.path=" + str(output.with_name(output.name + "-core")) in properties
    assert not any(prop.startswith("build.extra_flags=") for prop in properties)


@pytest.mark.parametrize("target,target_id", [
    ("pps-only", 0), ("neo-m8t", 1), ("neo-f10t", 2), ("max-m10s", 3),
    ("zed-f9t", 4), ("adafruit", 5), ("max-m8q", 6),
])
def test_default_production_settings_by_target(repo, monkeypatch, capsys, target, target_id):
    monkeypatch.setattr(nano, "ROOT", repo)
    assert nano.main(["--dry-run", "--gnss-target", target,
                      "--build-path", str(repo / "build/nano")]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["profile"] == "production"
    assert plan["gnss_target"] == target
    assert plan["gnss_target_id"] == target_id
    assert plan["gnss_diagnostics"] is (target != "pps-only")
    assert plan["pps_utc"] is (target != "pps-only")
    assert plan["every_event_traces"] is False
    assert plan["rmc_stats"] is False
    for prop in ("compiler.cpp.extra_flags=", "compiler.c.extra_flags="):
        flags = next(arg for arg in plan["command"] if arg.startswith(prop)).split()
        assert f"-DGNSS_TARGET={target_id}" in flags
        assert "-DENABLE_TCB_LATENCY_DIAG=1" in flags
        assert "-DENABLE_TCB_LATENCY_TRACE_ALL=0" in flags


@pytest.mark.parametrize("profile,option,enabled", [
    ("capture-only", "--gps-diags", True),
    ("spike-only", "--gps-diags", True),
    ("production", "--no-gps-diags", False),
    ("every-event", "--no-gps-diags", False),
    ("gnss-stats", "--no-gps-diags", False),
])
def test_gps_diagnostics_override(repo, monkeypatch, capsys, profile, option, enabled):
    monkeypatch.setattr(nano, "ROOT", repo)
    assert nano.main(["--dry-run", "--profile", profile, option]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["gnss_diagnostics"] is enabled
    assert f"-DENABLE_GNSS_DIAGNOSTICS={int(enabled)}" in " ".join(plan["command"])
    assert plan["every_event_traces"] is (profile == "every-event")
    assert plan["rmc_stats"] is (profile == "gnss-stats")


def test_gnss_stats_requires_gnss_receiver(repo, monkeypatch, capsys):
    monkeypatch.setattr(nano, "ROOT", repo)
    assert nano.main(["--dry-run", "--profile", "gnss-stats", "--gnss-target", "pps-only"]) == 1
    assert "gnss-stats profile requires a GNSS receiver" in capsys.readouterr().err


def test_specialized_build_can_change_utc_window_and_disable_canary(repo, monkeypatch, capsys):
    monkeypatch.setattr(nano, "ROOT", repo)
    assert nano.main(["--dry-run", "--build-path", str(repo / "build/off"),
                      "--pps-utc-window-ms", "50", "800", "--no-stack-canary"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["profile"] == "production"
    assert plan["pps_utc_window_ms"] == [50, 800]
    assert plan["stack_canary"] is False
    flags = " ".join(plan["command"])
    assert "-DPPS_UTC_MIN_MS=50" in flags
    assert "-DPPS_UTC_MAX_MS=800" in flags
    assert "-DENABLE_STACK_CANARY_STS=0" in flags
    assert "-DENABLE_TCB_LATENCY_DIAG=1" in flags
    assert "-DENABLE_TCB_LATENCY_TRACE_ALL=0" in flags


@pytest.mark.parametrize("window", [(0, 0), (29, 850), (50, 50), (50, 901)])
def test_utc_window_must_be_positive_ordered_and_bounded(repo, window):
    with pytest.raises(ValueError, match="PPS UTC window must satisfy"):
        nano.build_plan(repo, repo / "build/nano", "production", window)


@pytest.mark.parametrize("obsolete_args", [
    ["--no-adafruit-pps-utc"], ["--adafruit-pps-utc-window-ms", "50", "800"],
])
def test_retired_utc_options_rejected(obsolete_args, capsys):
    with pytest.raises(SystemExit) as exc:
        nano.main(["--dry-run", *obsolete_args])
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "unrecognized arguments: " + obsolete_args[0] in error
    assert "--pps-utc-window-ms" in error


def test_identity_macro_compiles_as_a_literal_cxx_string(repo, tmp_path):
    compiler = shutil.which("c++")
    if compiler is None:
        pytest.skip("Host C++ compiler unavailable")
    plan = nano.build_plan(repo, repo / "build/nano", "production")
    properties = plan["command"]
    cpp = next(arg.split("=", 1)[1] for arg in properties
               if arg.startswith("compiler.cpp.extra_flags="))
    defines = [arg for arg in cpp.split()
               if arg.startswith(("-DGIT_SHA=", "-DBUILD_DIRTY="))]
    source = tmp_path / "identity with spaces.cpp"
    source.write_text(
        f'constexpr char expected[] = "{plan["git_sha"]}";\n'
        'constexpr char actual[] = GIT_SHA;\n'
        'static_assert(sizeof(actual) == 13, "identity length");\n'
        'static_assert(actual[0] == expected[0], "identity value");\n'
        'static_assert(BUILD_DIRTY == 0, "clean build");\n'
    )
    subprocess.run([compiler, "-std=c++11", "-fsyntax-only", *defines, str(source)],
                   check=True, capture_output=True, text=True)


@pytest.mark.parametrize("destination", [".", "Nano.Every", "not-ignored"])
def test_unsafe_in_repository_build_path_rejected(repo, destination):
    with pytest.raises(ValueError):
        nano.build_plan(repo, repo / destination, "production")


def test_tracked_files_under_ignored_build_path_rejected(repo):
    output = repo / "build/tracked"
    output.mkdir(parents=True)
    (output / "source.cpp").write_text("synthetic tracked file")
    run_git(repo, "add", "-f", str(output / "source.cpp"))
    with pytest.raises(ValueError, match="tracked files"):
        nano.build_plan(repo, output, "production")


def test_missing_git_identity_fails(tmp_path):
    with pytest.raises(ValueError, match="Git build identity"):
        nano.build_plan(tmp_path, tmp_path.parent / "outside", "production")


@pytest.mark.parametrize("profile,diagnostics", [("capture-only", False), ("spike-only", True)])
def test_cli_dry_run_and_compile_manifest(repo, monkeypatch, capsys, profile, diagnostics):
    monkeypatch.setattr(nano, "ROOT", repo)
    output = repo / "build/nano with spaces"
    assert nano.main(["--build-path", str(output), "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dirty"] is False
    assert not output.exists()
    real_run = subprocess.run
    calls = []

    def fake_compile(command, **kwargs):
        if command[0] != "arduino-cli":
            return real_run(command, **kwargs)
        calls.append(command)
        # Arduino --clean may remove the pre-build manifest.
        (output / nano.MANIFEST).unlink()
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(nano.subprocess, "run", fake_compile)
    assert nano.main(["--build-path", str(output), "--profile", profile]) == 0
    manifest = json.loads((output / nano.MANIFEST).read_text())
    assert manifest["command"] == calls[0]
    assert manifest["profile"] == profile
    assert manifest["latency_diagnostics"] is diagnostics
    assert manifest["every_event_traces"] is False
    assert manifest["status"] == "succeeded"
    assert manifest["returncode"] == 0
    assert manifest["dirty"] is False


def test_compile_failure_is_recorded(repo, monkeypatch):
    monkeypatch.setattr(nano, "ROOT", repo)
    output = repo / "build/failed"
    real_run = subprocess.run

    def failed_compile(command, **kwargs):
        if command[0] == "arduino-cli":
            return subprocess.CompletedProcess(command, 7)
        return real_run(command, **kwargs)

    monkeypatch.setattr(nano.subprocess, "run", failed_compile)
    assert nano.main(["--build-path", str(output)]) == 7
    manifest = json.loads((output / nano.MANIFEST).read_text())
    assert manifest["status"] == "failed"
    assert manifest["returncode"] == 7


def test_explicit_buffer_diagnostics_opt_out_uses_stock_core(repo, monkeypatch, capsys):
    monkeypatch.setattr(nano, "ROOT", repo)
    def unexpected(*args):
        raise AssertionError("Disabled diagnostics must not prepare an overlay")
    monkeypatch.setattr(nano, "prepare_build_core", unexpected)
    assert nano.main(["--dry-run", "--build-path", str(repo / "build/off"),
                      "--no-buffer-diagnostics"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["buffer_diagnostics"] is False and plan["core_overlay_path"] is None
    assert "-DENABLE_BUFFER_DIAGNOSTICS=0" in " ".join(plan["command"])
    assert not any(s.startswith("build.core.path=") for s in plan["command"])
