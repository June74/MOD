"""Private local state and cross-platform process election."""

from __future__ import annotations

import os
from pathlib import Path

from .config import GatewayError


def state_directory(path: Path) -> Path:
    path = path.expanduser().absolute()
    if path.is_symlink():
        raise GatewayError("State directory must not be a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        stat = path.stat()
        if stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise GatewayError("State directory must be owned by you with mode 0700")
    return path.resolve()


class FileLock:
    def __init__(self, path: Path):
        self.path, self.file = path, None

    def acquire(self) -> bool:
        self.file = open(self.path, "a+b")
        if os.name != "nt":
            import fcntl

            try:
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.close()
                return False
        else:
            import msvcrt

            self.file.seek(0)
            # Locking beyond EOF is supported. Reading a byte another process locked
            # raises PermissionError on Windows, so do not read/initialize that byte.
            try:
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                self.close()
                return False
        return True

    def close(self):
        if self.file:
            self.file.close()
            self.file = None

    def __enter__(self):
        if not self.acquire():
            raise GatewayError("Another broker owns this state directory")
        return self

    def __exit__(self, *_):
        self.close()


def windows_job_restricts_lifetime() -> bool:
    if os.name != "nt":
        return False
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.IsProcessInJob.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
    ]
    inside = ctypes.c_int()
    if not kernel.IsProcessInJob(kernel.GetCurrentProcess(), None, ctypes.byref(inside)):
        raise GatewayError("Cannot determine Windows job ownership; start the broker separately")
    # Conservatively require explicit broker startup from outside the AI client's job.
    return bool(inside.value)
