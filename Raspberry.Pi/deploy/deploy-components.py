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
from component_deployment import (DEPLOYMENT_ROUTES, fingerprint, installed_state,
                                  plan_deployment, release_path, _registry)
from backup_rules import check_recovery, recovery_status
from release_manifest import verify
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


def source_contract(plan, state, release, candidate):
    """Planning metadata never expands an existing activator's permissions."""
    try:
        if plan['route'] == 'web':
            backend('web').compatible(state['active']['web'], candidate)
        elif plan['route'] == 'analysis-web':
            activator = backend('logbook')
            activator.compatible(state['producer'], candidate)
            activator.analysis_contract(state['producer_release'], release, state['producer'], candidate)
    except (ValueError, KeyError, OSError, SyntaxError) as error:
        # Report a broader requirement; activation below requires the caller to
        # explicitly name the planned route, so this cannot silently widen scope.
        plan.update(route='full', restart_services=list(DEPLOYMENT_ROUTES['full']['restarts']),
                    protected_services=[], capture_interruption=True,
                    backup_policy='full')
        plan['full_reasons'] = sorted({*plan['full_reasons'], 'Selective contract rejected: ' + str(error)})
    plan['contract_status'] = {
        'none': 'verified_inventory_match',
        'web': 'source_compatible_live_preflight_required',
        'analysis-web': 'source_compatible_live_preflight_required',
        'full': 'full_installer_required',
    }[plan['route']]
    plan['backup_requirements'] = _registry.backup_requirements(plan.get('components', ()), route=plan['route'])
    plan['backup_policy'] = plan['backup_requirements']['policy']
    plan.pop('plan_id', None)
    plan['plan_id'] = fingerprint(plan)
    return plan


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
    plan = plan_deployment(state['producer'], candidate, state['active'])
    plan = source_contract(plan, state, release, candidate)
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
    parser.add_argument('--route', choices=tuple(DEPLOYMENT_ROUTES), help='required reviewed scope for activation')
    parser.add_argument('--expect-plan', help='optionally require a previously reviewed plan ID')
    parser.add_argument('--baseline-manifest', type=Path, help='offline producer manifest; planning only')
    parser.add_argument('--candidate-manifest', type=Path, help='offline candidate manifest; planning only')
    parser.add_argument('--service-manifest', action='append', default=[], metavar='SERVICE=FILE',
                        help='offline active service manifest; does not certify live provenance')
    args = parser.parse_args(argv)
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
        plan = plan_deployment(read_manifest(args.baseline_manifest), read_manifest(args.candidate_manifest), active)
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
            # The full installer owns this same lock and its unchanged recovery
            # gate. Release ours before handing over; it re-verifies the release.
        else:
            activator = backend('web' if plan['route'] == 'web' else 'logbook')
            activator.activate(release, revision, check_only=args.check, recovery_check=recovery_check)
            return
    subprocess.run(['bash', str(DEPLOY / 'install.sh'), '--revision', revision,
                    '--activate', args.release], check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
