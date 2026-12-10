"""Run CI decision shells locally with synthetic job results and a fake planner."""
import os
from pathlib import Path
import re
import subprocess

import pytest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/validation.yml"
COMPONENTS = ("PYTHON", "DASHBOARD", "NANO", "MACOS")


def workflow_run_block(job, step):
    """Read a named step's literal run block from this workflow's simple layout."""
    lines = WORKFLOW.read_text().splitlines()
    job_start = lines.index(f"  {job}:") + 1
    job_end = next(
        (index for index in range(job_start, len(lines))
         if lines[index].startswith("  ") and not lines[index].startswith("   ")
         and lines[index].strip()), len(lines)
    )
    step_start = lines.index(f"      - name: {step}", job_start, job_end) + 1
    step_end = next(
        (index for index in range(step_start, job_end)
         if lines[index].startswith("      - ")), job_end
    )
    block_start = lines.index("        run: |", step_start, step_end) + 1
    block_end = next(
        (index for index in range(block_start, step_end)
         if lines[index].strip() and not lines[index].startswith("          ")),
        step_end,
    )
    script = "\n".join(line[10:] for line in lines[block_start:block_end])
    assert script.strip(), f"Empty run block for {job}/{step}"
    return script + "\n"


def run_shell(script, env, cwd):
    # GitHub's default Linux shell exits on failed commands. Leave pipefail to
    # the selector itself so the pipeline failure test verifies that protection.
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", script],
        env={**os.environ, **env}, cwd=cwd, capture_output=True, text=True,
    )


def aggregate_result(tmp_path, overrides=None, missing=()):
    env = {"CHANGES": "success", "DOCS_RESULT": "success"}
    for component in COMPONENTS:
        env[f"{component}_SELECTED"] = "false"
        env[f"{component}_RESULT"] = "skipped"
    env.update(overrides or {})
    for key in missing:
        env.pop(key, None)
    # Avoid any externally supplied CI-like variables filling a missing result.
    inherited = {key: value for key, value in os.environ.items() if key not in missing}
    script = workflow_run_block("validation", "Require successful selected checks")
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", script],
        env={**inherited, **env}, cwd=tmp_path, capture_output=True, text=True,
    )


def test_aggregate_accepts_docs_only_with_unselected_jobs_skipped(tmp_path):
    assert aggregate_result(tmp_path).returncode == 0


def test_aggregate_accepts_all_selected_jobs_succeeding(tmp_path):
    env = {}
    for component in COMPONENTS:
        env[f"{component}_SELECTED"] = "true"
        env[f"{component}_RESULT"] = "success"
    assert aggregate_result(tmp_path, env).returncode == 0


@pytest.mark.parametrize("component", COMPONENTS)
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_aggregate_rejects_selected_job_without_success(tmp_path, component, result):
    assert aggregate_result(tmp_path, {
        f"{component}_SELECTED": "true", f"{component}_RESULT": result,
    }).returncode != 0


@pytest.mark.parametrize("component", COMPONENTS)
def test_aggregate_rejects_missing_selected_job_result(tmp_path, component):
    assert aggregate_result(
        tmp_path, {f"{component}_SELECTED": "true"},
        missing=(f"{component}_RESULT",),
    ).returncode != 0


@pytest.mark.parametrize("required", ["CHANGES", "DOCS_RESULT"])
@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_aggregate_rejects_planning_or_documentation_failure(tmp_path, required, result):
    assert aggregate_result(tmp_path, {required: result}).returncode != 0


@pytest.mark.parametrize("component", COMPONENTS)
@pytest.mark.parametrize("result", ["success", "failure", "cancelled", ""])
def test_aggregate_rejects_unexpected_unselected_job_state(tmp_path, component, result):
    assert aggregate_result(tmp_path, {f"{component}_RESULT": result}).returncode != 0


def selector_result(tmp_path, event, planner_exit=0):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    planner = fake_bin / "python3"
    planner.write_text(
        '#!/bin/sh\n'
        'printf \'%s\\n\' "$@" > "$PLANNER_ARGS"\n'
        'printf \'%s\\n\' \'{"synthetic_plan": true}\'\n'
        'exit "$PLANNER_EXIT"\n'
    )
    planner.chmod(0o755)
    env = {
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "EVENT": event,
        "PR_BASE": "synthetic-pr-base",
        "PUSH_BASE": "synthetic-before",
        "GITHUB_SHA": "synthetic-tested-merge-or-push-sha",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "PLANNER_ARGS": str(tmp_path / "planner-args"),
        "PLANNER_EXIT": str(planner_exit),
    }
    result = run_shell(
        workflow_run_block("changes", "Select checks for the tested revision"),
        env, tmp_path,
    )
    args = (tmp_path / "planner-args").read_text().splitlines()
    return result, args


