"""Aktiviert das projekteigene venv beim Skriptaufruf."""

import os
import sys

_venv_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".venv")
_venv_python = os.path.join(_venv_dir, "bin", "python3")

# sys.prefix statt realpath(sys.executable): venv-python ist ein Symlink auf das System-Python
if os.path.exists(_venv_python) and os.path.realpath(sys.prefix) != os.path.realpath(
    _venv_dir
):
    os.execv(_venv_python, [_venv_python] + sys.argv)
