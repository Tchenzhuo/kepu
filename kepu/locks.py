"""PID lock files (V2 5.1): `<path>.lock` holds the owner's PID. A lock whose process is gone is stale and taken
over; a live one makes the second writer stop instead of trampling the same episode or render directory."""
from __future__ import annotations

import os
import sys
from pathlib import Path


class LockError(RuntimeError):
    pass


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":                 # os.kill(pid, 0) would send CTRL_C_EVENT on Windows
        import ctypes
        k = ctypes.windll.kernel32
        hnd = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not hnd:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(hnd, ctypes.byref(code))
        k.CloseHandle(hnd)
        return bool(ok) and code.value == 259     # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class PidLock:
    def __init__(self, path: Path, what: str = ""):
        self.path, self.what, self.held = Path(path), what or str(path), False

    def owner(self) -> int | None:
        try:
            return int(self.path.read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(f"{os.getpid()}\n")
                self.held = True
                return self
            except FileExistsError:
                pid = self.owner()
                if pid == os.getpid():
                    return self
                if pid is not None and pid_alive(pid):
                    raise LockError(f"{self.what} is locked by running process {pid} ({self.path})")
                self.path.unlink(missing_ok=True)       # stale lock: its process is gone
        raise LockError(f"could not take {self.path}")

    def release(self):
        if self.held and self.owner() == os.getpid():
            self.path.unlink(missing_ok=True)
        self.held = False

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
