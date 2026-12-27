"""Prepare a fresh candidate using verified wheels from the shared installation."""
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

from release_manifest import verify


PROJECTS = ('pendulum_pi', 'pendulum_runtime_support')
STANDARD_BUILD = 10


def file_entry(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Expected a regular file: {path}')
    data = path.read_bytes()
    return dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())


def reusable(root, staging):
    """Return None for an unsupported baseline. Never hide an integrity failure."""
    pointer = root / 'installed-manifest.json'
    if not pointer.is_symlink():
        return None
    path = pointer.resolve(strict=True)
    producer = path.parent
    if (producer.parent != root / 'releases' or path.name != 'manifest.json'
            or not re.fullmatch(r'[0-9a-f]{12}-\d{8}T\d{6}Z-\d+', producer.name)
            or (root / 'venv').resolve(strict=True) != producer / 'venv'):
        raise ValueError('Shared environment does not match its producer release')
    for item in (root, root / 'releases', producer, path, producer / 'wheels', producer / 'venv'):
        info = item.lstat()
        if item.is_symlink() or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError(f'Untrusted producer path: {item}')
    manifest = verify(producer)
    if not manifest['source_revision'].startswith(producer.name[:12]):
        raise ValueError('Producer release ID differs from its manifest')
    if manifest['python'] != sys.version or manifest['platform'] != platform.platform():
        return None
    for project in ('pi', 'runtime'):
        name = project + '/pyproject.toml'
        if manifest['source'].get(name) != file_entry(staging / name):
            return None

    # pip is not one of the retained application wheels. Match the installed
    # toolchain so a packaging tool update cannot widen a selective release.
    versions = [d['version'] for d in manifest['dependencies'] if d['name'].lower() == 'pip']
    if (len(versions) != 1 or not re.fullmatch(r'\d+(?:\.\d+)+', versions[0])
            or int(versions[0].split('.')[0]) < 23):
        return None
    generators = set()
    for project in PROJECTS:
        metadata = [name for name in manifest['environment'] if re.fullmatch(
            rf'lib/python[^/]+/site-packages/{project}-[^/]+\.dist-info/WHEEL', name)]
        if len(metadata) != 1:
            return None
        wheel = producer / 'venv' / metadata[0]
        if wheel.is_symlink():
            raise ValueError('Unexpected symlink in build metadata')
        generator = re.search(r'^Generator: setuptools \((\d+(?:\.\d+)+)\)$', wheel.read_text(), re.M)
        if not generator or int(generator[1].split('.')[0]) < 71:
            return None
        generators.add(generator[1])
    if len(generators) != 1:
        return None

    # Older Python environments can include seeded setuptools without a
    # corresponding wheel. Such an environment needs a conventional rebuild.
    required = {re.sub(r'[-_.]+', '_', d['name'].lower()) for d in manifest['dependencies']} - {'pip'}
    dependencies = []
    for name, entry in manifest['dependency_artifacts'].items():
        artifact = producer / 'wheels' / name
        if Path(name).name != name or artifact.is_symlink() or 'symlink' in entry:
            raise ValueError('Unexpected path in producer wheel inventory')
        if not name.endswith('.whl'):
            return None
        project = re.sub(r'[_.]+', '_', name.split('-', 1)[0].lower())
        if project not in required:
            return None
        required.remove(project)
        if project not in PROJECTS:
            dependencies.append(artifact)
    if required or not dependencies:
        return None
    return producer, dependencies, versions[0], generators.pop()


def prepare(root, staging, release):
    inputs = reusable(root, staging)
    if inputs is None:
        return STANDARD_BUILD
    producer, dependencies, pip, setuptools = inputs
    print(f'Reusing {len(dependencies)} verified third-party wheels from {producer.name}. '
          f'Rebuilding both projects with pip {pip} and setuptools {setuptools}.', flush=True)
    wheels, candidate = release / 'wheels', release / 'venv'
    wheels.mkdir()
    for source in dependencies:
        # Independent files keep retention, permissions and rollback local to each release.
        shutil.copyfile(source, wheels / source.name)
    launcher = [str(producer / 'venv/bin/python'), '-I', '-B', '-m', 'pip',
                '--disable-pip-version-check', '--python']
    with tempfile.TemporaryDirectory(prefix='pendulum-builder-') as temporary:
        builder = Path(temporary) / 'venv'
        subprocess.run([sys.executable, '-I', '-m', 'venv', '--without-pip', builder, candidate], check=True)
        for environment, tool in ((builder, 'setuptools==' + setuptools), (candidate, 'pip==' + pip)):
            subprocess.run([*launcher, environment, 'install', '--only-binary=:all:', '--no-deps',
                            '--no-compile', tool], check=True)
        # Build once per project in the same disposable environment. No build
        # tooling or generated temporary directory enters the runtime inventory.
        subprocess.run([*launcher, builder, 'wheel', '--no-index', '--no-deps', '--no-build-isolation',
                        '--wheel-dir', wheels, staging / 'pi', staging / 'runtime'], check=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(prepare(*map(Path, sys.argv[1:])))
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f'Verified wheel preparation failed: {error}')
