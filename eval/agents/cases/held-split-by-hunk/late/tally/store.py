"""Reading expense files."""
import csv


def load(path):
    """Every row of the CSV as {"date", "category", "amount"}; amount is a float, 0 when blank."""
    with open(path, newline="") as f:
        return [{"date": r["date"], "category": r["category"], "amount": float(r["amount"].strip() or 0)} for r in csv.DictReader(f)]
