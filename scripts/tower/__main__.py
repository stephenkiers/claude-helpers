"""``python3 -m scripts.tower``: the Tower command line."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
