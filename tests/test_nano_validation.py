"""Board validation keeps shared host checks once and linked checks per profile."""
from pathlib import Path
import subprocess

import pytest
from scripts import nano_validation as nano


def test_profiles_share_core_and_host_checks_and_keep_separate_linked_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(nano, "ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(nano.subprocess, "check_output", lambda *a, **kw: "build.core.path=/synthetic/pinned-core\n")
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="synthetic output\n")
    monkeypatch.setattr(nano.subprocess, "run", run)
    assert nano.main() == 0
    commands = [c for c, _ in calls]
    assert sum("--host-only" in c for c in commands) == 1
    uart = [kw for c, kw in calls if "-m" in c]
    assert len(uart) == 1 and uart[0]["env"]["PENDULUM_REQUIRE_AVR_CORE"] == "true"
    assert uart[0]["env"]["PENDULUM_AVR_CORE"] == "/synthetic/pinned-core"
    assert [c[c.index("--profile") + 1] for c in commands if "--profile" in c] == list(nano.PROFILES)
    assert sum("--linked-only" in c for c in commands) == len(nano.PROFILES)
    assert sorted(p.stem for p in (tmp_path / "build/validation").glob("*.txt")) == sorted(nano.PROFILES)


def test_failed_profile_is_reported_and_other_profiles_are_still_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(nano, "ROOT", tmp_path)
    monkeypatch.setattr(nano.subprocess, "check_output", lambda *a, **kw: "build.core.path=/synthetic/core\n")
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        failed = "--profile" in command and command[command.index("--profile") + 1] == "production"
        return subprocess.CompletedProcess(command, int(failed), stdout="synthetic output\n")
    monkeypatch.setattr(nano.subprocess, "run", run)
    assert nano.main() == 1
    linked = [c[-1] for c in calls if "--linked-only" in c]
    assert len(linked) == 2 and all(not c.endswith("/production") for c in linked)
