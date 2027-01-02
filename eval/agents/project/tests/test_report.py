import unittest

from tally.report import by_category, render


class ReportTest(unittest.TestCase):
    def test_largest_first(self):
        rows = [{"category": "food", "amount": 5.0}, {"category": "rent", "amount": 900.0}, {"category": "food", "amount": 2.5}]
        self.assertEqual(list(by_category(rows).items()), [("rent", 900.0), ("food", 7.5)])

    def test_render(self):
        self.assertEqual(render({"food": 7.5}), "food               7.50")


if __name__ == "__main__":
    unittest.main()
