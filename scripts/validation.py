#!/usr/bin/env python3
"""Shared, conservative validation selection for local changes and CI."""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
# Self-contained JavaScript checks live beside their Python and browser consumers.
# The explorer check requires a generated report and belongs to artifact acceptance.
ARTIFACT_BROWSER_SCRIPTS = ("tests/pooled_review/test_explorer_data.js",)
MACOS_TESTS = ("tests/raspberry_pi/test_backup_schedule.py",)
GPSD_TEST = "tests/raspberry_pi/test_gpsd_nmea_integration.py"
try:
    from .components import (
        COMPONENTS, SUITES, TOOL_TESTS, FIRMWARE_TESTS, HISTORICAL_TESTS, CAPTURE_TESTS,
        REVIEW_BROWSER_TESTS, expand_components, source_owners, validation_owners,
    )
except ImportError:  # Direct invocation: python scripts/validation.py.
    from components import (
        COMPONENTS, SUITES, TOOL_TESTS, FIRMWARE_TESTS, HISTORICAL_TESTS, CAPTURE_TESTS,
        REVIEW_BROWSER_TESTS, expand_components, source_owners, validation_owners,
    )

BROWSER_SCRIPTS = tuple(script for script in REVIEW_BROWSER_TESTS if script.endswith(".js"))


def make_plan(suites=(), components=(), dashboard_all=False, nano=False,
              reason="Explicit validation selection") -> dict:
    if any(suite not in SUITES for suite in suites):
        raise ValueError("Unknown Python suite")
    expanded = expand_components(components)
    all_suites = set(suites)
    for name in expanded:
        all_suites.update(COMPONENTS[name].get("suites", ()))
    if all_suites - set(SUITES):
        raise ValueError("Component declares an unknown Python suite")
    dashboard_all = dashboard_all or any(COMPONENTS[name].get("dashboard_all", False) for name in expanded)
    nano = nano or any(COMPONENTS[name].get("nano", False) for name in expanded)
    return dict(suites=[suite for suite in SUITES if suite in all_suites], components=expanded,
                dashboard_all=dashboard_all,
                dashboard=dashboard_all or any(COMPONENTS[name]["dashboard"] for name in expanded),
                nano=nano, reason=reason, reasons=[])


def full_plan(reason: str) -> dict:
    return make_plan(suites=SUITES, dashboard_all=True, nano=True, reason=reason)


