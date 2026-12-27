"""Shared source ownership and independent validation/deployment contracts."""
import pytest

from scripts import components, validation


def test_validation_reexports_the_shared_registry_and_dependency_expansion():
    assert validation.COMPONENTS is components.COMPONENTS
    assert validation.expand_components is components.expand_components
    expanded = components.expand_components(["pi-web"])
    assert {"pi-web", "pi", "pi-python", "dashboard", "pi-consumers"} <= set(expanded)
    plan = validation.make_plan(components=["pi-web"])
    assert plan["suites"] == ["pi"]
    assert plan["dashboard_all"] and not plan["nano"]
    assert components.COMPONENTS["pi-web"]["deployment"]["services"] == ("web",)


@pytest.mark.parametrize("path,owner", [
    ("Raspberry.Pi/pendulum_pi/static/logbook.js", "logbook-ui"),
    ("Raspberry.Pi/pendulum_pi/static/live.js", "pi-static"),
    ("Raspberry.Pi/pendulum_pi/web.py", "pi-web"),
    ("Raspberry.Pi/pendulum_pi/new_runtime.py", "pi"),
    ("pendulum_analysis/operator_context.py", "pi-runtime-context"),
    ("pendulum_analysis/air_density.py", "pi-runtime-density"),
    ("pendulum_analysis/pps/other.py", "analysis"),
])
def test_exact_source_ownership_precedes_longest_prefix(path, owner):
    assert components.source_owners(path) == [owner]


def test_validation_targets_are_not_source_ownership():
    assert components.source_owners("tests/raspberry_pi/test_web.py") == []
    assert "web-assets" in validation.select(["tests/raspberry_pi/test_web.py"])["components"]


@pytest.mark.parametrize("name", ["pi-web", "pi-static", "pi-history", "pi-runtime-context", "pi-runtime-density"])
def test_narrow_runtime_owners_preserve_broad_validation_consumers(name):
    definition = components.COMPONENTS[name]
    path = (definition["paths"] or (definition["prefixes"][0] + "live.js",))[0]
    expected = ["pi"] if name in {"pi-web", "pi-static", "pi-history"} else ["analysis", "pi"]
    actual = validation.select([path])
    broad = validation.make_plan(components=expected)
    for field in ("suites", "dashboard_all", "dashboard", "nano"):
        assert actual[field] == broad[field]
    assert validation.selected_python_targets(actual) == validation.selected_python_targets(broad)


def test_deployment_services_and_routes_are_closed_sets():
    for definition in components.COMPONENTS.values():
        deployment = definition["deployment"]
        components.route_policy(deployment["route"])
        assert set(deployment["services"]) <= set(components.SERVICE_NAMES)


@pytest.mark.parametrize("owners,route,policy,scopes", [
    (["logbook-ui"], "web", "none", []),
    (["pi-static"], "web", "none", []),
    (["pi-runtime-context"], "analysis-web", "none", []),
    (["logbook"], "analysis-web", "component", ["logbook"]),
    (["pi-web"], "web", "component", ["configuration", "logbook"]),
    (["pi-history"], "web", "full", []),
    (["logbook-ui", "logbook"], "analysis-web", "component", ["logbook"]),
    (["pi-web", "logbook"], "analysis-web", "component", ["configuration", "logbook"]),
    (["logbook-ui"], "full", "full", []),
    ([], "none", "none", []),
    (["unknown"], "web", "full", []),
])
def test_backup_requirements_use_source_owners_only(owners, route, policy, scopes):
    result = components.backup_requirements(owners, route=route)
    assert result["schema"] == 1
    assert result["policy"] == policy
    assert result["scopes"] == scopes
    assert result["max_age_seconds"] == (None if policy == "none" else 3600)


def test_selective_contract_escalation_always_requires_full_recovery():
    assert components.backup_requirements(["logbook-ui"], route="web", force_full=True)["policy"] == "full"


def test_backup_requirements_are_independent_of_owner_iteration_order():
    owners = ["pi-web", "logbook", "pi-history"]
    expected = components.backup_requirements(owners, route="analysis-web")
    assert components.backup_requirements(reversed(owners), route="analysis-web") == expected
    assert components.backup_requirements(set(owners), route="analysis-web") == expected
    assert components.backup_requirements(owners + owners, route="analysis-web") == expected


@pytest.mark.parametrize("rule", [None, {}, {"policy": "unknown", "scopes": ()},
    {"policy": "component", "scopes": ()}, {"policy": "none", "scopes": ("logbook",)},
    {"policy": "component", "scopes": ("arbitrary",)}])
def test_invalid_backup_contract_fails_closed(monkeypatch, rule):
    monkeypatch.setitem(components.COMPONENTS["pi-static"], "backup", rule)
    result = components.backup_requirements(["pi-static"], route="web")
    assert result["policy"] == "full"
    assert result["scopes"] == []


def test_fixed_scope_registry_has_bounded_recovery_contracts():
    assert set(components.BACKUP_SCOPES) == {"configuration", "logbook"}
    logbook = components.BACKUP_SCOPES["logbook"]
    assert logbook["kind"] == "sqlite" and logbook["allow_absent"] is True
    assert logbook["versions"] == (0, 1)
    assert set(logbook["tables"]) == {"logbook_events", "logbook_revisions", "logbook_runtime"}
    config = components.BACKUP_SCOPES["configuration"]
    assert config["kind"] == "json" and config["allow_absent"] is False


def test_validation_aliases_do_not_reassign_runtime_deployment_ownership():
    # Narrowing a check cannot change the established restart/backup route.
    for source, owner in (("Raspberry.Pi/pendulum_pi/static/cycle.js", "pi-static"),
                          ("Raspberry.Pi/pendulum_pi/static/motion.js", "pi-static"),
                          ("pendulum_analysis/review/phase_history.py", "analysis"),
                          ("Raspberry.Pi/deploy/install-backup-schedule.py", "pi")):
        assert components.validation_owners(source)
        assert components.source_owners(source) == [owner]
    assert components.source_owners("tools/build_nano.py") == []


def test_composable_routes_are_canonical_and_exclude_unapproved_targets():
    from itertools import combinations
    import pytest

    for count in range(len(components.SELECTIVE_ORDER) + 1):
        for selected in combinations(components.SELECTIVE_ORDER, count):
            name = components.route_name(reversed(selected))
            assert components.route_policy(name)["targets"] == selected
    assert components.route_name({"web", "analyze", "motion"}) == "analysis-web-motion"
    for invalid in ("raw", "raw-web", "web-web", "web-analyze", "analyze-web", "full-web", ""):
        with pytest.raises(ValueError):
            components.route_policy(invalid)
