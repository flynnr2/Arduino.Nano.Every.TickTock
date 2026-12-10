#!/usr/bin/env python3
"""Stage shared analysis modules whose live APIs need only the standard library."""
import argparse
import ast
from pathlib import Path
import shutil
import sys

MODULES = ('air_density', 'operator_context')
OFFLINE_MODULES = {'earthquakes.py', 'phase.py', 'response.py', 'response_history.py'}
PYPROJECT = '''[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"
[project]
name = "pendulum-runtime-support"
version = "0.1.0"
requires-python = ">=3.11"
[tool.setuptools.packages.find]
include = ["pendulum_analysis*"]
namespaces = true
'''


def validate_source(root):
    root = Path(root)
    for name in MODULES:
        tree = ast.parse((root / 'pendulum_analysis' / (name + '.py')).read_text())
        # The shared density file also retains its unchanged, explicitly offline
        # NumPy array adapter. Live scalar APIs never call that adapter.
        if name == 'air_density':
            tree.body = [node for node in tree.body if not
                         (isinstance(node, ast.FunctionDef) and node.name == 'density_array')]
        for node in ast.walk(tree):
            imports = []
            if isinstance(node, ast.Import):
                imports = [alias.name.split('.')[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    raise ValueError(f'Shared runtime module {name} has an unstaged relative import')
                imports = [(node.module or '').split('.')[0]]
            if any(module not in sys.stdlib_module_names for module in imports):
                raise ValueError(f'Shared runtime module {name} requires a non-stdlib dependency')
    for source in (root / 'Raspberry.Pi/pendulum_pi').rglob('*.py'):
        if source.name in OFFLINE_MODULES:
            continue
        for node in ast.walk(ast.parse(source.read_text())):
            imports = []
            if isinstance(node, ast.Import):
                imports = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                if node.module == 'pendulum_analysis':
                    imports = ['pendulum_analysis.' + alias.name for alias in node.names]
                else:
                    imports = [node.module or '']
            for module in imports:
                if module == 'pendulum_analysis' or (module.startswith('pendulum_analysis.') and
                        module.split('.')[1] not in MODULES):
                    raise ValueError(f'Unpackaged live analysis import in {source.name}: {module}')


def stage(root, destination):
    root, destination = Path(root), Path(destination)
    validate_source(root)
    package = destination / 'pendulum_analysis'
    package.mkdir(parents=True)
    for name in MODULES:
        shutil.copyfile(root / 'pendulum_analysis' / (name + '.py'), package / (name + '.py'))
    (destination / 'pyproject.toml').write_text(PYPROJECT)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('destination', nargs='?', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        if args.check:
            validate_source(args.root)
        elif args.destination:
            stage(args.root, args.destination)
        else:
            parser.error('Provide a staging destination or --check')
    except (OSError, ValueError, SyntaxError) as error:
        raise SystemExit(str(error))