def select(paths: list[str]) -> dict:
    components = set()
    reasons = []
    for name in paths:
        path = PurePosixPath(name)
        # This tree is historical reference, including its old test runner.
        if name.startswith(("Uno.R4.Deprecated/", "tests/uno_r4/", "Docs/Uno.R4.Deprecated/")):
            reasons.append(dict(path=name, reason="Historical Uno: documentation audits only"))
            continue
        # A Pi environment change needs all Pi consumers, but cannot change the
        # Nano compiler or offline analysis package's dependency environment.
        if name in {"Raspberry.Pi/pyproject.toml", "tests/raspberry_pi/conftest.py"} or (
            name.startswith("Raspberry.Pi/") and (path.name == "conftest.py" or
                path.name.startswith("requirements") or path.suffix == ".lock")
        ):
            components.add("pi")
            reasons.append(dict(path=name, reason="Pi dependencies/fixtures: all Pi and browser checks"))
            continue
        if name.startswith(".github/") or name in {
            "scripts/components.py", "scripts/validation.py",
            "pyproject.toml", ".gitignore", ".gitattributes",
            "pytest.ini", "setup.cfg", "tox.ini", "conftest.py",
        } or path.name == "conftest.py" or path.name.startswith("requirements") or path.suffix == ".lock":
            plan = full_plan("Validation, dependencies or shared configuration changed")
            plan["reasons"] = [*reasons, dict(path=name, reason=plan["reason"])]
            return plan
        aliases = validation_owners(name)
        if not aliases and (path.suffix.lower() in {".md", ".rst"}
                            or (path.suffix.lower() == ".txt" and not name.startswith("tests/"))):
            reasons.append(dict(path=name, reason="Documentation audits only"))
            continue  # Repository-wide documentation checks always run.
        # Check new test scripts before prefix aliases: a directory's existing
        # group cannot implicitly register another executable browser check.
        registered_browser = {target for definition in COMPONENTS.values()
                              for target in definition["dashboard"]} | set(ARTIFACT_BROWSER_SCRIPTS)
        if (name.startswith("tests/") and path.name.startswith("test_")
                and path.suffix in {".js", ".cjs"} and name not in registered_browser):
            plan = full_plan(f"Unregistered browser check: {name}")
            plan["reasons"] = [*reasons, dict(path=name, reason=plan["reason"])]
            return plan
        if aliases:
            components.update(aliases)
            reasons.append(dict(path=name, components=expand_components(aliases),
                                reason="Declared validation group and contract consumers"))
            continue
        owners = [component for component, definition in COMPONENTS.items()
                  if name in (*definition["paths"], *definition["python"], *definition["dashboard"])]
        if owners:
            components.update(owners)
            reasons.append(dict(path=name, components=expand_components(owners),
                                reason="Component and declared consumer checks"))
            continue
        if name.startswith("tests/") and path.suffix in {".js", ".cjs"}:
            plan = full_plan(f"Unregistered browser check: {name}")
            plan["reasons"] = [*reasons, dict(path=name, reason=plan["reason"])]
            return plan
        if name.startswith("tests/") and not name.startswith(("tests/raspberry_pi/", "tests/firmware/")) and (
            len(path.parts) > 2 or (path.name.endswith("_test.py") and not path.name.startswith("test_"))
        ):
            # Prefix ownership must not hide a new nested test directory from
            # the flat legacy analysis test group. Full discovery is recursive.
            plan = full_plan(f"New test layout: {name}")
            plan["reasons"] = [*reasons, dict(path=name, reason=plan["reason"])]
            return plan
        if (len(path.parts) == 2 and path.parts[0] == "tests" and path.suffix == ".py"
                and path.name.startswith("test_")):
            # Unregistered flat tests must discover themselves even when their
            # names happen to match a source component's prefix.
            components.add("analysis-python")
            reasons.append(dict(path=name, reason="Discover unregistered Python test"))
            continue
        prefix_owners = source_owners(name)
        if prefix_owners:
            components.update(prefix_owners)
            reasons.append(dict(path=name, components=expand_components(prefix_owners),
                                reason="Conservative subsystem and declared consumer checks"))
            continue
        if name.startswith("tests/raspberry_pi/"):
            if path.suffix == ".cjs":
                components.add("dashboard")
            else:
                components.add("pi-python")
        elif name.startswith("tests/"):
            components.add("analysis-python")
        elif name.startswith(("Hardware/", "workbench/")):
            reasons.append(dict(path=name, reason="Separate hardware/research acceptance; documentation audits only"))
            continue  # These have separate, explicit hardware/research acceptance.
        else:
            plan = full_plan(f"Unclassified path: {name}")
            plan["reasons"] = [*reasons, dict(path=name, reason=plan["reason"])]
            return plan
        reasons.append(dict(path=name, reason="Conservative subsystem checks"))
    plan = make_plan(components=components, reason="Selected from changed paths")
    plan["reasons"] = reasons
    return plan


def git_paths(base: str, head: str, working: bool, root: Path = ROOT,
              comparison: str = "merge-base") -> list[str]:
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE)

    # Resolve user-supplied refs before using them in revision expressions.
    base_sha = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
    head_sha = git("rev-parse", "--verify", "--end-of-options", head + "^{commit}").decode().strip()
    if comparison == "merge-candidate":
        parents = git("rev-list", "--parents", "-n", "1", head_sha).decode().split()[1:]
        if len(parents) != 2 or parents[0] != base_sha:
            raise ValueError("Checkout is not a two-parent merge candidate based on the selected PR base")
    elif comparison not in {"merge-base", "exact"}:
        raise ValueError(f"Unknown comparison mode: {comparison}")
    revision_args = [f"{base_sha}...{head_sha}"] if comparison == "merge-base" else [base_sha, head_sha]
    data = git("diff", "--name-only", "--no-renames", "-z", *revision_args, "--")
    if working:
        data += git("diff", "--name-only", "--no-renames", "-z", "HEAD", "--")
        data += git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(p.decode("utf-8", "surrogateescape") for p in data.split(b"\0") if p))


