import contextlib
import io
import unittest

from tally.__main__ import main


class HelpTest(unittest.TestCase):
    def test_help(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["--help"]), 0)
        self.assertIn("tally report", out.getvalue())


if __name__ == "__main__":
    unittest.main()
