"""Content-certified reuse of frozen native reports, without recalculating science.

``build_request`` is path independent. Implementation fingerprints and runtime
versions are supplied by the caller; Git revisions belong in ``origin`` or
``validation_source``, not in the implementation fingerprint dictionary.

``seal_report`` is an explicit caller certification, after validation. Its
manifest exposes ``request`` and ``origin``. It never replaces an existing seal.
For legacy bootstrap, seal a separately validated copy and supply the original
published directory as ``bootstrap['original_report_root']``. Bootstrap records require a
nonempty ``scope``; the caller retains the actual validation evidence.

``try_reuse`` publishes a new, independent, *unsealed* directory. The caller must
finish current annotations/verification and explicitly call ``seal_report`` on
that directory. A missing or invalid seal is always a miss, never a bootstrap.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import ctypes
import errno
import hashlib
import html
import json
from operator import eq
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from urllib.parse import quote


MANIFEST = 'report-reuse.json'
REQUEST_SCHEMA = 'pendulum-report-reuse-request.v1'
SEAL_SCHEMA = 'pendulum-report-reuse-seal.v1'


def _canonical(value):
    def convert(item):
        if is_dataclass(item):
            return asdict(item)
        raise TypeError(f'Not a resolved JSON value: {type(item).__name__}')
    return json.loads(json.dumps(value, sort_keys=True, allow_nan=False,
                                 ensure_ascii=False, default=convert))


def _encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      allow_nan=False, ensure_ascii=False).encode('utf-8')


def _fingerprint(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(descriptor, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f'Not a regular file: {path}')
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
        after = os.fstat(stream.fileno())
    identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if identity(before) != identity(after):
        raise ValueError(f'File changed while reading: {path}')
    return dict(bytes=after.st_size, sha256=digest.hexdigest())


def _inventory(directory, *, exclude_seal=False):
    root = Path(directory).absolute()
    if any(p.is_symlink() for p in (root, *root.parents)) or not root.is_dir():
        raise ValueError(f'Expected a real directory: {root}')
    root = Path(os.path.abspath(root))
    files, directories = {}, []

    def visit(folder):
        for path in sorted(folder.iterdir()):
            relative = path.relative_to(root).as_posix()
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise ValueError(f'Symlinks are not permitted: {path}')
            if stat.S_ISDIR(mode):
                directories.append(relative)
                visit(path)
            elif stat.S_ISREG(mode):
                if not (exclude_seal and relative == MANIFEST):
                    files[relative] = _fingerprint(path)
            else:
                raise ValueError(f'Unsupported filesystem entry: {path}')
    visit(root)
    return files, sorted(directories)


def build_request(package, input_dir, *, settings, operator_context,
                  implementation, runtime, identity=None):
    """Fingerprint every input file, including receipts, STS and PPS support.

    Caller dictionaries must contain resolved, JSON-compatible values. Context
    is the full resolved object, not a path to a context file. Physical receiver
    identity may be supplied separately; absolute input/report paths are never
    inserted into the request.
    """
    if not isinstance(package, str) or not package.strip():
        raise ValueError('package must be nonempty text')
    if not isinstance(implementation, dict) or not isinstance(runtime, dict):
        raise ValueError('implementation and runtime must be dictionaries')
    files, directories = _inventory(input_dir)
    request = _canonical(dict(schema=REQUEST_SCHEMA, package=package,
        inputs=files, input_directories=directories, settings=settings,
        operator_context=operator_context, implementation=implementation,
        runtime=runtime, identity=identity))
    request['key'] = hashlib.sha256(_encoded(request)).hexdigest()
    return request


def _request(request):
    result = _canonical(request)
    if not isinstance(result, dict):
        raise ValueError('Request must be a dictionary')
    key = result.pop('key', None)
    if result.get('schema') != REQUEST_SCHEMA or key != hashlib.sha256(_encoded(result)).hexdigest():
        raise ValueError('Invalid request schema or content key')
    fields = {'schema', 'package', 'inputs', 'input_directories', 'settings',
              'operator_context', 'implementation', 'runtime', 'identity'}
    if (set(result) != fields or not isinstance(result.get('inputs'), dict)
            or not isinstance(result.get('input_directories'), list)
            or not isinstance(result.get('implementation'), dict)
            or not isinstance(result.get('runtime'), dict)
            or not isinstance(result.get('package'), str) or not result['package'].strip()):
        raise ValueError('Invalid request inventory')
    for name, value in result['inputs'].items():
        path = Path(name)
        if (path.is_absolute() or '..' in path.parts or not path.parts
                or not isinstance(value, dict) or set(value) != {'bytes', 'sha256'}
                or type(value['bytes']) is not int or value['bytes'] < 0
                or not isinstance(value['sha256'], str)
                or re.fullmatch('[0-9a-f]{64}', value['sha256']) is None):
            raise ValueError('Invalid request file fingerprint')
    result['key'] = key
    return result


def _manifest(value):
    if not isinstance(value, dict) or value.get('schema') != SEAL_SCHEMA:
        raise ValueError('Invalid reuse seal schema')
    _request(value.get('request'))
    if (not isinstance(value.get('origin'), dict)
            or not isinstance(value.get('outputs'), dict)
            or not isinstance(value.get('output_directories'), list)
            or not isinstance(value.get('bindings'), dict)):
        raise ValueError('Invalid reuse seal fields')
    for key in ('input_root', 'report_root'):
        root = value['bindings'].get(key)
        if not isinstance(root, str) or not Path(root).is_absolute():
            raise ValueError('Invalid reuse seal path binding')
    return value


def _read_json(path):
    _fingerprint(path)  # Refuse non-files and final-component symlinks.
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _input_bindings(summary, request):
    if not isinstance(summary, dict):
        raise ValueError('Report summary must be a JSON object')
    inputs = summary.get('provenance', {}).get('inputs')
    if not isinstance(inputs, dict) or not inputs:
        raise ValueError('Report has no input provenance')
    bindings, roots = {}, set()
    for role, recorded in inputs.items():
        if not isinstance(recorded, dict) or not isinstance(recorded.get('path'), str):
            raise ValueError(f'Missing input fingerprint for {role}')
        old = Path(recorded['path'])
        matches = [name for name in request['inputs'] if Path(name).name == old.name]
        if not old.is_absolute() or len(matches) != 1:
            raise ValueError(f'Ambiguous input basename for {role}')
        name = matches[0]
        if any(recorded.get(k) != request['inputs'][name][k] for k in ('bytes', 'sha256')):
            raise ValueError(f'Input fingerprint mismatch for {role}')
        bindings[role] = name
        roots.add(str(old.parents[len(Path(name).parts)-1]))
    if len(roots) != 1:
        raise ValueError('Report inputs do not have one verified input root')
    return bindings, next(iter(roots))


def _rename_new(source, destination):
    """Atomic no-replace rename on the supported macOS/Linux analysis hosts."""
    library = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(destination)
    if sys.platform == 'darwin':
        function = library.renamex_np
        function.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = function(old, new, 4)  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(library, 'renameat2'):
        function = library.renameat2
        function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                             ctypes.c_char_p, ctypes.c_uint]
        result = function(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, 'Atomic no-replace rename unavailable')
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def seal_report(report_dir, request, *, origin, bootstrap=None):
    """Explicitly certify all current report files; never overwrite any seal."""
    request = _request(request)
    report = Path(report_dir).absolute()
    seal = report / MANIFEST
    if seal.exists() or seal.is_symlink():
        raise ValueError('A seal already exists; validate it before explicit removal/finalization')
    files, directories = _inventory(report)
    summary = _read_json(report / 'summary.json')
    if not isinstance(summary, dict) or summary.get('complete') is not True:
        raise ValueError('Cannot seal an incomplete report')
    _, input_root = _input_bindings(summary, request)
    origin = _canonical(origin)
    if not isinstance(origin, dict):
        raise ValueError('origin must be a dictionary')
    if bootstrap is not None:
        bootstrap = _canonical(bootstrap)
        if not isinstance(bootstrap, dict) or not isinstance(bootstrap.get('scope'), str) or not bootstrap['scope'].strip():
            raise ValueError('Explicit bootstrap requires a nonempty validation scope')
    report_root = ((bootstrap or {}).get('original_report_root')
                   or origin.get('report_root', origin.get('report_dir', report)))
    if not Path(report_root).is_absolute():
        raise ValueError('Original report root must be absolute')
    manifest = dict(schema=SEAL_SCHEMA, request=request, origin=origin,
        outputs=files, output_directories=directories,
        bindings=dict(input_root=input_root, report_root=str(report_root)),
        sealed_utc=datetime.now(timezone.utc).isoformat())
    if bootstrap is not None:
        manifest['bootstrap'] = bootstrap
    if _inventory(report) != (files, directories):
        raise ValueError('Report changed while sealing')
    descriptor, temporary = tempfile.mkstemp(prefix='.report-reuse-seal-', dir=report)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(manifest, stream, indent=2, allow_nan=False, ensure_ascii=False)
            stream.write('\n')
        _rename_new(temporary, seal)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return manifest


def verify_report(report_dir):
    """Return the certified manifest, or raise ValueError without changing files.

    This verifies the seal, content key and exact output inventory. The caller
    separately compares the request to current inputs/code/runtime and enforces
    its receiver-session freeze policy.
    """
    report = Path(report_dir).absolute()
    try:
        before = _fingerprint(report / MANIFEST)
        manifest = _manifest(_read_json(report / MANIFEST))
        if _inventory(report, exclude_seal=True) != (manifest['outputs'], manifest['output_directories']):
            raise ValueError('Report output inventory differs from its seal')
        if _fingerprint(report / MANIFEST) != before:
            raise ValueError('Reuse seal changed during verification')
        summary = _read_json(report / 'summary.json')
        if not isinstance(summary, dict) or summary.get('complete') is not True:
            raise ValueError('Sealed report is incomplete')
        _input_bindings(summary, manifest['request'])
        return manifest
    except (OSError, TypeError, KeyError) as exc:
        raise ValueError(f'Invalid reuse seal: {exc}') from exc


def _path_map(old_input, old_report, previous, new_input, destination):
    mapping = {str(old_input): str(new_input), str(old_report): str(destination),
               str(previous): str(destination)}
    old_common = os.path.commonpath([old_input, old_report])
    new_common = os.path.commonpath([new_input, destination])
    if old_common != Path(old_common).anchor and new_common != Path(new_common).anchor:
        mapping[old_common] = new_common
    expanded = {}
    for old, new in mapping.items():
        if old != new:
            expanded[old] = new
            expanded[quote(old, safe='/:')] = quote(new, safe='/:')
            expanded[html.escape(old, quote=True)] = html.escape(new, quote=True)
    return sorted(expanded.items(), key=lambda pair: len(pair[0]), reverse=True)


def _rewrite(value, mapping):
    if isinstance(value, str):
        for old, new in mapping:
            value = re.sub(re.escape(old) + r'(?![A-Za-z0-9_.-])', lambda _: new, value)
        return value
    if isinstance(value, list):
        return [_rewrite(item, mapping) for item in value]
    if isinstance(value, dict):
        # These explicitly describe historical computation, not live dependencies.
        return {_rewrite(key, mapping): (item if key in {'analysis_origin', 'history', 'production_source'}
                else _rewrite(item, mapping)) for key, item in value.items()}
    return value


def _editable(name):
    path = Path(name)
    return path.suffix.lower() in {'.json', '.html', '.md'} and 'plots' not in path.parts


def _rebind(stage, previous, destination, input_dir, request, manifest, validation_source):
    summary = _read_json(stage / 'summary.json')
    bootstrap = manifest.get('bootstrap') or summary.get('provenance', {}).get('reuse', {}).get('history', {}).get('bootstrap')
    bindings, old_input = _input_bindings(summary, request)
    mapping = _path_map(old_input, manifest['bindings']['report_root'], previous,
                        input_dir, destination)
    for path in sorted(stage.rglob('*')):
        if not path.is_file() or not _editable(path.relative_to(stage).as_posix()):
            continue
        if path.suffix.lower() == '.json':
            value = _rewrite(_read_json(path), mapping)
            path.write_text(json.dumps(value, indent=2, allow_nan=False, ensure_ascii=False)+'\n', encoding='utf-8')
        else:
            path.write_text(_rewrite(path.read_text(encoding='utf-8'), mapping), encoding='utf-8')
    summary = _read_json(stage / 'summary.json')
    provenance = summary.setdefault('provenance', {})
    provenance['inputs'] = {role: dict(path=str(input_dir / name), **request['inputs'][name])
                            for role, name in bindings.items()}
    receipts = dict(provenance.get('receipt_files', {}))
    for role in ('pcps', 'pcsw'):
        matches = [name for name in request['inputs']
                   if Path(name).name.casefold() in {role+'_provenance.csv', role+'_provenance.csv.gz'}]
        if len(matches) > 1:
            raise ValueError(f'Ambiguous receipt witness for {role}')
        if matches:
            receipts[role] = dict(path=str(input_dir / matches[0]), **request['inputs'][matches[0]])
    if receipts:
        provenance['receipt_files'] = receipts
    summary.setdefault('analysis_origin', manifest['origin'])
    summary.setdefault('production_source', summary['analysis_origin'])
    record = dict(hit=True, key=request['key'], origin=manifest['origin'],
                  history=dict(source_report=manifest['bindings']['report_root']),
                  final_seal_required=True)
    if bootstrap is not None:
        record['history']['bootstrap'] = bootstrap
    provenance['reuse'] = record
    summary['report_reuse'] = record
    summary['validation_source'] = _canonical(validation_source)
    (stage / 'summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False,
                                                  ensure_ascii=False)+'\n', encoding='utf-8')
    return record


def try_reuse(previous_report, destination, request, *, input_dir,
              validation_source, frozen=False, requests_match=eq):
    """Return a structured hit/miss; misses never publish a partial destination.

    Both content keys are checked before calling the request comparator.
    """
    def miss(reason, detail=None):
        result = dict(hit=False, reason=reason)
        if detail is not None:
            result['detail'] = str(detail)
        return result
    if frozen is not True:
        return miss('not_frozen')
    raw_paths = [Path(p).absolute() for p in (previous_report, destination, input_dir)]
    if any(p.is_symlink() for root in raw_paths for p in (root, *root.parents)):
        return miss('unsafe_symlink')
    previous, destination, input_dir = (Path(os.path.abspath(p)) for p in raw_paths)
    if destination.exists() or destination.is_symlink():
        return miss('destination_exists')
    if any(p.is_symlink() for p in destination.parents):
        return miss('unsafe_destination')
    if (destination.is_relative_to(previous) or previous.is_relative_to(destination)
            or destination == input_dir or destination.is_relative_to(input_dir)):
        return miss('unsafe_destination')
    if not (previous / MANIFEST).exists():
        return miss('missing_seal')
    stage = None
    try:
        request = _request(request)
        seal_hash = _fingerprint(previous / MANIFEST)
        manifest = _manifest(_read_json(previous / MANIFEST))
        if not requests_match(manifest['request'], request):
            return miss('request_mismatch')
        expected = (manifest['outputs'], manifest['output_directories'])
        if _inventory(previous, exclude_seal=True) != expected:
            return miss('output_mismatch')
        if _inventory(input_dir) != (request['inputs'], request['input_directories']):
            return miss('input_mismatch')
        # Check native role fingerprints before any copying, including bootstrap.
        _input_bindings(_read_json(previous / 'summary.json'), request)
        destination.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix='.report-reuse-', dir=destination.parent))
        shutil.copytree(previous, stage, dirs_exist_ok=True, symlinks=True,
                        copy_function=shutil.copy2)
        if (_inventory(previous, exclude_seal=True) != expected
                or _fingerprint(previous / MANIFEST) != seal_hash
                or _inventory(stage, exclude_seal=True) != expected
                or _fingerprint(stage / MANIFEST) != seal_hash):
            return miss('copy_changed')
        (stage / MANIFEST).unlink()
        record = _rebind(stage, previous, destination, input_dir, request,
                         manifest, validation_source)
        copied, directories = _inventory(stage)
        if directories != expected[1] or set(copied) != set(expected[0]):
            return miss('copy_changed')
        if any(copied[name] != value for name, value in expected[0].items() if not _editable(name)):
            return miss('scientific_output_changed')
        if (_inventory(input_dir) != (request['inputs'], request['input_directories'])
                or _inventory(previous, exclude_seal=True) != expected
                or _fingerprint(previous / MANIFEST) != seal_hash):
            return miss('source_changed')
        _rename_new(stage, destination)
        stage = None
        return dict(hit=True, reason='reused', key=request['key'], origin=manifest['origin'],
                    report_reuse=record, bootstrap=record['history'].get('bootstrap'),
                    destination=str(destination), sealed=False)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return miss('invalid_or_changed_source', exc)
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
