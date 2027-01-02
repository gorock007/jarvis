import unittest

from tally.export import to_csv


class ExportTest(unittest.TestCase):
    def test_header_then_one_line_each(self):
        self.assertEqual(to_csv({"rent": 900.0, "food": 7.5}).split("\n"), ["category,total", "rent,900.00", "food,7.50"])

    def test_a_comma_in_a_name_is_quoted(self):
        self.assertEqual(to_csv({"food, drink": 1.0}).split("\n")[1], '"food, drink",1.00')


if __name__ == "__main__":
    unittest.main()
