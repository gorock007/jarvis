import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class CliTest(unittest.TestCase):
    def test_sample(self):
        out = subprocess.run([sys.executable, "-m", "tally", "report", "sample.csv"], cwd=os.path.dirname(HERE), stdout=subprocess.PIPE).stdout.decode()
        with open(os.path.join(HERE, "expected", "sample.txt")) as f:
            self.assertEqual(out, f.read())


if __name__ == "__main__":
    unittest.main()
