"""python3 -m tally report <file.csv>"""
import sys

from .report import by_category, render
from .store import load


def main(argv):
    if len(argv) != 2 or argv[0] != "report":
        print(__doc__, file=sys.stderr)
        return 2
    print(render(by_category(load(argv[1]))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
