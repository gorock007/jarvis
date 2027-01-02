import os
import tempfile
import unittest

from tally.store import load


class StoreTest(unittest.TestCase):
    def test_blank_amount_is_zero(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            with open(p, "w") as f:
                f.write("date,category,amount\n2026-11-02,food,\n2026-11-03,food, 2.5\n")
            self.assertEqual([r["amount"] for r in load(p)], [0.0, 2.5])


if __name__ == "__main__":
    unittest.main()
