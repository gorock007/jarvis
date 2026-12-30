"""The two lock kinds the bash modules use, honoured exactly per file, since an old bash
watcher can run beside a new Python command during an upgrade:

  MkdirLock  a directory as a lease: watch.pending.lock (30 s stale, checked after 50 tries
             0.1 s apart, as pending_lock), models.lock (stale past 2 minutes, checked on every
             try, 50 tries 0.2 s apart, as models_lock)
  FlockFile  a kernel flock(2) on a lock file: run-locks/<run>.write-lock, the lock perl's
             flock takes in RUN_SET_PL. fcntl.flock, never fcntl.lockf: on Linux POSIX record
             locks and flock(2) locks never see each other, so a lockf writer would race perl.
"""
import contextlib
import fcntl
import os
import time


def _age(path):
    try:
        return int(time.time()) - int(os.stat(path).st_mtime)
    except OSError:
        return None


class MkdirLock:
    def __init__(self, path, stale_sec, tries=50, interval=0.1, stale_each_try=False, stale_strict=False):
        self.path = path
        self.stale_sec = stale_sec
        self.tries = tries
        self.interval = interval
        self.stale_each_try = stale_each_try
        self.stale_strict = stale_strict  # find -mmin +2 is "older than", pending_lock's -ge 30 is "at least"
        self.held = False

    @classmethod
    def pending(cls, state):
        return cls(os.path.join(state, "watch.pending.lock"), 30, tries=50, interval=0.1)

    @classmethod
    def models(cls, state):
        return cls(os.path.join(state, "models.lock"), 120, tries=50, interval=0.2, stale_each_try=True, stale_strict=True)

    def _stale(self):
        a = _age(self.path)
        if a is None:
            return False
        return a > self.stale_sec if self.stale_strict else a >= self.stale_sec

    def _break(self):
        """A stale lock removed; False when it isn't stale, or can't be removed (a file in it, say): still held."""
        if not self._stale():
            return False
        try:
            os.rmdir(self.path)
        except FileNotFoundError:
            pass
        except OSError:
            return False
        return True

    def acquire(self):
        """True once held; False when it stays held by someone else (the caller says so, as bash does)."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        i = 0
        while True:
            try:
                os.mkdir(self.path)
                self.held = True
                return True
            except FileExistsError:
                pass
            if self.stale_each_try and self._break():
                continue
            i += 1
            if i >= self.tries:
                if not self.stale_each_try and self._break():
                    continue
                return False
            time.sleep(self.interval)

    def release(self):
        if self.held:
            with contextlib.suppress(OSError):
                os.rmdir(self.path)
            self.held = False

    def __enter__(self):
        if not self.acquire():
            raise TimeoutError("%s is held" % self.path)
        return self

    def __exit__(self, *exc):
        self.release()
        return False


class FlockFile:
    """An exclusive flock(2) on path (created 0600), blocking as perl's flock(LOCK_EX) does."""

    def __init__(self, path):
        self.path = path
        self.fd = None

    def __enter__(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)  # closing the descriptor releases the flock
            self.fd = None
        return False
