"""Entry point for the compiled build. Nuitka compiles this file; it only hands over to the package."""

import sys

from manager.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
