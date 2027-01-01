"""Run one unittest file's tests side by side, for suites whose tests mostly wait.

A file's __main__ calls main(). With no arguments, or -j N, its tests are handed one at a
time to N processes forked from this one (a slow test holds up only its own process), and
the end of the output reads as unittest's own: each failure in full, "Ran N tests in S",
then OK or FAILED. Any other argument goes to unittest.main() unchanged, in one process
(a test's name, -v, -k…). PARTEST_JOBS=N sets the default; 1 is one process, in order.

--shard K/N (before -j, or alone) keeps every Nth test, from the Kth: N machines that each run
one K between them run every test once. ZZ classes, below, run in every shard.

Only for tests that share nothing: each needs its own temp dir, socket and processes.
A class named ZZ… runs once all the others are done: it checks what they left behind.
"""
import os
import pickle
import sys
import tempfile
import time
import unittest


def tests_of(module):
    def flat(suite):
        for t in suite:
            if isinstance(t, unittest.TestSuite):
                yield from flat(t)
            else:
                yield t
    return list(flat(unittest.defaultTestLoader.loadTestsFromModule(module)))


def default_jobs(most):
    n = os.environ.get("PARTEST_JOBS", "")
    if n.isdigit() and int(n) > 0:
        return int(n)
    return max(1, min(most, os.cpu_count() or 1))


def _worker(tests, turns, out):
    """Take the next test's number from the pipe until it is empty; leave the results in out."""
    result, done = unittest.TestResult(), []
    while True:
        b = os.read(turns, 2)  # whole numbers: the parent wrote them all before any fork, 2 bytes each
        if len(b) < 2:
            break
        i = int.from_bytes(b, "big")
        unittest.TestSuite([tests[i]]).run(result)
        result._previousTestClass = None  # its class was torn down with it: the next test sets its own up again
        done.append(i)
    bad = [(kind, str(t), t.shortDescription() or "", text)
           for kind, rows in (("ERROR", result.errors), ("FAIL", result.failures)) for t, text in rows]
    bad += [("UNEXPECTED SUCCESS", str(t), "", "") for t in result.unexpectedSuccesses]
    with open(out, "wb") as f:
        pickle.dump((done, bad, len(result.skipped)), f)


def run(tests, jobs):
    """True when every test ran and passed."""
    start, jobs = time.monotonic(), max(1, min(jobs, len(tests)))
    done, bad, skipped, died = [], [], 0, []
    with tempfile.TemporaryDirectory(prefix="partest.") as d:
        for last in (False, True):
            group = [i for i, t in enumerate(tests) if type(t).__name__.startswith("ZZ") == last]
            turns, w = os.pipe()
            os.write(w, b"".join(i.to_bytes(2, "big") for i in group))  # far under a pipe's 16 KiB
            os.close(w)
            pids = {}
            for k in range(min(jobs, len(group))):
                sys.stdout.flush()
                sys.stderr.flush()
                pid = os.fork()
                if not pid:
                    rc = 1
                    try:
                        _worker(tests, turns, os.path.join(d, "%d.%d" % (last, k)))
                        rc = 0
                    except BaseException:  # noqa: B902 - a worker that dies is reported by the parent, not by unwinding into it
                        import traceback
                        traceback.print_exc()
                    finally:
                        sys.stdout.flush()
                        sys.stderr.flush()
                        os._exit(rc)
                pids[pid] = k
            os.close(turns)
            for pid, k in pids.items():
                st = os.waitpid(pid, 0)[1]
                try:
                    with open(os.path.join(d, "%d.%d" % (last, k)), "rb") as f:
                        a, b, c = pickle.load(f)
                except (OSError, EOFError, pickle.UnpicklingError):
                    died.append("process %d of %d ended (status %d) before it reported" % (k + 1, len(pids), st))
                    continue
                done, bad, skipped = done + a, bad + b, skipped + c
    ran = set(done)
    lost = [str(t) for i, t in enumerate(tests) if i not in ran]
    for kind, name, desc, text in bad:
        print("=" * 70 + "\n%s: %s%s\n" % (kind, name, "\n" + desc if desc else "") + "-" * 70 + "\n" + text)
    if died or lost:
        print("=" * 70 + "\nERROR: %d tests with no result\n" % len(lost) + "-" * 70)
        print("\n".join(died + ["  " + n for n in lost]) + "\n")
    print("-" * 70)
    print("Ran %d tests in %.3fs (%d side by side)\n" % (len(done), time.monotonic() - start, jobs))
    ok = not (bad or died or lost)
    if ok:
        print("OK" if not skipped else "OK (skipped=%d)" % skipped)
    else:
        print("FAILED (failures=%d, no result=%d)" % (len(bad), len(lost)))
    sys.stdout.flush()
    return ok


def shard_of(tests, spec):
    """The tests of shard "K/N"; None when it isn't one."""
    k, _, n = spec.partition("/")
    if not (k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        return None
    last = [t for t in tests if type(t).__name__.startswith("ZZ")]
    return [t for t in tests if t not in last][int(k) - 1::int(n)] + last


def main(most=16):
    """The whole of a test file's __main__. most: the default is a process per CPU, at most this many."""
    args = sys.argv[1:]
    tests = None
    if args[:1] == ["--shard"]:
        tests = shard_of(tests_of(sys.modules["__main__"]), args[1]) if len(args) > 1 else None
        if tests is None or args[2:3] not in ([], ["-j"]):
            sys.exit("usage: %s [--shard K/N] [-j N | unittest's arguments]" % os.path.basename(sys.argv[0]))
        args = args[2:]
    if args[:1] == ["-j"]:
        if len(args) != 2 or not args[1].isdigit() or int(args[1]) < 1:
            sys.exit("usage: %s [-j N | unittest's arguments]" % os.path.basename(sys.argv[0]))
        jobs = int(args[1])
    elif args:
        unittest.main()
    else:
        jobs = default_jobs(most)
    sys.exit(not run(tests_of(sys.modules["__main__"]) if tests is None else tests, jobs))