def python_targets(suites: list[str], root: Path = ROOT) -> list[str]:
    if set(suites) == set(SUITES):
        # Let pytest discover future maintained subdirectories and both filename
        # conventions. Its configuration explicitly excludes historical Uno.
        return ["tests", *(["publication/tests"] if (root / "publication/tests").is_dir() else [])]
    targets = []
    if "analysis" in suites:
        targets.extend(str(p.relative_to(root)) for p in sorted((root / "tests").glob("test_*.py"))
                       if p.name not in TOOL_TESTS | FIRMWARE_TESTS | HISTORICAL_TESTS | CAPTURE_TESTS)
        if (root / "tests/pooled_review").is_dir():
            targets.append("tests/pooled_review")
    for suite, names in (("firmware", FIRMWARE_TESTS), ("capture", CAPTURE_TESTS), ("historical", HISTORICAL_TESTS)):
        if suite in suites:
            targets.extend(f"tests/{name}" for name in sorted(names) if (root / "tests" / name).is_file())
    if "tooling" in suites:
        targets.extend(f"tests/{name}" for name in sorted(TOOL_TESTS) if (root / "tests" / name).is_file())
    if "pi" in suites:
        targets.append("tests/raspberry_pi")
    if "publication" in suites and (root / "publication/tests").is_dir():
        targets.append("publication/tests")
    return targets


def selected_python_targets(plan: dict, root: Path = ROOT) -> list[str]:
    targets = python_targets(plan["suites"], root)
    targets.extend(target for name in plan["components"] for target in COMPONENTS[name]["python"])
    # A broad directory already discovers its component's tests. Do not collect
    # the same file again when a change touches both broad and narrow paths.
    unique = list(dict.fromkeys(targets))
    return [target for target in unique if not any(
        PurePosixPath(other) in PurePosixPath(target).parents for other in unique)]


def dashboard_targets(plan: dict, root: Path = ROOT) -> list[str]:
    if plan["dashboard_all"]:
        return sorted([str(path.relative_to(root)) for path in (root / "tests").rglob("test_*.cjs")
                       if "uno_r4" not in path.parts] + [script for script in BROWSER_SCRIPTS if (root / script).is_file()])
    return sorted({target for name in plan["components"] for target in COMPONENTS[name]["dashboard"]})


def includes_python_test(plan: dict, test: str) -> bool:
    path = PurePosixPath(test)
    return any(PurePosixPath(target) == path or PurePosixPath(target) in path.parents
               for target in selected_python_targets(plan))


def macos_targets(plan: dict) -> list[str]:
    selected = "pi-platform" in plan["components"] or set(plan["suites"]) == set(SUITES)
    return [test for test in MACOS_TESTS if selected and includes_python_test(plan, test)]


def selection_json(plan: dict) -> str:
    return json.dumps({key: plan[key] for key in ("suites", "components", "dashboard_all", "nano")},
                      separators=(",", ":"))


def plan_from_selection(value: str) -> dict:
    selection = json.loads(value)
    if not isinstance(selection, dict) or set(selection) != {"suites", "components", "dashboard_all", "nano"}:
        raise ValueError("Selection must contain suites, components, dashboard_all and nano")
    for field in ("suites", "components"):
        if not isinstance(selection[field], list) or any(type(name) is not str for name in selection[field]):
            raise ValueError(f"Selection {field} must be a list of names")
    if any(type(selection[field]) is not bool for field in ("dashboard_all", "nano")):
        raise ValueError("Selection dashboard_all and nano must be booleans")
    return make_plan(**selection, reason="Selection replayed from CI plan")


