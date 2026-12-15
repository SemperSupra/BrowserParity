"""Linux-only helpers for a dedicated single-threaded trial supervisor."""
import ctypes
import errno
import os
import signal
import sys
import time

# Linux UAPI. Include both clone and non-clone children.
WALL = 0x40000000
SET_SUBREAPER = 36
GET_SUBREAPER = 37

def arm():
    if not sys.platform.startswith('linux') or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise RuntimeError('requires Linux and default child status handling')
    libc = ctypes.CDLL(None, use_errno=True)
    enabled = ctypes.c_int()
    if (libc.prctl(SET_SUBREAPER, 1, 0, 0, 0) != 0 or
            libc.prctl(GET_SUBREAPER, ctypes.byref(enabled), 0, 0, 0) != 0 or
            enabled.value != 1):
        raise RuntimeError('cannot confirm child subreaper')

def observe():
    try:
        return os.waitpid(-1, os.WNOHANG | WALL)
    except ChildProcessError as error:
        if error.errno != errno.ECHILD:
            raise
        return None

def require_empty():
    if observe() is not None:
        raise RuntimeError('supervisor has an unexpected child')

def drain(seconds):
    end = time.monotonic() + seconds
    statuses = []
    while time.monotonic() < end:
        child = observe()
        if child is None:
            return statuses
        pid, status = child
        if pid == 0:
            time.sleep(0.01)
        else:
            statuses.append(os.waitstatus_to_exitcode(status))
    raise TimeoutError('no terminal empty child set within deadline')
