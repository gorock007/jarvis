import unittest

from tally.inbox import wanted


class InboxTest(unittest.TestCase):
    def test_csv(self):
        self.assertTrue(wanted("in/nov.csv"))

    def test_editor_copy(self):
        self.assertFalse(wanted("in/~nov.csv"))


if __name__ == "__main__":
    unittest.main()
