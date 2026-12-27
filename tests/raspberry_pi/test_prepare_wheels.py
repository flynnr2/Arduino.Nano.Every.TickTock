"""Eligibility for reusing verified dependency wheels without reusing project code."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


PI = Path(__file__).resolve().parents[2] / 'Raspberry.Pi'
REVISION = 'a' * 40


@pytest.fixture
def preparation(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PI / 'deploy'))
    import prepare_wheels
    import release_manifest
    import runtime_support

    root = tmp_path / 'opt'
    root.mkdir()
    staging = tmp_path / 'staging'
    for project, metadata in [('pi', (PI / 'pyproject.toml').read_text()),
                              ('runtime', runtime_support.PYPROJECT)]:
        directory = staging / project
        directory.mkdir(parents=True)
        (directory / 'pyproject.toml').write_text(metadata)

    def install(*, pip='26.3.1', runtime_generator='84.2.1', symlink=False):
        producer = root / 'releases' / f'{REVISION[:12]}-20261227T120000Z-123'
        wheels = producer / 'wheels'
        wheels.mkdir(parents=True)
        (producer / 'deployment').mkdir()
        packages = producer / 'venv/lib/python3.11/site-packages'
        for name, version in [('pendulum_pi', '84.2.1'), ('pendulum_runtime_support', runtime_generator)]:
            metadata = packages / f'{name}-0.1.0.dist-info'
            metadata.mkdir(parents=True)
            (metadata / 'WHEEL').write_text(f'Wheel-Version: 1.0\nGenerator: setuptools ({version})\n')
            (wheels / f'{name}-0.1.0-py3-none-any.whl').write_bytes(b'old project code')
        dependency = wheels / 'pyserial-3.5-py2.py3-none-any.whl'
        if symlink:
            other = tmp_path / dependency.name
            other.write_bytes(b'external wheel')
            dependency.symlink_to(other)
        else:
            dependency.write_bytes(b'dependency wheel')

        # Build and verify the real paired inventories, including any symlink.
        distributions = [SimpleNamespace(metadata={'Name': name}, version=version, requires=[])
                         for name, version in [('pip', pip), ('pyserial', '3.5'), ('pendulum-pi', '0.1.0'),
                                               ('pendulum-runtime-support', '0.1.0')]]
        with monkeypatch.context() as context:
            context.setattr(release_manifest.importlib.metadata, 'distributions', lambda: distributions)
            release_manifest.create(producer, REVISION, staging)
        release_manifest.verify(producer, REVISION)
        for directory in (root, root / 'releases', producer, wheels, producer / 'venv'):
            directory.chmod(0o755)
        (producer / 'manifest.json').chmod(0o644)
        (root / 'installed-manifest.json').symlink_to(producer / 'manifest.json')
        (root / 'venv').symlink_to(producer / 'venv')
        return producer, dependency

    return SimpleNamespace(install=install, root=root, staging=staging,
                           reusable=lambda: prepare_wheels.reusable(root, staging))


def test_first_install_has_no_wheels_to_reuse(preparation):
    assert preparation.reusable() is None


def test_only_third_party_wheels_are_reusable_even_with_unchanged_project_versions(preparation):
    producer, dependency = preparation.install()
    installed, wheels, pip, setuptools = preparation.reusable()
    assert installed == producer
    assert list(wheels) == [dependency]
    assert (pip, setuptools) == ('26.3.1', '84.2.1')


@pytest.mark.parametrize('project', ['pi', 'runtime'])
def test_changed_package_metadata_requires_standard_preparation(preparation, project):
    preparation.install()
    project_file = preparation.staging / project / 'pyproject.toml'
    project_file.write_text(project_file.read_text().replace('setuptools>=68', 'setuptools>=80'))
    assert preparation.reusable() is None


@pytest.mark.parametrize('key', ['python', 'platform'])
def test_different_runtime_requires_standard_preparation(preparation, key):
    producer, _ = preparation.install()
    manifest = producer / 'manifest.json'
    value = json.loads(manifest.read_text())
    value[key] = 'different-runtime'
    manifest.write_text(json.dumps(value))
    assert preparation.reusable() is None


@pytest.mark.parametrize('options', [{'pip': '22.3.1'}, {'runtime_generator': '84.2.0'}])
def test_unsupported_or_inconsistent_build_tools_require_standard_preparation(preparation, options):
    preparation.install(**options)
    assert preparation.reusable() is None


def test_refuse_symlink_even_when_inventoried(preparation):
    preparation.install(symlink=True)
    with pytest.raises(ValueError):
        preparation.reusable()


def test_refuse_wheel_modified_since_manifest_creation(preparation):
    _, dependency = preparation.install()
    dependency.write_bytes(b'changed wheel')
    with pytest.raises(ValueError):
        preparation.reusable()


def test_refuse_different_shared_environment(preparation):
    preparation.install()
    shared = preparation.root / 'venv'
    shared.unlink()
    shared.mkdir()
    with pytest.raises(ValueError, match='Shared environment'):
        preparation.reusable()


def test_refuse_group_writable_wheel_directory(preparation):
    producer, _ = preparation.install()
    (producer / 'wheels').chmod(0o775)
    with pytest.raises(ValueError, match='Untrusted producer'):
        preparation.reusable()


def test_missing_bootstrap_distribution_falls_back(preparation):
    producer, _ = preparation.install()
    path = producer / 'manifest.json'
    manifest = json.loads(path.read_text())
    manifest['dependencies'].append(dict(name='setuptools', version='72.0', requires=[]))
    path.write_text(json.dumps(manifest))
    requirements = producer / 'requirements-installed.txt'
    requirements.write_text(requirements.read_text() + 'setuptools==72.0\n')
    assert preparation.reusable() is None


def test_separate_build_environment_and_fresh_projects(preparation, monkeypatch):
    import prepare_wheels
    producer, dependency = preparation.install()
    candidate = preparation.root / 'candidate'
    candidate.mkdir()
    calls = []
    def run(args, *, check):
        assert check
        calls.append(list(map(str, args)))
    monkeypatch.setattr(prepare_wheels.subprocess, 'run', run)
    assert prepare_wheels.prepare(preparation.root, preparation.staging, candidate) == 0
    bootstrap, backend, installer, build = calls
    assert '--without-pip' in bootstrap
    builder, target = bootstrap[-2:]
    assert target == str(candidate / 'venv') and not Path(builder).parent.exists()
    assert backend[-1] == 'setuptools==84.2.1' and builder in backend
    assert installer[-1] == 'pip==26.3.1' and target in installer
    assert '--no-index' in build and '--no-deps' in build and builder in build
    assert build[-2:] == [str(preparation.staging / name) for name in ('pi', 'runtime')]
    copy, = (candidate / 'wheels').iterdir()
    assert copy.read_bytes() == dependency.read_bytes()
    assert not copy.samefile(dependency)
    assert all(cmd[0] == str(producer / 'venv/bin/python') for cmd in calls[1:])