def commands(plan: dict, only: str | None, junitxml: str | None = None, *, defer_board_host=False) -> list[list[str]]:
    result = []
    targets = selected_python_targets(plan, ROOT)
    if targets and only in (None, "python"):
        # The core-capable board driver owns this check when board validation is selected.
        core = ["--deselect=tests/test_uart_diagnostics.py::test_uart_diagnostics_core"] if plan["nano"] and (only is None or defer_board_host) else []
        result.append([sys.executable, "-m", "pytest", "-q", "-ra", *targets, *core,
                       *([f"--junitxml={junitxml}"] if junitxml else [])])
    if plan["dashboard"] and only in (None, "dashboard"):
        result.extend(["node", target] for target in dashboard_targets(plan, ROOT))
    if only in (None, "docs"):
        result.extend([[sys.executable, "scripts/doc_audit.py"],
                       [sys.executable, "scripts/markdown_tables.py"]])
    if plan["nano"] and only in (None, "nano"):
        result.append([sys.executable, "scripts/nano_validation.py"])
    if only == "macos" and macos_targets(plan):
        result.append([sys.executable, "-m", "pytest", "-q", "-ra", *macos_targets(plan)])
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--full", action="store_true", help="All maintained checks; no Uno")
    mode.add_argument("--suites", help="Comma-separated Python suites from a CI plan")
    mode.add_argument("--components", help="Comma-separated components: " + ", ".join(COMPONENTS))
    mode.add_argument("--selection-json", help="Replay a component/subsystem selection from CI")
    parser.add_argument("--base", default="origin/main", help="Diff from merge base with this ref")
    parser.add_argument("--head", help="Compare this commit, excluding local working changes")
    parser.add_argument("--comparison", choices=("merge-base", "exact", "merge-candidate"),
                        default="merge-base", help="Branch changes, exact trees or a verified PR merge candidate")
    parser.add_argument("--plan", action="store_true", help="Print plan without running checks")
    parser.add_argument("--only", choices=("python", "dashboard", "docs", "nano", "macos"))
    parser.add_argument("--junitxml")
    parser.add_argument("--defer-board-host", action="store_true",
                        help="Split CI only: let the selected Nano job run the UART core harness")
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    if args.full:
        plan = full_plan("Full validation requested")
    elif args.suites is not None:
        suites = args.suites.split(",") if args.suites else []
        if set(suites) - set(SUITES):
            parser.error("Unknown Python suite")
        plan = make_plan(suites=suites, reason="Python suites from CI plan")
    elif args.components is not None:
        try:
            plan = make_plan(components=args.components.split(",") if args.components else [])
        except ValueError as error:
            parser.error(str(error))
    elif args.selection_json is not None:
        try:
            plan = plan_from_selection(args.selection_json)
        except (ValueError, TypeError) as error:
            parser.error(str(error))
    else:
        try:
            paths = git_paths(args.base, args.head or "HEAD", working=args.head is None,
                              comparison=args.comparison)
            plan = select(paths)
            plan["paths"] = paths
        except (subprocess.CalledProcessError, OSError, ValueError) as error:
            plan = full_plan(f"Cannot determine changed paths; running everything ({error})")
        plan["comparison"] = args.comparison
    selected_commands = commands(plan, args.only, args.junitxml, defer_board_host=args.defer_board_host)
    print(json.dumps({**plan, "commands": [shlex.join(c) for c in selected_commands]}, indent=2), flush=True)
    if args.github_output:
        with args.github_output.open("a") as output:
            output.write(f"python={'true' if selected_python_targets(plan) else 'false'}\n")
            output.write(f"suites={','.join(plan['suites'])}\n")
            output.write(f"dashboard={str(plan['dashboard']).lower()}\nnano={str(plan['nano']).lower()}\n")
            output.write(f"gpsd={str(includes_python_test(plan, GPSD_TEST)).lower()}\n")
            output.write(f"macos={str(bool(macos_targets(plan))).lower()}\n")
            output.write(f"selection={selection_json(plan)}\n")
    if args.plan:
        return 0
    for command in selected_commands:
        print("+ " + shlex.join(command), flush=True)
        try:
            subprocess.run(command, cwd=ROOT, check=True)
        except FileNotFoundError:
            print(f"Required tool is missing: {command[0]}", file=sys.stderr)
            return 1
        except subprocess.CalledProcessError as error:
            return error.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
