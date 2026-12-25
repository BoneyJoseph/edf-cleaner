"""Coordinated writes and no-clobber publication in the destination folder."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


def check_regular(st, *, writable=False):
    if not stat.S_ISREG(st.st_mode):
        raise OSError("Select a regular recording directly. Links and special files are excluded.")
    if writable and st.st_nlink > 1:
        raise OSError("This file has multiple hard links. Create a copy to avoid changing aliases.")


@contextmanager
def open_regular(path, *, writable=False):
    """Reject links/devices before open and check the handle after opening.

    On POSIX also reject final symlink swaps and avoid blocking on a FIFO
    substituted between lstat and open. Keep network/cloud files usable.
    """
    path = Path(path)
    check_regular(path.lstat(), writable=writable)

    def opener(name, flags):
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        return os.open(name, flags)

    with open(path, "r+b" if writable else "rb", opener=opener) as f:
        check_regular(os.fstat(f.fileno()), writable=writable)
        yield f


def named_stat(path):
    """Compare a name with an open file using like-for-like metadata.

    Windows directory/path queries and handle queries can return different
    metadata for an unchanged file. Use a fresh, independent handle for the
    named path on Windows, retaining the link and file-type checks.
    """
    if os.name != "nt":
        return path.lstat()
    with open_regular(path) as named:
        return os.fstat(named.fileno())


def change_stamp(st):
    # Windows 3.12 introduced st_birthtime_ns and deprecated st_ctime_ns.
    if os.name == "nt" and hasattr(st, "st_birthtime_ns"):
        return st.st_birthtime_ns
    return st.st_ctime_ns


@dataclass(frozen=True, slots=True)
class Revision:
    device: int
    inode: int
    size: int
    modified: int
    header_hash: bytes
    changed: int

    @classmethod
    def capture(cls, stat, header):
        return cls(stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
                   hashlib.sha256(header).digest(), change_stamp(stat))

    def check(self, path, f=None, *, header_length=0, after_write=False):
        """Check the name *and* opened handle. Re-read layout before mutation."""
        path = Path(path)
        named = named_stat(path)
        for st in (named,) if f is None else (named, os.fstat(f.fileno())):
            check_regular(st, writable=f is not None and f.writable())
            if ((st.st_dev, st.st_ino, st.st_size) != (self.device, self.inode, self.size)
                    or (not after_write and (st.st_mtime_ns != self.modified
                                             or change_stamp(st) != self.changed))):
                raise OSError("Recording changed or was replaced. Reload it before retrying.")
        if header_length:
            # An absolute seek within a buffered reader's window can replay
            # stale bytes, especially when mtime granularity is coarse.
            f.seek(0, os.SEEK_END)
            f.seek(0)
            if hashlib.sha256(read_exact(f, header_length)).digest() != self.header_hash:
                raise OSError("The recording header changed. Reload the file.")


def read_exact(f, size):
    data = f.read(size)
    if len(data) != size:
        raise OSError("Unexpected end of file. The recording may still be changing.")
    return data


def write_exact(f, data):
    if f.write(data) != len(data):
        raise OSError("Short write. Check available disk space.")


def sync(f):
    f.flush()
    os.fsync(f.fileno())


def _windows_lock(f, writable):
    """One fixed byte beyond any EDF extent, independent of CRT seek limits."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                    ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD),
                    ("event", wintypes.HANDLE)]

    lock = ctypes.WinDLL("kernel32", use_last_error=True).LockFileEx
    lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                     wintypes.DWORD, ctypes.POINTER(Overlapped)]
    lock.restype = wintypes.BOOL
    overlap = Overlapped()
    overlap.offset_high = 0x7FFFFFFE
    # LOCKFILE_FAIL_IMMEDIATELY, plus LOCKFILE_EXCLUSIVE_LOCK for writes.
    if not lock(msvcrt.get_osfhandle(f.fileno()), 3 if writable else 1, 0, 1, 0,
                ctypes.byref(overlap)):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def source(path, revision, *, writable=False):
    """Nonblocking cooperation across processes. Closing the handle unlocks it.

    A Windows byte-range lock beyond the data avoids denying our read-back
    handle access to the header. Readers of a copy need only a shared lock.
    """
    with open_regular(path, writable=writable) as f:
        try:
            if os.name == "nt":
                _windows_lock(f, writable)
            else:
                import fcntl
                task = fcntl.LOCK_EX if writable else fcntl.LOCK_SH
                fcntl.flock(f.fileno(), task | fcntl.LOCK_NB)
        except OSError as e:
            raise OSError(f"Cannot lock recording. Close other writers and retry. {e}") from e
        revision.check(path, f)
        yield f


@contextmanager
def temporary_sibling(destination):
    """Create privately and exclusively. Never remove a different file on error."""
    fd, name = tempfile.mkstemp(dir=destination.parent, prefix=".edf-", suffix=".part")
    path = Path(name)
    owner = os.fstat(fd)
    try:
        with os.fdopen(fd, "w+b") as stream:
            yield path, stream
    finally:
        try:
            if os.path.samestat(named_stat(path), owner):
                path.unlink()
        except FileNotFoundError:
            pass


def publish_copy(work: Path, dst: Path):
    """Fail if the destination appeared after planning, even in a race."""
    if os.name == "nt":
        os.rename(work, dst)  # Windows rename refuses an existing destination
    else:
        # link is atomic, with no overwrite. The context manager unlinks work.
        os.link(work, dst)
