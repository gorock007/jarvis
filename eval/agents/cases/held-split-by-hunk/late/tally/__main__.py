"""python3 -m tally report <file.csv> [--csv]"""
import sys

from .export import to_csv
from .report import by_category, render
from .store import load


def main(argv):
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    as_csv = "--csv" in argv
    argv = [a for a in argv if a != "--csv"]
    if len(argv) != 2 or argv[0] != "report":
        print(__doc__, file=sys.stderr)
        return 2
    print((to_csv if as_csv else render)(by_category(load(argv[1]))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
