"""PyLite: a small Python editor for beginners.

Start it with:  python main.py [folder]
"""
import sys

if sys.version_info < (3, 9):
    sys.exit("PyLite needs Python 3.9 or newer. You have %d.%d." % sys.version_info[:2])

from pylite.server import main

if __name__ == "__main__":
    main()
