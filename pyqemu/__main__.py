# SPDX-License-Identifier: GPL-2.0-or-later
"""Entry point for ``python -m pyqemu <target.py> [args]`` (U445, D82)."""

import sys

from .cli import main

if __name__ == '__main__':
    sys.exit(main())
