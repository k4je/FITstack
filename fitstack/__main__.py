"""Allow running FITstack via `python3 -m fitstack`."""

import sys
from fitstack.cli import main

if __name__ == "__main__":
    sys.exit(main())
