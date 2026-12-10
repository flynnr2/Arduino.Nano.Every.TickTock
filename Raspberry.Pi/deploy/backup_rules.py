"""Read-only enforcement of component recovery requirements and existing evidence."""
from datetime import datetime, timezone
import json
from pathlib import Path
import stat

import component_backup
from component_deployment import _registry
from release_manifest import verify_backup_status


def validate_requirements(requirements):
    if not isinstance(requirements, dict) or requirements.get('schema') != 1:
        raise ValueError('Invalid component backup requirements')
    policy = requirements.get('policy')
    scopes = requirements.get('scopes')
    if (policy not in _registry.BACKUP_POLICIES or not isinstance(scopes, list)
            or any(not isinstance(scope, str) for scope in scopes)
            or scopes != sorted(set(scopes)) or set(scopes) - set(_registry.BACKUP_SCOPES)
            or (policy == 'component') != bool(scopes)
            or requirements.get('max_age_seconds') != _registry.BACKUP_POLICIES[policy]['max_age_seconds']):
        raise ValueError('Invalid component backup policy or scopes')
    return policy, scopes


def trusted_receipt(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or info.st_size > 65536):
        raise ValueError('Backup receipt must be a bounded root-owned regular file without group/world writes')
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError('Backup receipt must be a JSON object')
    return value


def _identity(receipt, kind, scopes):
    return dict(type=kind, scopes=sorted(scopes), snapshot_id=receipt['snapshot_id'],
                manifest_sha256=receipt['manifest_sha256'], hostname=receipt['hostname'],
                snapshot_boundary_utc=receipt['snapshot_boundary_utc'], verified_utc=receipt['verified_utc'])


def check_recovery(requirements, config_path=Path('/var/lib/pendulum/config.json'),
                   state_root=None, *, now=None, hostname=None):
    """Reuse sufficient receipts; never start a backup, checkpoint or network job."""
    policy, scopes = validate_requirements(requirements)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError('Recovery check time must include a timezone')
    result = dict(policy=policy, state='satisfied', required_scopes=scopes,
                  receipts=[], checked_utc=current.isoformat())
    if policy == 'none':
        return result
    config_path = Path(config_path)
    root = Path(state_root) if state_root is not None else config_path.parent
    age = requirements['max_age_seconds']
    if policy == 'full':
        receipt = verify_backup_status(root / 'backup-status.json', age, now=current, hostname=hostname)
        result['receipts'] = [_identity(receipt, 'full', [])]
        return result
    remaining, errors = set(scopes), []
    # A full snapshot can replace a scoped operation only when restoration
    # positively recorded its exact component coverage. Legacy receipts do not.
    try:
        full = verify_backup_status(root / 'backup-status.json', age, now=current, hostname=hostname)
        coverage = full.get('component_coverage')
        if isinstance(coverage, dict):
            if (coverage.get('hostname') != full['hostname'] or
                    coverage.get('snapshot_boundary_utc') != full['snapshot_boundary_utc']):
                raise ValueError('Full backup component coverage has different host or boundary')
            value = dict(coverage, state=full['state'], snapshot_id=full['snapshot_id'],
                         manifest_sha256=full['manifest_sha256'], verified_utc=full['verified_utc'])
            component_backup.validate_receipt(value, config_path=config_path, now=current,
                                              hostname=hostname, max_age=age)
            covered = remaining.intersection(value['scopes'])
            if covered:
                result['receipts'].append(_identity(full, 'full', covered))
                remaining.difference_update(covered)
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors.append(str(error))
    for scope in sorted(remaining.copy()):
        if scope not in remaining:
            continue
        try:
            value = trusted_receipt(root / 'component-backup-status' / (scope + '.json'))
            component_backup.validate_receipt(value, config_path=config_path, now=current,
                                              hostname=hostname, max_age=age)
            covered = remaining.intersection(value['scopes'])
            if not covered:
                raise ValueError('Component receipt does not cover its named scope')
            result['receipts'].append(_identity(value, 'component', covered))
            remaining.difference_update(covered)
        except (OSError, ValueError, KeyError, TypeError) as error:
            errors.append(f'{scope}: {error}')
    if remaining:
        raise ValueError('Verified off-device component recovery required for ' + ', '.join(sorted(remaining)) +
                         '. ' + '; '.join(errors))
    return result


def recovery_status(requirements, config_path=Path('/var/lib/pendulum/config.json'), state_root=None, **kwargs):
    try:
        return dict(status='ready', evidence=check_recovery(requirements, config_path, state_root, **kwargs))
    except (OSError, ValueError, KeyError, TypeError) as error:
        return dict(status='required', reason=str(error), requirements=requirements)
