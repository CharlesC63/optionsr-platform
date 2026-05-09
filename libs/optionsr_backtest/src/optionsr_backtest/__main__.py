"""Allow ``python -m optionsr_backtest`` invocation."""

from __future__ import annotations

import sys

from optionsr_backtest.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
