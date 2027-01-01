"""Safety boundaries for changed-path validation, using synthetic Git histories."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import validation


def test_nano_validation_uses_the_default_build_wrapper():
    commands = validation.commands({"nano": True, "dashboard": False,
                                     "suites": [], "components": []}, "nano")
    assert commands == [[sys.executable, "scripts/nano_validation.py"]]


@pytest.mark.parametrize("path", [
    "Docs/Clock_Swing_Analysis.md", "README.md", "Hardware/README.md",
    "Uno.R4.Deprecated/src/NanoComm.cpp", "tests/uno_r4/ingest_sequence_test.py",
    "Docs/Uno.R4.Deprecated/test-checklist.md",
])
def test_documentation_and_historical_uno_only_run_document_checks(path):
    plan = validation.select([path])
    assert plan["suites"] == []
    assert not plan["dashboard"] and not plan["nano"]
    commands = validation.commands(plan, None)
    assert [command[-1] for command in commands] == [
        "scripts/doc_audit.py", "scripts/markdown_tables.py"]


@pytest.mark.parametrize("path", [
    "Raspberry.Pi/pendulum_pi/web.py", "Raspberry.Pi/pendulum_pi/static/live.js",
    "Raspberry.Pi/deploy/install.sh", "Raspberry.Pi/pyproject.toml",
    "Raspberry.Pi/pendulum_pi/new_runtime.py", "tests/raspberry_pi/conftest.py",
    "Raspberry.Pi/requirements.txt", "Raspberry.Pi/uv.lock",
])
def test_pi_changes_keep_pi_and_known_host_consumers(path):
    plan = validation.select([path])
    assert plan["suites"] == ["pi"]
    assert plan["dashboard"] and not plan["nano"]
    assert set(validation.selected_python_targets(plan)) == {
        "tests/raspberry_pi", "tests/test_render_prepared_response.py"}


@pytest.mark.parametrize("path", ["examples/operator-context.json", "examples/station-reference.json",
                                 "examples/csv-formats/pcps-compact-gnss.csv"])
def test_example_input_changes_select_the_public_example_smoke_test(path):
    plan = validation.select([path])
    assert plan["components"] == ["example-inputs"]
    assert validation.selected_python_targets(plan) == ["tests/test_examples.py"]


@pytest.mark.parametrize("name", ["protocol.py", "recording.py"])
def test_pi_wire_and_recording_changes_include_analysis_consumers(name):
    assert validation.select([f"Raspberry.Pi/pendulum_pi/{name}"])["suites"] == ["analysis", "firmware", "historical", "pi"]


@pytest.mark.parametrize("path,board", [
    ("Nano.Every/src/PendulumProtocol.h", True),
    ("tests/firmware/capture_wire_test.cpp", True),
    ("tools/capture_reconstruction/check_reconstruction.py", True),
    ("pendulum_analysis/suite/common.py", False),
    ("pendulum_analysis/pps/firmware_parity.py", False),
    ("examples/synthetic/PCPS.CSV", False),
    ("tools/nano_capture.py", False),
])
def test_shared_producers_and_analysis_select_both_python_consumers(path, board):
    plan = validation.select([path])
    assert "pi" not in plan["suites"]  # Keep named consumers rather than the whole Pi suite.
    targets = validation.selected_python_targets(plan)
    assert "tests/raspberry_pi/test_acquisition.py" in targets
    assert "tests/test_timescale_integration.py" in targets or validation.includes_python_test(plan, "tests/test_timescale_integration.py")
    if board:
        assert "firmware" in plan["suites"]
        for test in ("test_nano_tunables.py", "test_web.py", "test_timing_diagnostics.py"):
            assert "tests/raspberry_pi/" + test in targets
    assert plan["nano"] is board


@pytest.mark.parametrize("path", [
    "new_component/worker.py", "pyproject.toml",
    "requirements-dev.txt", "uv.lock",
    "pytest.ini", ".github/workflows/validation.yml", "scripts/validation.py",
    "scripts/components.py", "scripts/new_helper.py",
])
def test_unknown_paths_and_shared_configuration_fall_back_to_full(path):
    plan = validation.select([path])
    assert plan["suites"] == list(validation.SUITES)
    assert plan["dashboard"] and plan["nano"]


def test_dashboard_discovers_every_maintained_script():
    commands = validation.commands(validation.full_plan("test"), "dashboard")
    actual = {command[1] for command in commands}
    expected = {str(path.relative_to(validation.ROOT)) for path in
                (validation.ROOT / "tests").rglob("test_*.cjs")} | set(validation.BROWSER_SCRIPTS)
    assert expected, "At least one maintained dashboard script must be discovered"
    assert actual == expected
    assert all(command[0] == "node" for command in commands)


def test_full_commands_never_run_historical_uno(pytestconfig):
    commands = validation.commands(validation.full_plan("test"), None)
    assert not any("uno_r4" in argument or "Uno.R4.Deprecated" in argument
                   for command in commands for argument in command)
    pytest_commands = [command for command in commands if "pytest" in command]
    assert len(pytest_commands) == 1
    assert "tests" in pytest_commands[0]
    assert pytestconfig.getini("testpaths") == ["tests", "publication/tests"]
    assert {"uno_r4", "workbench"} <= set(pytestconfig.getini("norecursedirs"))


def test_public_checkout_can_omit_private_publication_tests(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_suite.py").touch()
    (tests / "test_validation.py").touch()
    targets = validation.python_targets(list(validation.SUITES), root=tmp_path)
    assert targets == ["tests"]
    (tmp_path / "publication/tests").mkdir(parents=True)
    assert validation.python_targets(list(validation.SUITES), root=tmp_path) == ["tests", "publication/tests"]
    assert validation.python_targets(["publication"], root=tmp_path) == ["publication/tests"]


@pytest.mark.parametrize("name", [
    "new_component/test_behavior.py", "behavior_test.py", "test_capture_future/test_behavior.py",
])
def test_unfamiliar_test_layout_selects_recursive_full_discovery(tmp_path, name):
    test = tmp_path / "tests" / name
    test.parent.mkdir(parents=True)
    test.write_text("def test_behavior():\n    assert True\n")
    plan = validation.select([str(test.relative_to(tmp_path))])
    assert plan["suites"] == list(validation.SUITES)
    assert plan["dashboard"] and plan["nano"]
    assert validation.python_targets(plan["suites"], root=tmp_path) == ["tests"]


def git(root, *arguments):
    return subprocess.check_output(["git", *arguments], cwd=root, stderr=subprocess.PIPE).decode().strip()


def test_git_paths_combines_branch_and_local_changes_and_both_rename_sides(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Validation fixture")
    git(tmp_path, "config", "user.email", "validation@example.invalid")
    for name in ["staged.py", "unstaged.py", "old name.py", "deleted.py"]:
        (tmp_path / name).write_text("original\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "initial")
    base = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-qb", "feature")
    (tmp_path / "branch.py").write_text("branch\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "branch change")
    head = git(tmp_path, "rev-parse", "HEAD")
    # The base branch advancing must not masquerade as feature changes.
    git(tmp_path, "checkout", "-qb", "advanced-base", base)
    (tmp_path / "base-only.py").write_text("base\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base advance")
    git(tmp_path, "checkout", "-q", "feature")
    (tmp_path / "staged.py").write_text("staged\n")
    git(tmp_path, "add", "staged.py")
    (tmp_path / "unstaged.py").write_text("unstaged\n")
    (tmp_path / "untracked name.py").write_text("untracked\n")
    git(tmp_path, "mv", "old name.py", "new name.py")
    (tmp_path / "deleted.py").unlink()
    assert validation.git_paths("advanced-base", head, working=False, root=tmp_path) == ["branch.py"]
    assert validation.git_paths("advanced-base", head, working=True, root=tmp_path) == sorted([
        "branch.py", "staged.py", "unstaged.py", "untracked name.py",
        "old name.py", "new name.py", "deleted.py",
    ])


def test_missing_base_cli_falls_back_without_executing_checks():
    result = subprocess.run([
        sys.executable, str(Path(validation.__file__)), "--plan",
        "--base", "refs/heads/nonexistent-validation-safety-fixture",
    ], cwd=validation.ROOT, capture_output=True, text=True, check=True)
    plan = json.loads(result.stdout)
    assert plan["suites"] == list(validation.SUITES)
    assert plan["dashboard"] and plan["nano"]
    assert "Cannot determine changed paths" in plan["reason"]
    assert plan["commands"]


LOGBOOK_UI = "Raspberry.Pi/pendulum_pi/static/logbook.js"
LOGBOOK_BACKEND = "Raspberry.Pi/pendulum_pi/logbook.py"
UI_BROWSER = {
    "tests/raspberry_pi/test_dashboard.cjs",
    "tests/raspberry_pi/test_logbook_ui.cjs",
    "tests/raspberry_pi/test_charts.cjs",
}
ANALYSIS_CONTRACT_PYTHON = {
    f"tests/raspberry_pi/test_{name}.py" for name in (
        "analysis_pipeline", "results", "history", "storage_integration", "acquisition")
}


def test_logbook_ui_selects_only_its_transitive_component_checks():
    plan = validation.select([LOGBOOK_UI])
    assert plan["suites"] == []
    assert {"web-assets", "logbook-ui"} <= set(plan["components"])
    assert not plan["dashboard_all"] and not plan["nano"]
    assert validation.selected_python_targets(plan) == ["tests/raspberry_pi/test_web.py"]
    assert set(validation.dashboard_targets(plan)) == UI_BROWSER
    assert not any("arduino-cli" in command for command in validation.commands(plan, None))


def test_logbook_backend_keeps_observers_and_browser_consumers():
    plan = validation.select([LOGBOOK_BACKEND])
    assert plan["suites"] == []
    assert {"logbook", "logbook-ui", "web-assets", "analysis-contracts"} <= set(plan["components"])
    assert set(validation.selected_python_targets(plan)) == (
        ANALYSIS_CONTRACT_PYTHON | {"tests/raspberry_pi/test_logbook.py", "tests/raspberry_pi/test_web.py"})
    assert set(validation.dashboard_targets(plan)) == UI_BROWSER
    assert not plan["nano"]


@pytest.mark.parametrize("path", [
    "Raspberry.Pi/pendulum_pi/web.py",
    "Raspberry.Pi/pendulum_pi/analysis.py",
    "Raspberry.Pi/pendulum_pi/static/styles.css",
    "Raspberry.Pi/pendulum_pi/static/future_shared_asset.js",
])
def test_shared_web_paths_keep_all_pi_and_browser_checks(path):
    plan = validation.select([path, LOGBOOK_UI])
    assert plan["suites"] == ["pi"]
    assert plan["dashboard_all"] and not plan["nano"]
    assert set(validation.selected_python_targets(plan)) == {
        "tests/raspberry_pi", "tests/test_render_prepared_response.py"}
    assert set(validation.dashboard_targets(plan)) == {
        str(p.relative_to(validation.ROOT)) for p in
        (validation.ROOT / "tests").rglob("test_*.cjs")} | set(validation.BROWSER_SCRIPTS)


def test_full_dashboard_recursively_discovers_new_browser_test_layouts(tmp_path):
    directory = tmp_path / "tests/raspberry_pi"
    (directory / "future_domain").mkdir(parents=True)
    flat = directory / "test_flat.cjs"
    nested = directory / "future_domain/test_nested.cjs"
    flat.touch()
    nested.touch()
    expected = {str(path.relative_to(tmp_path)) for path in (flat, nested)}
    assert set(validation.dashboard_targets(validation.full_plan("test"), root=tmp_path)) == expected
    selected = validation.select([str(nested.relative_to(tmp_path))])
    assert selected["dashboard_all"]
    assert set(validation.dashboard_targets(selected, root=tmp_path)) == expected


def test_pi_source_changes_keep_root_offline_handoff_consumer():
    plan = validation.select(["Raspberry.Pi/pendulum_pi/prepared_response.py"])
    assert "pi-consumers" in plan["components"]
    assert "tests/test_render_prepared_response.py" in validation.selected_python_targets(plan)
    assert "tests/raspberry_pi" in validation.selected_python_targets(plan)
    assert plan["suites"] == ["pi"] and not plan["nano"]


def test_component_unions_deduplicate_dependencies_and_commands():
    plan = validation.select([LOGBOOK_UI, LOGBOOK_BACKEND, LOGBOOK_UI])
    reference = validation.select([LOGBOOK_BACKEND])
    assert validation.commands(plan, None) == validation.commands(reference, None)
    assert len(plan["components"]) == len(set(plan["components"]))
    targets = validation.selected_python_targets(plan)
    assert len(targets) == len(set(targets))
    assert len(validation.dashboard_targets(plan)) == len(set(validation.dashboard_targets(plan)))


def test_full_directory_selection_supersedes_component_python_files():
    plan = validation.make_plan(suites=validation.SUITES, components=["logbook"])
    assert validation.selected_python_targets(plan) == validation.python_targets(list(validation.SUITES))


def test_selection_records_a_reason_for_each_changed_path():
    paths = [LOGBOOK_UI, LOGBOOK_BACKEND, "README.md"]
    reasons = validation.select(paths)["reasons"]
    assert {entry["path"] for entry in reasons} == set(paths)
    assert all(entry["reason"] for entry in reasons)


@pytest.mark.parametrize("paths", [
    [], [LOGBOOK_UI], [LOGBOOK_BACKEND], [LOGBOOK_UI, "pendulum_analysis/suite/common.py"],
    ["pyproject.toml"], ["Nano.Every/src/PendulumProtocol.h"],
])
def test_selection_json_roundtrip_preserves_every_command_group(paths):
    plan = validation.select(paths)
    encoded = validation.selection_json(plan)
    assert set(json.loads(encoded)) == {"suites", "components", "dashboard_all", "nano"}
    assert "\n" not in encoded
    replay = validation.plan_from_selection(encoded)
    for only in (None, "python", "dashboard", "docs", "nano"):
        assert validation.commands(replay, only, "results/example.xml") == validation.commands(
            plan, only, "results/example.xml")


@pytest.mark.parametrize("changes", [
    {"suites": ["shell-command"]}, {"components": ["../../malicious.py"]},
    {"suites": "pi"}, {"components": "logbook-ui"}, {"suites": [True]},
    {"components": [None]}, {"dashboard_all": "false"}, {"nano": 1},
    {"commands": ["touch should-not-exist"]}, {"root": "/tmp"},
])
def test_selection_replay_rejects_untrusted_schema_and_targets(changes):
    value = dict(suites=[], components=[], dashboard_all=False, nano=False)
    value.update(changes)
    with pytest.raises((ValueError, TypeError)):
        validation.plan_from_selection(json.dumps(value))


@pytest.mark.parametrize("value", ["not json", "[]", "null", '"pi"', "{}"])
def test_selection_replay_requires_complete_object(value):
    with pytest.raises((ValueError, TypeError)):
        validation.plan_from_selection(value)


@pytest.mark.parametrize("name,component", [
    ("test_web.py", "web-assets"),
    ("test_logbook.py", "logbook"),
    ("test_logbook_ui.cjs", "logbook-ui"),
    ("test_charts.cjs", "logbook-ui"),
    ("test_analysis_pipeline.py", "analysis-contracts"),
    ("test_results.py", "analysis-contracts"),
    ("test_history.py", "analysis-contracts"),
    ("test_storage_integration.py", "analysis-contracts"),
    ("test_acquisition.py", "analysis-contracts"),
])
def test_owned_tests_keep_their_component_coverage(name, component):
    plan = validation.select([f"tests/raspberry_pi/{name}"])
    assert component in plan["components"]
    assert not plan["suites"] and not plan["nano"]
    assert f"tests/raspberry_pi/{name}" in (
        validation.selected_python_targets(plan) + validation.dashboard_targets(plan))


def test_every_declared_component_has_existing_check_targets():
    assert {"web-assets", "logbook-ui", "analysis-contracts", "logbook"} <= set(validation.COMPONENTS)
    for component in validation.COMPONENTS:
        plan = validation.make_plan(components=[component], reason="test component integrity")
        targets = validation.selected_python_targets(plan) + validation.dashboard_targets(plan)
        assert all((validation.ROOT / target).exists() for target in targets), component
        assert validation.commands(plan, "docs"), component


@pytest.mark.parametrize("component,suites,dashboard,nano", [
    ("analysis", ["analysis"], False, False),
    ("pi", ["pi"], True, False),
    ("firmware", ["firmware"], False, True),
    ("capture", ["capture"], False, False),
    ("tooling", ["tooling"], False, False),
    ("publication", ["publication"], False, False),
    ("docs", [], False, False),
])
def test_manual_component_groups_expand_all_required_consumers(component, suites, dashboard, nano):
    plan = validation.make_plan(components=[component])
    assert plan["suites"] == suites
    assert plan["dashboard_all"] is dashboard
    assert plan["nano"] is nano
    replay = validation.plan_from_selection(validation.selection_json(plan))
    assert validation.commands(plan, None) == validation.commands(replay, None)


def test_independent_components_union_python_browser_and_firmware_requirements():
    parts = [validation.make_plan(components=[name]) for name in ("firmware", "publication", "tooling")]
    combined = validation.make_plan(components=["publication", "firmware", "tooling", "firmware"])
    assert set(combined["suites"]) == set().union(*(set(plan["suites"]) for plan in parts))
    assert combined["nano"] and not combined["dashboard_all"]
    assert set(combined["components"]) == set().union(*(set(plan["components"]) for plan in parts))
    assert set(validation.selected_python_targets(combined)) == set().union(
        *(set(validation.selected_python_targets(plan)) for plan in parts))


def test_component_graph_rejects_cycles_unknown_dependencies_and_suites(monkeypatch):
    definition = dict(paths=(), requires=("synthetic-b",), python=(), dashboard=())
    monkeypatch.setitem(validation.COMPONENTS, "synthetic-a", definition)
    with pytest.raises(ValueError, match="Unknown component"):
        validation.make_plan(components=["synthetic-a"])
    monkeypatch.setitem(validation.COMPONENTS, "synthetic-b", {
        **definition, "requires": ("synthetic-a",)})
    with pytest.raises(ValueError, match="cycle"):
        validation.make_plan(components=["synthetic-a"])
    monkeypatch.setitem(validation.COMPONENTS, "synthetic-b", {
        **definition, "requires": (), "suites": ("misspelled-suite",)})
    with pytest.raises(ValueError, match="unknown Python suite"):
        validation.make_plan(components=["synthetic-a"])


@pytest.mark.parametrize("source,component,required_tests", [
    ("thingspeak.py", "pi-thingspeak", {"test_thingspeak.py", "test_thingspeak_integration.py",
                                       "test_thingspeak_deploy.py", "test_saved_views.py", "test_results.py"}),
    ("time_health.py", "pi-time-health", {"test_time_health.py", "test_gps_health.py",
                                          "test_recording_policy.py", "test_analysis_pipeline.py"}),
    ("gps_health.py", "pi-time-health", {"test_time_health.py", "test_gps_health.py",
                                         "test_data_compatibility.py", "test_acquisition.py"}),
])
def test_independent_pi_domains_select_their_consumers_without_unrelated_groups(source, component, required_tests):
    plan = validation.select([f"Raspberry.Pi/pendulum_pi/{source}"])
    assert component in plan["components"]
    assert not plan["suites"] and not plan["nano"] and not plan["dashboard_all"]
    targets = validation.selected_python_targets(plan)
    assert required_tests <= {Path(target).name for target in targets}
    assert "tests/raspberry_pi/test_web.py" in targets
    assert not any("logbook" in target for target in targets + validation.dashboard_targets(plan))


def test_independent_pi_domains_union_checks_and_shared_test_ownership():
    thingspeak = validation.select(["Raspberry.Pi/pendulum_pi/thingspeak.py"])
    time_health = validation.select(["Raspberry.Pi/pendulum_pi/time_health.py"])
    combined = validation.select(["Raspberry.Pi/pendulum_pi/thingspeak.py",
                                  "Raspberry.Pi/pendulum_pi/time_health.py"])
    for targets in (validation.selected_python_targets, validation.dashboard_targets):
        assert set(targets(combined)) == set(targets(thingspeak)) | set(targets(time_health))
        assert len(targets(combined)) == len(set(targets(combined)))
    shared = validation.select(["tests/raspberry_pi/test_results.py"])
    assert {"analysis-contracts", "pi-thingspeak"} <= set(shared["components"])


def test_registry_can_add_an_independent_domain_without_selector_special_cases(monkeypatch):
    monkeypatch.setitem(validation.COMPONENTS, "synthetic-domain", dict(
        paths=("Raspberry.Pi/pendulum_pi/synthetic.py",), prefixes=("synthetic-domain/",),
        requires=("web-assets",), python=("tests/raspberry_pi/test_display.py",), dashboard=()))
    for source in ("Raspberry.Pi/pendulum_pi/synthetic.py", "synthetic-domain/runtime.py"):
        plan = validation.select([source])
        assert set(plan["components"]) == {"synthetic-domain", "web-assets"}
        assert not plan["suites"] and not plan["nano"]
        assert set(validation.selected_python_targets(plan)) == {
            "tests/raspberry_pi/test_display.py", "tests/raspberry_pi/test_web.py"}


def run_cli(*args, check=True):
    return subprocess.run([
        sys.executable, str(Path(validation.__file__)), *args,
    ], cwd=validation.ROOT, capture_output=True, text=True, check=check)


def test_cli_component_plan_and_github_output_replay(tmp_path):
    output = tmp_path / "github-output"
    result = run_cli("--components", "logbook-ui", "--plan", "--github-output", str(output))
    plan = json.loads(result.stdout)
    fields = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert fields["python"] == "true"
    assert fields["suites"] == ""
    assert fields["dashboard"] == "true" and fields["nano"] == "false"
    replay = json.loads(run_cli("--selection-json", fields["selection"], "--plan").stdout)
    assert replay["commands"] == plan["commands"]
    assert set(json.loads(fields["selection"])["components"]) == set(plan["components"])


@pytest.mark.parametrize("args", [
    ("--components", "missing-component"),
    ("--selection-json", '{"components":["../../bad.py"]}'),
    ("--suites", "missing-suite"),
])
def test_cli_invalid_selection_is_rejected_without_running_checks(args):
    result = run_cli(*args, "--plan", check=False)
    assert result.returncode != 0
    assert not result.stdout


def init_history(root):
    git(root, "init", "-q")
    git(root, "config", "user.name", "Validation fixture")
    git(root, "config", "user.email", "validation@example.invalid")
    return commit_file(root, "initial.txt", "initial")


def commit_file(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n")
    git(root, "add", "--", name)
    git(root, "commit", "-qm", content)
    return git(root, "rev-parse", "HEAD")


def test_exact_git_comparison_covers_every_commit_in_push(tmp_path):
    base = init_history(tmp_path)
    commit_file(tmp_path, LOGBOOK_UI, "first push commit")
    head = commit_file(tmp_path, LOGBOOK_BACKEND, "second push commit")
    assert validation.git_paths(base, head, False, root=tmp_path, comparison="exact") == [
        LOGBOOK_BACKEND, LOGBOOK_UI]


def test_merge_candidate_uses_merged_tree_and_includes_resolution(tmp_path):
    initial = init_history(tmp_path)
    git(tmp_path, "checkout", "-qb", "feature")
    feature = commit_file(tmp_path, LOGBOOK_UI, "feature")
    git(tmp_path, "checkout", "-qb", "base", initial)
    base = commit_file(tmp_path, "base-only.py", "base advance")
    git(tmp_path, "merge", "--no-ff", "--no-commit", feature)
    # A synthetic merge-time resolution can add a path absent on either parent.
    (tmp_path / "resolved.py").write_text("resolution\n")
    git(tmp_path, "add", "resolved.py")
    git(tmp_path, "commit", "-qm", "merged resolution")
    head = git(tmp_path, "rev-parse", "HEAD")
    assert validation.git_paths(base, head, False, root=tmp_path, comparison="merge-candidate") == [
        LOGBOOK_UI, "resolved.py"]
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        validation.git_paths(initial, head, False, root=tmp_path, comparison="merge-candidate")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        validation.git_paths(initial, feature, False, root=tmp_path, comparison="merge-candidate")


@pytest.mark.parametrize("base", ["0" * 40, "refs/heads/nonexistent-validation-safety-fixture"])
def test_exact_cli_missing_push_base_falls_back_to_full(base):
    result = run_cli("--base", base, "--head", "HEAD", "--comparison", "exact", "--plan")
    plan = json.loads(result.stdout)
    assert plan["suites"] == list(validation.SUITES)
    assert plan["dashboard_all"] and plan["nano"]
    assert "Cannot determine changed paths" in plan["reason"]


def test_self_contained_browser_inventory_accounts_for_every_test_script():
    scripts = {str(p.relative_to(validation.ROOT)) for suffix in ("*.js", "*.cjs")
               for p in (validation.ROOT / "tests").rglob("test_" + suffix)
               if "uno_r4" not in p.parts}
    assert scripts == set(validation.dashboard_targets(validation.full_plan("inventory"))) | set(validation.ARTIFACT_BROWSER_SCRIPTS)


def test_gpsd_and_platform_requirements_follow_selected_python_tests():
    plan = validation.make_plan(components=["pi-time-health"])
    assert validation.includes_python_test(plan, validation.GPSD_TEST)
    assert not validation.macos_targets(plan)
    broad = validation.full_plan("full")
    assert validation.includes_python_test(broad, validation.GPSD_TEST)
    assert validation.macos_targets(broad) == list(validation.MACOS_TESTS)
    assert validation.commands(broad, "macos")[0][-1] == validation.MACOS_TESTS[0]


@pytest.mark.parametrize("path,required,excluded", [
    ("tests/test_gnss_controller.py", "tests/test_gnss_controller.py", "tests/test_analysis.py"),
    ("tests/firmware_helpers.py", "tests/test_build_identity.py", "tests/test_suite.py"),
    ("pendulum_analysis/review/phase_history.py", "tests/pooled_review", "tests/raspberry_pi"),
    ("pendulum_analysis/pps/firmware_parity.py", "tests/test_firmware_parity.py", "tests/raspberry_pi"),
    ("pendulum_analysis/historical_cli.py", "tests/test_analysis.py", "tests/raspberry_pi"),
    ("tests/golden/short/example.csv", "tests/test_analysis.py", "tests/raspberry_pi"),
    ("tests/fixtures/nano_capture/recording.txt", "tests/test_nano_capture.py", "tests/raspberry_pi"),
    ("Raspberry.Pi/pendulum_pi/static/cycle.js", "tests/raspberry_pi/test_web.py", "tests/raspberry_pi"),
])
def test_narrow_groups_keep_named_oracles_without_unrelated_directories(path, required, excluded):
    plan = validation.select([path])
    targets = validation.selected_python_targets(plan)
    assert required in targets
    assert excluded not in targets
    assert not plan["nano"]


@pytest.mark.parametrize("path,targets,nano", [
    ("scripts/doc_audit.py", ["tests/test_doc_audit.py", "tests/test_markdown_tables.py"], False),
    ("scripts/markdown_tables.py", ["tests/test_doc_audit.py", "tests/test_markdown_tables.py"], False),
    ("tests/test_doc_audit.py", ["tests/test_doc_audit.py", "tests/test_markdown_tables.py"], False),
    ("tools/render_prepared_response.py", ["tests/test_render_prepared_response.py"], False),
    ("tools/prepared_response_viewer.js", ["tests/test_render_prepared_response.py"], False),
    ("scripts/nano_validation.py", ["tests/test_nano_validation.py"], True),
    ("tools/derive_pps_utc.py", ["tests/test_derive_pps_utc.py", "tests/test_nano_capture.py"], False),
    ("tools/swing_forecast_replay.py", ["tests/raspberry_pi/test_forecast.py"], False),
    ("tools/install_nano_ide.py", ["tests/test_install_nano_ide.py"], False),
    ("Docs/Nano.Every/boards.local.txt", ["tests/test_install_nano_ide.py"], False),
    ("Docs/Nano.Every/Nano_Every_Setup.md", ["tests/test_install_nano_ide.py"], False),
    ("tools/nano_buffer_diagnostics.py", ["tests/test_buffer_diagnostics.py"], False),
])
def test_support_scripts_select_their_own_checks(path, targets, nano):
    plan = validation.select([path])
    assert validation.selected_python_targets(plan) == targets
    assert not plan["dashboard"]
    assert plan["nano"] is nano
    assert not validation.macos_targets(plan)


@pytest.mark.parametrize("path", ["tools/build_nano.py", "tools/nano_core_overlay.py", "tools/nano_build_options.py"])
def test_board_tooling_keeps_host_consumers_and_linked_builds(path):
    plan = validation.select([path])
    assert plan["nano"] and "firmware" in plan["suites"]
    assert "tests/raspberry_pi/test_web.py" in validation.selected_python_targets(plan)
    assert "historical" not in plan["suites"] and "pi" not in plan["suites"]
    if path == "tools/nano_build_options.py":
        assert "tests/test_nano_validation.py" in validation.selected_python_targets(plan)


def test_platform_job_only_follows_full_or_platform_changes():
    assert not validation.macos_targets(validation.make_plan(components=["pi"]))
    for path in ("Raspberry.Pi/deploy/install-backup-schedule.py",
                 "Raspberry.Pi/deploy/macos-backup-run.py", *validation.MACOS_TESTS):
        platform = validation.select([path])
        assert validation.macos_targets(platform) == list(validation.MACOS_TESTS)
        assert not platform["nano"] and not platform["dashboard"]


def test_python_suite_partition_keeps_every_flat_test_discoverable():
    groups = {suite: set(validation.python_targets([suite])) for suite in validation.SUITES}
    flat = {str(path.relative_to(validation.ROOT)) for path in (validation.ROOT / "tests").glob("test_*.py")}
    assert flat <= set().union(*groups.values())
    for suite in ("firmware", "capture", "historical", "tooling"):
        assert not groups[suite] & groups["analysis"]


@pytest.mark.parametrize("path", ["pendulum_analysis/defaults.yaml", "pendulum_analysis/profiles/generic.yaml",
                                 "pendulum_analysis/manifest.py", "pendulum_analysis/io.py",
                                 "pendulum_analysis/pps/core.py",
                                 "examples/synthetic/PCSW.CSV"])
def test_shared_historical_resources_keep_legacy_render_regressions(path):
    assert "tests/test_analysis.py" in validation.selected_python_targets(validation.select([path]))


def test_capture_compatibility_survives_analysis_and_protocol_changes():
    for path in ("pendulum_analysis/suite/clock.py", "Raspberry.Pi/pendulum_pi/protocol.py",
                 "Raspberry.Pi/pendulum_pi/recording.py"):
        assert "tests/test_nano_capture.py" in validation.selected_python_targets(validation.select([path]))


def test_uart_harness_is_deferred_only_when_another_selected_job_owns_it():
    plan = validation.full_plan("test")
    deselect = "--deselect=tests/test_uart_diagnostics.py::test_uart_diagnostics_core"
    assert deselect in validation.commands(plan, None)[0]
    assert deselect not in validation.commands(plan, "python")[0]
    assert deselect in validation.commands(plan, "python", defer_board_host=True)[0]
    host = validation.make_plan(components=["firmware-host"])
    assert deselect not in validation.commands(host, "python", defer_board_host=True)[0]


@pytest.mark.parametrize("path", ["tests/test_new_browser.cjs", "tests/test_new_browser.js",
                                 "tests/raspberry_pi/test_new_browser.cjs",
                                 "tests/pooled_review/test_new_browser.cjs",
                                 "tests/pooled_review/test_new_browser.js"])
def test_new_browser_tests_select_full_inventory_and_execution_checks(path):
    plan = validation.select([path])
    assert plan["suites"] == list(validation.SUITES)
    assert plan["dashboard_all"]


def test_capture_changes_keep_identity_replay_contract():
    plan = validation.select(["tools/nano_capture.py"])
    assert "tests/test_build_identity.py" in validation.selected_python_targets(plan)
    assert not plan["nano"]


@pytest.mark.parametrize("name", ["test_capture_dataset.py", "test_new_feature.py"])
def test_new_flat_python_tests_discover_themselves_before_source_prefixes(tmp_path, name):
    path = tmp_path / "tests" / name
    path.parent.mkdir()
    path.write_text("def test_new_case():\n    assert True\n")
    plan = validation.select(["tests/" + name])
    assert "tests/" + name in validation.selected_python_targets(plan, root=tmp_path)