@pytest.mark.parametrize("event,comparison", [
    ("pull_request", ["--base", "synthetic-pr-base", "--head",
                      "synthetic-tested-merge-or-push-sha", "--comparison", "merge-candidate"]),
    ("push", ["--base", "synthetic-before", "--head",
              "synthetic-tested-merge-or-push-sha", "--comparison", "exact"]),
    ("schedule", ["--full"]),
    ("workflow_dispatch", ["--full"]),
])
def test_selector_dispatches_for_the_tested_revision(tmp_path, event, comparison):
    result, args = selector_result(tmp_path, event)
    assert result.returncode == 0, result.stderr
    assert args == [
        "scripts/validation.py", *comparison, "--plan", "--github-output",
        str(tmp_path / "outputs"),
    ]
    assert (tmp_path / "summary").read_text() == (tmp_path / "validation-plan.json").read_text()


@pytest.mark.parametrize("event", ["pull_request", "push", "schedule", "workflow_dispatch"])
def test_selector_pipeline_preserves_planner_failure(tmp_path, event):
    result, _ = selector_result(tmp_path, event, planner_exit=23)
    assert result.returncode == 23
    assert (tmp_path / "validation-plan.json").read_text()
    assert not (tmp_path / "summary").exists()


def test_concurrency_keeps_every_push_range_and_only_supersedes_pr_runs():
    # This is a workflow configuration contract: GitHub evaluates expressions,
    # while the shell tests above exercise the commands that run afterward.
    block = WORKFLOW.read_text().split("\nconcurrency:\n", 1)[1].split("\njobs:", 1)[0]
    values = dict(
        line.strip().split(": ", 1) for line in block.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )
    # A run_id suffix avoids GitHub's single-pending-run replacement even when
    # cancel-in-progress is false. Event names isolate weekly/manual/PR runs.
    assert values == {
        "group": "validation-${{ github.workflow }}-${{ github.event_name }}-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }


def test_nano_job_delegates_all_profiles_to_the_shared_driver():
    nano_job = WORKFLOW.read_text().split("\n  nano:\n", 1)[1].split("\n  macos:\n", 1)[0]
    assert "matrix:" not in nano_job
    compile_script = workflow_run_block("nano", "Compile and retain flash/SRAM report")
    assert "python3 scripts/validation.py --full --only nano" in compile_script
    assert "build/nano-every/*/nano-build-manifest.json" in nano_job


def test_gpsd_setup_and_required_test_are_selected_together():
    source = WORKFLOW.read_text()
    for name in ("Install gpsd for shared GNSS stream integration", "Allow read-only simulated GPS device"):
        step = source.split("      - name: " + name + "\n", 1)[1].split("      - ", 1)[0]
        assert "if: needs.changes.outputs.gpsd == 'true'" in step
    assert "PENDULUM_REQUIRE_GPSD: ${{ needs.changes.outputs.gpsd }}" in source




def test_all_checkouts_keep_default_tested_revision_including_pr_merge():
    checkouts = re.findall(
        r"^      - uses: actions/checkout@[^\n]+\n(?:(?: {8}[^\n]*|)\n)*",
        WORKFLOW.read_text(), re.MULTILINE,
    )
    assert len(checkouts) == 6
    # With no explicit ref, checkout uses the triggering SHA, which is the
    # synthetic merge revision for pull_request. Every job must test that SHA.
    for checkout in checkouts:
        assert not re.search(r"^\s+ref:", checkout, re.MULTILINE), checkout
    assert "          fetch-depth: 0" in checkouts[0]


def test_nano_summary_includes_available_reports_even_after_failure():
    source = WORKFLOW.read_text()
    block = source.split("      - name: Summarize available Nano reports\n", 1)[1].split("      - uses:", 1)[0]
    assert "if: always()" in block
    assert "for report in build/validation/*.txt" in block
    assert "--only python --defer-board-host" in source
