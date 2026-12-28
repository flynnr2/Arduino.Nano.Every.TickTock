"""Read-only deployment impact and verified active release discovery.

Validation consumers and runtime ownership share scripts/components.py. Runtime
impact does not expand validation dependencies or grant new activation rights.
The established activators remain responsible for their compatibility contracts,
backup gates, service lifecycle and rollback.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location(
    '_pendulum_deployment_components', Path(__file__).resolve().parents[2] / 'scripts/components.py')
_registry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_registry)
COMPONENTS = _registry.COMPONENTS
SERVICE_NAMES = _registry.SERVICE_NAMES
route_policy = _registry.route_policy
source_owners = _registry.source_owners
ID = re.compile(r'[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z-[0-9]+')
OVERRIDE_SCRIPTS = {'web': 'activate-web.py', 'analyze': 'activate-logbook.py',
                    'sensors': 'activate-logbook.py', 'motion': 'activate-logbook.py',
                    'oled': 'activate-logbook.py', 'thingspeak': 'deploy-components.py',
                    'storage': 'activate-logbook.py', 'acquire': 'activate-logbook.py'}
WORKER_COMPONENTS = frozenset({'pi-sensors', 'pi-motion', 'pi-oled'})
SENSOR_SOURCE = 'pi/pendulum_pi/peripherals.py'
OLED_SOURCE = 'pi/pendulum_pi/oled.py'
PERIPHERALS = 'Raspberry.Pi/pendulum_pi/peripherals.py'
OLED_MODULE = 'Raspberry.Pi/pendulum_pi/oled.py'
SENSOR_FUNCTIONS = {'_sensor_factory', 'run_sensors'}
OLED_FUNCTIONS = {'_oled_writer', '_oled_factory', 'render_oled', 'run_oled'}


def worker_source(name):
    """The packaged source allowlist for I2C worker releases."""
    path = source_path(name)
    return path is not None and any(path in COMPONENTS[owner]['paths'] for owner in WORKER_COMPONENTS)


def verified_tree(root, manifest, source):
    path = source.removeprefix('pi/')
    paths = [name for name in manifest['environment']
             if name.endswith('/site-packages/' + path)]
    if len(paths) != 1:
        raise ValueError('Exactly one installed source is required: ' + path)
    installed = manifest['environment'][paths[0]]
    text = (root / 'venv' / paths[0]).read_bytes()
    actual = {'sha256': hashlib.sha256(text).hexdigest(), 'size': len(text)}
    if installed != actual or installed != manifest['source'].get(source):
        raise ValueError('Installed source must match its canonical source: ' + path)
    return ast.parse(text)


def peripheral_partitions(root, manifest):
    tree = verified_tree(root, manifest, SENSOR_SOURCE)
    workers = {'sensors': [], 'oled': []}
    dump = lambda node: ast.dump(node, include_attributes=False)

    def partition(node, owner):
        # Bodies run only in workers. Signatures, decorator expressions and
        # shared module statements retain their original import-time behavior.
        workers[owner].append(tuple(map(dump, node.body)))
        node.body = [ast.Pass()]

    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name in SENSOR_FUNCTIONS:
                partition(node, 'sensors')
            elif node.name in OLED_FUNCTIONS:
                partition(node, 'oled')
        elif isinstance(node, ast.ClassDef) and node.name == 'SensorChannel':
            for method in node.body:
                if isinstance(method, ast.FunctionDef) and method.name == 'poll':
                    partition(method, 'sensors')
        elif (isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'BMP280_SETTLING_SECONDS'
              and isinstance(node.value, ast.Constant) and type(node.value.value) in {int, float}):
            workers['sensors'].append(dump(node.value))
            node.value = ast.Constant(value=0)
    return dump(tree), workers


def peripheral_changes(old_release, release, old, candidate):
    """Classify worker implementation changes only after verifying the shared module."""
    left, old_workers = peripheral_partitions(old_release, old)
    right, new_workers = peripheral_partitions(release, candidate)
    if left != right:
        raise ValueError('Peripherals differ outside the approved worker code')
    return {name for name in old_workers if old_workers[name] != new_workers[name]}


def oled_module_contract(old_release, release, old, candidate):
    """The sensor process imports oled.py. Only the display implementation may change."""
    def comparable(root, manifest):
        tree = verified_tree(root, manifest, OLED_SOURCE)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                node.body = [ast.Pass()]
            elif isinstance(node, ast.ClassDef):
                for method in node.body:
                    if isinstance(method, ast.FunctionDef):
                        method.body = [ast.Pass()]
        return ast.dump(tree, include_attributes=False)

    if comparable(old_release, old) != comparable(release, candidate):
        raise ValueError('OLED module differs outside display function and method bodies')


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def dispatch_legacy(route, release_id, revision, *, check_only=False):
    """Keep existing CLI spellings, with the same component recovery enforcement."""
    if route not in {'web', 'analysis-web'}:
        raise ValueError('Unsupported legacy selective deployment route')
    path = Path(__file__).with_name('deploy-components.py')
    spec = importlib.util.spec_from_file_location('_component_deployment_cli', path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    cli.main(['--release', release_id, '--revision', revision, '--route', route,
              '--check' if check_only else '--activate'])


def regular(entry):
    return (isinstance(entry, dict) and set(entry) == {'sha256', 'size'}
            and isinstance(entry['sha256'], str) and re.fullmatch(r'[a-f0-9]{64}', entry['sha256'])
            and type(entry['size']) is int and entry['size'] >= 0)


def source_path(name):
    """Map release staging paths, including generated build copies, to ownership."""
    for prefix, canonical in (('pi/build/lib/', 'pi/'), ('runtime/build/lib/', 'runtime/')):
        if name.startswith(prefix):
            name = canonical + name[len(prefix):]
            break
    if name.startswith('pi/pendulum_pi/'):
        return 'Raspberry.Pi/' + name[3:]
    if name.startswith(('runtime/pendulum_analysis/', 'pi/pendulum_analysis/')):
        return name.split('/', 1)[1]
    if name == 'pi/pyproject.toml':
        return 'Raspberry.Pi/pyproject.toml'
    if name == 'deployment/pendulum-motion.service':
        return 'Raspberry.Pi/deploy/pendulum-motion.service'
    return None


def _constraints(manifest):
    entry = manifest['deployment'].get('baseline-constraints.txt')
    return bool(regular(entry) and manifest['source'].get('deployment/baseline-constraints.txt') == entry)


def compatible_build_platform(left, right):
    """Ignore only a Linux kernel patch in otherwise identical build metadata.

    platform.platform() records the running build host's kernel, not the Python
    ABI. Keep the kernel family, distribution suffix, machine and libc exact;
    interpreter and installed runtime inventories are checked independently.
    Unknown platform formats retain the original exact-match requirement.
    """
    if left == right:
        return True
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    pattern = r'Linux-(\d+)\.(\d+)\.\d+([A-Za-z0-9.+_-]*)-(armv7l|aarch64)-with-glibc(\d+\.\d+)'
    first, second = re.fullmatch(pattern, left), re.fullmatch(pattern, right)
    return bool(first and second and first.groups() == second.groups())


def generated_dependency_policy(manifest):
    """Recognize exactly the optional install.sh dependency-build receipt.

    Its bytes are reproducible from the recorded constraint digest. Checking
    their hash and size validates the complete fixed schema without trusting an
    arbitrary paired JSON file. This grants no dependency/runtime exception.
    """
    entry = manifest['deployment'].get('dependency-policy.json')
    staged = manifest['source'].get('deployment/dependency-policy.json')
    if ('dependency-policy.json' not in manifest['deployment'] and
            'deployment/dependency-policy.json' not in manifest['source']):
        return True
    if not _constraints(manifest) or not regular(entry) or staged != entry:
        return False
    policy = {'schema': 'pendulum-dependency-policy.v1',
              'policy': 'upgrade-compatible', 'opt_in': '--upgrade-dependencies',
              'baseline_constraints_applied': False,
              'baseline_constraints': 'baseline-constraints.txt',
              'baseline_constraints_sha256': manifest['deployment']['baseline-constraints.txt']['sha256'],
              'compatibility_source': 'pi/pyproject.toml'}
    raw = (json.dumps(policy, indent=2, sort_keys=True) + '\n').encode()
    return entry == {'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}


def _changes(baseline, candidate):
    """Return owned source changes and reasons requiring the full installer."""
    paths, blockers = set(), set()
    for key in ('python', 'dependencies'):
        if baseline[key] != candidate[key]:
            blockers.add(f'{key} changed')
    if not compatible_build_platform(baseline['platform'], candidate['platform']):
        blockers.add('platform changed')
    if not all(generated_dependency_policy(manifest) for manifest in (baseline, candidate)):
        blockers.add('Invalid generated dependency policy inventory')
    for section in ('source', 'environment', 'deployment'):
        left, right = baseline[section], candidate[section]
        for name in left.keys() | right.keys():
            if left.get(name) == right.get(name):
                continue
            if (section, name) in {('source', 'deployment/dependency-policy.json'),
                                   ('deployment', 'dependency-policy.json')}:
                if generated_dependency_policy(baseline) and generated_dependency_policy(candidate):
                    continue
            if (section, name) in {('source', 'deployment/baseline-constraints.txt'),
                                   ('deployment', 'baseline-constraints.txt')}:
                if _constraints(baseline) and _constraints(candidate):
                    continue
            if section == 'source':
                if name == 'pi/pendulum_pi.egg-info/SOURCES.txt' and all(
                    regular(manifest['source'].get(name)) for manifest in (baseline, candidate)
                ):
                    continue
                canonical = source_path(name)
                generated = name.startswith(('pi/build/lib/', 'runtime/build/lib/'))
                if generated:
                    prefix = 'pi/build/lib/' if name.startswith('pi/') else 'runtime/build/lib/'
                    staged = ('pi/' if name.startswith('pi/') else 'runtime/') + name[len(prefix):]
                    if any(manifest['source'].get(name) is not None and (
                        not regular(manifest['source'][name]) or
                        manifest['source'][name] != manifest['source'].get(staged)
                    ) for manifest in (baseline, candidate)):
                        blockers.add(f'Generated source does not match canonical source: {name}')
            elif section == 'environment':
                if '/site-packages/' not in name:
                    if re.fullmatch(r'bin/python(?:\d+(?:\.\d+)?)?', name):
                        blockers.add(f'Interpreter changed: {name}')
                    continue  # Environment relocation/build launchers, as in existing activators.
                relative = name.split('/site-packages/', 1)[1]
                if '.dist-info/' in relative and relative.rsplit('/', 1)[1] in {'RECORD', 'direct_url.json'}:
                    continue
                canonical = source_path('pi/' + relative)
            else:
                canonical = source_path('deployment/' + name)
            if canonical is None:
                blockers.add(f'Unclassified {section} input changed: {name}')
            elif any(entry is not None and not regular(entry) for entry in (left.get(name), right.get(name))):
                blockers.add(f'Changed runtime source must be a regular file: {name}')
            else:
                paths.add(canonical)
    return paths, blockers


def validate_manifest(manifest):
    if (not isinstance(manifest, dict) or manifest.get('schema') != 1 or
            not re.fullmatch(r'[a-f0-9]{40}', str(manifest.get('source_revision', '')))):
        raise ValueError('Expected a versioned release manifest with a committed source revision')
    for field in ('source', 'environment', 'deployment'):
        if not isinstance(manifest.get(field), dict):
            raise ValueError(f'Missing release inventory: {field}')
        for name in manifest[field]:
            path = PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or path.as_posix() != name:
                raise ValueError(f'Invalid release inventory path: {name}')
    if not isinstance(manifest.get('dependencies'), list) or any(
        not isinstance(manifest.get(field), str) for field in ('python', 'platform')
    ):
        raise ValueError('Missing interpreter/platform/dependency inventory')


def plan_deployment(baseline, candidate, active=None, *, source_releases=None):
    """Plan from actual per-service inventories, never a checkout-only Git diff.

    This pure function does not certify installed file bytes or runtime readiness.
    Active manifests must be verified against receipts before executing its plan.
    """
    active = active or {}
    if set(active) - set(SERVICE_NAMES):
        raise ValueError('Unknown active service manifest')
    for manifest in (baseline, candidate, *active.values()):
        validate_manifest(manifest)
    affected, components, routes, reasons, blockers = set(), set(), set(), [], set()
    checked_peripherals, checked_oled_modules = {}, set()
    for service in SERVICE_NAMES:
        current = active.get(service, baseline)
        paths, failures = _changes(current, candidate)
        blockers.update(f'{service}: {failure}' for failure in failures)
        for path in sorted(paths):
            owners = source_owners(path)
            if path in {PERIPHERALS, OLED_MODULE} and source_releases is not None:
                prior_root = source_releases.get(service, source_releases['producer'])
                release = source_releases['candidate']
                try:
                    if path == PERIPHERALS:
                        if prior_root not in checked_peripherals:
                            checked_peripherals[prior_root] = peripheral_changes(prior_root, release, current, candidate)
                        owners = tuple('pi-' + name for name in sorted(checked_peripherals[prior_root]))
                        if not owners:
                            continue  # The source bytes may differ only in comments or formatting.
                    elif prior_root not in checked_oled_modules:
                        oled_module_contract(prior_root, release, current, candidate)
                        checked_oled_modules.add(prior_root)
                except (OSError, ValueError, SyntaxError) as error:
                    blockers.add(str(error))
                    continue
            elif path == PERIPHERALS:
                # Hash-only plans have no way to attribute this shared module
                # safely to just one worker.
                blockers.add('Verified release source required to separate sensor and OLED changes')
                owners = ('pi-sensors', 'pi-oled')
            if not owners:
                blockers.add(f'Unclassified packaged source: {path}')
            for owner in owners:
                deployment = COMPONENTS[owner].get('deployment')
                if deployment is None:
                    blockers.add(f'No deployment contract declared for {owner}')
                    continue
                route_policy(deployment['route'])
                if set(deployment['services']) - set(SERVICE_NAMES):
                    raise ValueError(f'Invalid deployment contract for {owner}')
                if not deployment['services']:
                    blockers.add(f'Packaged runtime source has no deployment contract: {path}')
                    continue
                if service not in deployment['services']:
                    continue
                affected.add(service)
                components.add(owner)
                routes.add(deployment['route'])
                reasons.append(dict(service=service, path=path, component=owner,
                                    current_revision=current['source_revision']))
    if blockers or 'full' in routes:
        route = 'full'
    elif not affected:
        route = 'none'
    else:
        targets = {target for name in routes for target in route_policy(name)['targets']}
        route = _registry.route_name(targets) if affected <= targets else 'full'
        if route == 'full':
            blockers.add('The affected services have no approved selective activation contract')
    if 'full' in routes:
        blockers.add('Affected components require the existing full installer')
    policy = route_policy(route)
    result = dict(
        schema=1, route=route, candidate_revision=candidate['source_revision'],
        producer_revision=baseline['source_revision'],
        service_revisions={service: active.get(service, baseline)['source_revision'] for service in SERVICE_NAMES},
        components=[name for name in COMPONENTS if name in components],
        affected_services=[service for service in SERVICE_NAMES if service in affected],
        restart_services=list(policy['restarts']),
        protected_services=[service for service in SERVICE_NAMES if service not in policy['targets']],
        optional_services=['thingspeak'], capture_interruption='raw' in policy['restarts'],
        backup_policy=_registry.backup_requirements(components, route=route)['policy'],
        backup_requirements=_registry.backup_requirements(components, route=route),
        reasons=reasons, full_reasons=sorted(blockers),
        contract_status='not_checked',
        inventory_fingerprints={
            'producer': fingerprint(baseline), 'candidate': fingerprint(candidate),
            **{service: fingerprint(manifest) for service, manifest in active.items()}},
    )
    describe_actions(result)
    result['plan_id'] = fingerprint(result)
    return result


def describe_actions(plan):
    # Recompute after live checks exempt protected recorders from a full release.
    planned = route_policy(plan['route'])['targets']
    targets = [name for name in planned if name not in plan['protected_services']]
    plan['target_services'] = targets
    plan['actions'] = {name: 'restart' if name in targets else 'preserve' for name in SERVICE_NAMES}
    if 'acquire' in targets and plan['route'] != 'full':
        plan['actions']['acquire'] = 'restart_and_verify_journal'
    if 'storage' in targets:
        plan['actions']['storage'] = 'drain_restart'
    if 'thingspeak' in targets and plan['route'] != 'full':
        plan['actions']['thingspeak'] = 'next_scheduled_run'
    for name in plan.get('disabled_services', ()):
        plan['actions'][name] = 'disable'


def release_path(root, name):
    if not isinstance(name, str) or not ID.fullmatch(name):
        raise ValueError('Invalid versioned release ID')
    path = root / 'releases' / name
    if root.is_symlink() or (root / 'releases').is_symlink() or path.is_symlink():
        raise ValueError('Refusing symlink at managed release directory')
    return path


def service_label(service):
    if service not in OVERRIDE_SCRIPTS:
        raise ValueError('Unsupported service override: ' + service)
    return 'analysis' if service == 'analyze' else service


def service_paths(service, *, root, units):
    label = service_label(service)
    directory = units / f'pendulum-{service}.service.d'
    return (directory / f'90-pendulum-{label}-release.conf',
            root / f'{label}-activation.json',
            root / f'{label}-installed-manifest.json')


def override_text(release, service, config):
    service_label(service)
    if service == 'thingspeak':
        import publisher_activation
        return publisher_activation.override_text(release, config)
    return (f'# Managed by {OVERRIDE_SCRIPTS[service]}; full activation removes this override.\n'
            '[Service]\nExecStart=\n'
            f'ExecStart={release}/venv/bin/python -I -m pendulum_pi {service} --config {config}\n')


def override_state(service, *, root, units):
    """Capture rollback bytes and reject unmanaged or interrupted cutovers."""
    override, receipt, pointer = service_paths(service, root=root, units=units)
    directory = override.parent
    if directory.is_symlink() or override.is_symlink() or receipt.is_symlink():
        raise ValueError(f'Unexpected symlink in {service} activation metadata')
    allowed = {override}
    if service == 'storage':
        # The activator separately verifies the grant bytes, owner and effective paths.
        grant = directory / 'override.conf'
        if grant.is_file() and not grant.is_symlink():
            allowed.add(grant)
    if directory.exists() and any(path not in allowed for path in directory.iterdir()):
        raise ValueError(f'Unmanaged {service} service overrides must be reviewed first')
    temporary = pointer.with_suffix('.next')
    if temporary.exists() or temporary.is_symlink():
        raise ValueError(f'Unexpected pending {service} manifest pointer')
    if pointer.exists() and not pointer.is_symlink():
        raise ValueError(f'The {service} manifest pointer must be a symlink')
    return (override.read_bytes() if override.exists() else None,
            receipt.read_bytes() if receipt.exists() else None,
            os.readlink(pointer) if pointer.is_symlink() else None)


def service_release(service, baseline_release, baseline, *, root, config, units, verify):
    """Resolve only supported, complete and internally consistent overrides."""
    label = service_label(service)
    override, _, _ = service_paths(service, root=root, units=units)
    drop, receipt, pointer = override_state(service, root=root, units=units)
    if all(value is None for value in (drop, receipt, pointer)):
        return baseline_release, baseline, None
    if any(value is None for value in (drop, receipt, pointer)):
        raise ValueError(f'Incomplete previous {service} activation provenance')
    prior = json.loads(receipt)
    if not isinstance(prior, dict):
        raise ValueError(f'Invalid {service} activation receipt')
    revision = prior.get(f'{label}_revision')
    if not isinstance(revision, str) or not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError(f'Missing or invalid {service} activation revision')
    release = release_path(root, prior.get('release_id'))
    if (pointer != str(release / 'manifest.json') or
            drop != override_text(release, service, config).encode() or
            prior.get('producer_revision') != baseline['source_revision'] or
            prior.get('manifest_sha256') != hashlib.sha256((release / 'manifest.json').read_bytes()).hexdigest()):
        raise ValueError(f'Previous {service} activation provenance does not match its override')
    manifest = verify(release, revision)
    if manifest.get('source_revision') != revision:
        raise ValueError(f'Verified {service} release differs from its activation revision')
    return release, manifest, str(override)


def installed_state(*, root, config, units, verify):
    """Read verified producer and active service releases without creating paths."""
    pointer = root / 'installed-manifest.json'
    baseline_path = pointer.resolve(strict=True)
    baseline_release = release_path(root, baseline_path.parent.name)
    if baseline_path != baseline_release / 'manifest.json':
        raise ValueError('Installed manifest must identify a versioned producer release')
    if (root / 'venv').resolve(strict=True) != baseline_release / 'venv':
        raise ValueError('Shared producer environment differs from installed manifest')
    known = {service_paths(service, root=root, units=units)[1].name for service in OVERRIDE_SCRIPTS}
    unknown = [path.name for path in root.glob('*-activation.json') if path.name not in known]
    if unknown:
        raise ValueError('Unrecognised active service provenance: ' + ', '.join(sorted(unknown)))
    baseline = verify(baseline_release)
    active, releases = {}, {}
    for service in OVERRIDE_SCRIPTS:
        release, manifest, _ = service_release(
            service, baseline_release, baseline, root=root, config=config, units=units, verify=verify)
        active[service], releases[service] = manifest, release
    return dict(producer_release=baseline_release, producer=baseline, active=active, releases=releases)
