#!/usr/bin/env python3
"""Plan component updates; explicitly execute an established activation contract."""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from component_deployment import (describe_actions, route_policy, fingerprint, installed_state,
                                  plan_deployment, release_path, _registry)
from backup_rules import check_recovery, recovery_status
from bus_guard import UNIT as I2C_RECOVERY_UNIT
from raw_release import RAW_UNIT, capture_change, capture_gap, raw_inputs_changed, systemd_property
from release_manifest import verify
import recorder_release
import recording_guard
import deployment_history
from source_revision import source_revision

DEPLOY = Path(__file__).resolve().parent
ROOT = Path('/opt/pendulum')
CONFIG = Path('/var/lib/pendulum/config.json')
UNITS = Path('/etc/systemd/system')


def backend(name):
    spec = importlib.util.spec_from_file_location('_component_' + name, DEPLOY / ('activate-' + name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def standalone_web(plan):
    # The shared activator also validates previously redirected workers against
    # their own release, even if the current request changes only the web UI.
    return plan['route'] == 'web' and all(
        plan.get('service_revisions', {}).get(name) == plan.get('producer_revision')
        for name in ('thingspeak', 'storage', 'analyze', 'acquire'))


def source_contract(plan, state, release, candidate):
    """Planning metadata never expands an existing activator's permissions."""
    try:
        if standalone_web(plan):
            backend('web').compatible(state['active']['web'], candidate)
        elif plan['route'] == 'analysis-web' and 'releases' not in state:
            activator = backend('logbook')
            activator.compatible(state['producer'], candidate)
            activator.analysis_contract(state['producer_release'], release, state['producer'], candidate)
        elif plan['route'] not in {'none', 'full'}:
            backend('logbook').component_contract(plan['route'], state, release, candidate)
    except (ValueError, KeyError, OSError, SyntaxError) as error:
        # Report a broader requirement; activation below requires the caller to
        # explicitly name the planned route, so this cannot silently widen scope.
        require_full(plan, 'Selective contract rejected: ' + str(error))
    plan['contract_status'] = {
        'none': 'verified_inventory_match', 'full': 'full_installer_required',
    }.get(plan['route'], 'source_compatible_live_preflight_required')
    return finalize_plan(plan)


def require_full(plan, reason):
    plan.update(route='full', restart_services=list(route_policy('full')['restarts']),
                protected_services=[], capture_interruption=True, contract_status='full_installer_required')
    plan['full_reasons'] = sorted({*plan['full_reasons'], reason})


def finalize_plan(plan):
    plan['backup_requirements'] = _registry.backup_requirements(plan.get('components', ()), route=plan['route'])
    plan['backup_policy'] = plan['backup_requirements']['policy']
    describe_actions(plan)
    plan.pop('plan_id', None)
    plan['plan_id'] = fingerprint(plan)
    return plan


def report_capture_mode(plan, mode):
    if mode != 'preserve' and plan['route'] != 'full':
        require_full(plan, 'Raw capture lifecycle change requires the full installer')
    plan['capture_mode'] = mode
    plan['capture_interruption'] = capture_gap(mode)
    if mode == 'preserve' and plan['route'] == 'full':
        plan['restart_services'].remove('raw')
        plan['protected_services'] = ['raw']
    return finalize_plan(plan)


def backup_next_step(requirements, status):
    """Describe the operator action for recovery without capturing anything."""
    policy = requirements['policy']
    if policy == 'none':
        return {'action': 'no_backup_required'}
    if status['status'] == 'ready':
        return {'action': 'reuse_verified_receipts'}
    argv = [
        'python3', 'Raspberry.Pi/deploy/backup_client.py',
        '--host', 'YOUR_SSH_ACCOUNT@YOUR_PI',
        '--destination', '/PATH/TO/Backups/Pendulum0',
        '--password-file', '/PRIVATE/PATH/pendulum-backup.key',
    ]
    if policy == 'component':
        argv.extend(['--scopes', ','.join(requirements['scopes'])])
    argv.append('--publish-receipt')
    return {'action': 'capture_backup', 'run_on': 'backup_computer', 'argv': argv}


def live_plan(release, revision):
    state = installed_state(root=ROOT, config=CONFIG, units=UNITS, verify=verify)
    candidate = verify(release, revision)
    if 'releases' in state:
        current = recorder_release.compare_active(state)
        sources = dict(state['releases'], producer=state['producer_release'], candidate=release)
        for service in recorder_release.RECORDERS:
            if current.get(service) is state['producer']:
                sources[service] = state['producer_release']
        plan = plan_deployment(state['producer'], candidate, current, source_releases=sources)
        for service, actual in state['active'].items():
            plan['service_revisions'][service] = actual['source_revision']
            plan['inventory_fingerprints'][service] = fingerprint(actual)
        for reason in plan['reasons']:
            reason['current_revision'] = plan['service_revisions'][reason['service']]
    else:
        plan = plan_deployment(state['producer'], candidate, state['active'])
    plan = source_contract(plan, state, release, candidate)
    receiver_only = False
    if 'releases' in state:
        settings = read_manifest(release / 'config.json')
        receiver_only = all(settings.get(key) is False for key in ('motion_enabled', 'sensors_enabled', 'oled_enabled'))
        if plan['route'] == 'none':
            recovery_enabled = systemd_property(I2C_RECOVERY_UNIT, 'UnitFileState') in ('enabled', 'enabled-runtime')
            recovery_active = systemd_property(I2C_RECOVERY_UNIT, 'ActiveState') not in ('inactive', 'failed')
            if (receiver_only and (recovery_enabled or recovery_active) or
                    not receiver_only and not recovery_enabled):
                require_full(plan, 'I²C recovery enablement must match the configured peripheral workers')
    raw_paths = (ROOT / 'raw-venv', UNITS / RAW_UNIT)
    if RAW_UNIT in candidate['deployment'] or any(path.exists() or path.is_symlink() for path in raw_paths):
        def verify_raw(release):
            raw = verify(release)
            plan['service_revisions']['raw'] = raw['source_revision']
            plan['inventory_fingerprints']['raw'] = fingerprint(raw)
            return raw
        report_capture_mode(plan, capture_change(ROOT, UNITS, candidate, verify=verify_raw))
    if plan['route'] == 'full' and 'releases' in state:
        modes = recorder_release.actions(state, release, candidate, root=ROOT, units=UNITS, config=CONFIG)
        plan['recorder_modes'] = modes
        for service, mode in modes.items():
            if mode == 'preserve':
                plan['restart_services'].remove(service)
                plan['protected_services'].append(service)
        if receiver_only:
            plan['disabled_services'] = ['i2c-recovery']
            plan['restart_services'].remove('i2c-recovery')
        finalize_plan(plan)
    # Receipt availability is live status, not an inventory/plan fingerprint:
    # taking the requested backup must not invalidate an otherwise identical plan.
    requirements = plan['backup_requirements']
    status = recovery_status(requirements, config_path=CONFIG)
    plan['backup_status'] = {**status, 'next_step': backup_next_step(requirements, status)}
    return plan


def read_manifest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('An offline manifest must be a regular file: ' + str(path))
    return json.loads(path.read_text())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true', help='print a read-only plan (the default)')
    mode.add_argument('--check', action='store_true', help='run the selected existing selective preflight only')
    mode.add_argument('--activate', action='store_true', help='execute the explicitly named planned route')
    parser.add_argument('--release', help='prepared release ID on this Pi')
    parser.add_argument('--revision', help='committed source revision matching the checkout and release')
    parser.add_argument('--route', help='required reviewed scope for activation')
    parser.add_argument('--allow-capture-gap', action='store_true',
                        help='authorize raw capture handover or restart during explicit full activation')
    for name in recorder_release.RECORDERS:
        parser.add_argument(f'--allow-{name}-gap', action='store_true',
                            help=f'authorize an interruption to {name} during full activation')
    parser.add_argument('--expect-plan', help='optionally require a previously reviewed plan ID')
    parser.add_argument('--baseline-manifest', type=Path, help='offline producer manifest; planning only')
    parser.add_argument('--candidate-manifest', type=Path, help='offline candidate manifest; planning only')
    parser.add_argument('--service-manifest', action='append', default=[], metavar='SERVICE=FILE',
                        help='offline active service manifest; does not certify live provenance')
    args = parser.parse_args(argv)
    if args.route is not None:
        try:
            route_policy(args.route)
        except ValueError as error:
            parser.error(str(error))
    if args.allow_capture_gap and (not args.activate or args.route != 'full'):
        parser.error('--allow-capture-gap requires --activate --route full')
    approved = {s for s in recorder_release.RECORDERS if getattr(args, f'allow_{s}_gap')}
    if approved and (not args.activate or args.route != 'full'):
        parser.error('Recorder gap options require --activate --route full')
    offline = args.baseline_manifest is not None or args.candidate_manifest is not None or args.service_manifest
    if offline:
        if (args.baseline_manifest is None or args.candidate_manifest is None or args.release or
                args.revision or args.check or args.activate or args.route or args.expect_plan):
            parser.error('Offline manifests are for planning only; supply both baseline and candidate')
        active = {}
        for value in args.service_manifest:
            service, separator, filename = value.partition('=')
            if not separator or service in active:
                parser.error('Use unique SERVICE=FILE active manifest arguments')
            active[service] = read_manifest(Path(filename))
        baseline = read_manifest(args.baseline_manifest)
        candidate = read_manifest(args.candidate_manifest)
        plan = plan_deployment(baseline, candidate, active)
        raw = active.get('raw', baseline)
        if all(RAW_UNIT in manifest['deployment'] for manifest in (raw, candidate)):
            report_capture_mode(plan, 'restart' if raw_inputs_changed(raw, candidate) else 'preserve')
        plan['mode'] = 'offline_inventory_plan_only'
        print(json.dumps(plan, indent=2))
        return
    if not args.release or not args.revision:
        parser.error('Supply --release and --revision, or offline manifests')
    if args.activate and args.route is None:
        parser.error('Activation requires --route matching the reviewed deployment plan')
    release = release_path(ROOT, args.release)
    revision = source_revision(DEPLOY.parents[1], args.revision)
    if sys.platform != 'linux':
        parser.error('Live release discovery requires the Pi; use offline manifests elsewhere')
    if (args.check or args.activate) and os.geteuid() != 0:
        parser.error('Live preflight/activation requires sudo on the Pi')
    # No lock creation, checkpoints, package installation or service changes in
    # planning. A prepared installation already owns this stable lock inode.
    if not args.check and not args.activate:
        plan = live_plan(release, revision)
        print(json.dumps(plan, indent=2))
        return
    with (ROOT / 'install.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = live_plan(release, revision)
        print(json.dumps(plan, indent=2), flush=True)
        if args.route is not None and args.route != plan['route']:
            raise ValueError('Deployment scope changed; review the new plan before activation')
        if args.expect_plan is not None and args.expect_plan != plan['plan_id']:
            raise ValueError('Deployment inventories changed; review the new plan before activation')
        if plan['route'] == 'none':
            return
        def recovery_check():
            return check_recovery(plan['backup_requirements'], config_path=CONFIG)
        recovery_check()
        if plan['route'] == 'full':
            if args.check:
                raise ValueError('Full activation requires install.sh; its --check is not an activation preflight')
            if plan.get('capture_mode') in {'handover', 'restart'} and not args.allow_capture_gap:
                raise ValueError('This full activation requires an explicitly authorized raw capture gap')
            for service, action in plan.get('recorder_modes', {}).items():
                if action == 'restart' and service not in approved:
                    raise ValueError(f'This full activation requires --allow-{service}-gap')
            # The full installer owns this same lock and its unchanged recovery
            # gate. Release ours before handing over; it re-verifies the release.
        else:
            activator = backend('web' if standalone_web(plan) else 'logbook')
            route_args = {} if standalone_web(plan) else {'route': plan['route']}
            result = 'failed'
            before = recording_guard.snapshot(config=CONFIG, exclude=route_policy(plan['route'])['targets'])
            def verify_recorders():
                recording_guard.progress(before)
            def restored():
                nonlocal result
                verify_recorders()
                result = 'rolled_back'
            try:
                activator.activate(release, revision, check_only=args.check, recovery_check=recovery_check,
                                   capture_guard=True, on_rollback=restored,
                                   verify_recorders=verify_recorders, **route_args)
                result = 'activated'
            finally:
                if args.activate:
                    deployment_history.record(ROOT, revision, plan['route'],
                                              route_policy(plan['route'])['targets'], result)
            return
    command = ['bash', str(DEPLOY / 'install.sh'), '--revision', revision, '--activate', args.release]
    command.extend(f'--allow-{name}-gap' for name in sorted(approved))
    if args.allow_capture_gap:
        command.append('--allow-capture-gap')
    subprocess.run(command, check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
