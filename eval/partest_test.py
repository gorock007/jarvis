"""eval/partest.py's own test: what the side-by-side run reports is what unittest would.

  python3 -I -B eval/partest_test.py
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
HEAD = "import os, sys, time, unittest\nsys.path.insert(0, %r)\nimport partest\n" % str(HERE)
TAIL = "\npartest.main()\n"


class PartestTest(unittest.TestCase):
    def go(self, body, *args, env=None):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.py")
            with open(p, "w") as f:
                f.write(HEAD + body + TAIL)
            r = subprocess.run([sys.executable, "-I", "-B", p, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, timeout=60, cwd=d, env=dict(os.environ, **(env or {})))
        return r.returncode, r.stdout

    def test_all_pass_each_once(self):
        rc, out = self.go("class T(unittest.TestCase):\n    pass\n"
                          "for i in range(300):\n    setattr(T, 'test_%03d' % i, lambda self, i=i: print('ran', i, flush=True))\n", "-j", "7")
        self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(int(x.split()[1]) for x in out.splitlines() if x.startswith("ran ")), list(range(300)))
        self.assertIn("Ran 300 tests", out)
        self.assertEqual(out.splitlines()[-1], "OK")

    def test_failure_error_and_unexpected_success(self):
        rc, out = self.go("class T(unittest.TestCase):\n"
                          "    def test_a(self): self.assertEqual(1, 2, 'planted')\n"
                          "    def test_b(self): raise OSError('boom')\n"
                          "    @unittest.expectedFailure\n    def test_c(self): pass\n"
                          "    def test_d(self): pass\n", "-j", "2")
        self.assertEqual(rc, 1, out)
        for want in ("FAIL: test_a", "planted", "ERROR: test_b", "OSError: boom", "UNEXPECTED SUCCESS: test_c", "Ran 4 tests", "FAILED (failures=3"):
            self.assertIn(want, out)
        self.assertNotIn("OK", out.splitlines())

    def test_a_worker_that_dies_is_a_failure_and_names_what_is_missing(self):
        rc, out = self.go("class T(unittest.TestCase):\n    def test_a(self): os._exit(0)\n    def test_b(self): time.sleep(0.2)\n", "-j", "2")
        self.assertEqual(rc, 1, out)
        self.assertIn("ended (status 0) before it reported", out)
        self.assertIn("test_a", out)
        self.assertIn("FAILED", out)

    def test_class_fixtures_and_a_failing_one(self):
        body = ("class T(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls): cls.x = [1]\n"
                "    @classmethod\n    def tearDownClass(cls): del cls.x\n"
                "    def test_a(self): self.assertEqual(self.x, [1])\n    def test_b(self): self.assertEqual(self.x, [1])\n")
        self.assertEqual(self.go(body, "-j", "1")[0], 0)
        rc, out = self.go(body.replace("cls.x = [1]", "raise OSError('no fixture')"), "-j", "2")
        self.assertEqual(rc, 1, out)
        self.assertIn("no fixture", out)

    def test_side_by_side_and_the_default(self):
        body = ("class T(unittest.TestCase):\n    pass\nfor i in range(4):\n"
                "    setattr(T, 'test_%d' % i, lambda self: (print('in', os.getpid(), flush=True), time.sleep(0.5)))\n")
        for jobs, at_once in (("4", True), ("1", False)):
            out = self.go(body, env={"PARTEST_JOBS": jobs})[1]
            self.assertIn("(%s side by side)" % jobs, out)
            pids = {x for x in out.splitlines() if x.startswith("in ")}
            self.assertEqual(len(pids) > 1, at_once, out)

    def test_zz_classes_wait_for_all_the_others(self):
        rc, out = self.go("class A(unittest.TestCase):\n    def test_a(self):\n        time.sleep(0.5)\n        open('left', 'w').close()\n"
                          "class ZZLast(unittest.TestCase):\n    def test_z(self): self.assertTrue(os.path.exists('left'))\n", "-j", "2")
        self.assertEqual(rc, 0, out)
        self.assertIn("Ran 2 tests", out)

    def test_shards_run_every_test_once_and_zz_in_each(self):
        body = ("class T(unittest.TestCase):\n    pass\nfor i in range(11):\n"
                "    setattr(T, 'test_%02d' % i, lambda self, i=i: print('ran', i, flush=True))\n"
                "class ZZLast(unittest.TestCase):\n    def test_z(self): print('last', flush=True)\n")
        ran = []
        for k in (1, 2, 3):
            rc, out = self.go(body, "--shard", "%d/3" % k, "-j", "2")
            self.assertEqual(rc, 0, out)
            self.assertEqual(out.splitlines().count("last"), 1, out)
            ran += [int(x.split()[1]) for x in out.splitlines() if x.startswith("ran ")]
        self.assertEqual(sorted(ran), list(range(11)))
        for bad in ("0/3", "4/3", "1", "a/b", ""):
            self.assertNotEqual(self.go(body, "--shard", bad)[0], 0, bad)

    def test_a_name_goes_to_unittest(self):
        rc, out = self.go("class T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): self.fail()\n", "T.test_a", "-v")
        self.assertEqual(rc, 0, out)
        self.assertIn("Ran 1 test", out)


if __name__ == "__main__":
    unittest.main()
