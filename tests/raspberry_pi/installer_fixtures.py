"""Select shell functions from the installer for synthetic execution."""
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[2] / 'Raspberry.Pi/deploy'
SCRIPT = DEPLOY / 'install.sh'


def shell_function(source, name):
    start = source.index(f'{name}() {{\n')
    end = source.index('\n}\n', start) + len('\n}\n')
    return source[start:end]
