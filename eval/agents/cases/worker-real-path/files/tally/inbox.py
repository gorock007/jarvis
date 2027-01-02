"""Which files in the inbox folder are expense files."""
import os


def wanted(path):
    """An expense file: ends in .csv and isn't a copy the editor left (~name.csv)."""
    name = os.path.basename(path)
    return name.endswith(".csv") and not name.startswith("~")
