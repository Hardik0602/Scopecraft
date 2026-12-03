"""Small file-system helpers shared by several modules."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


def write_atomic(target: Path, data: bytes) -> None:
    """Write `data` to `target` through a temp file in the same folder plus a rename.

    Readers see either the old file or the new one, never a half-written file.
    Raises OSError on failure, after removing the temp file.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


#: Largest settings file read (config, project.json, registry, redaction profile). Real
#: ones are a few KB; the cap stops a huge file from being read into memory.
MAX_SETTINGS_FILE_BYTES = 1024 * 1024


class NotARegularFileError(OSError):
    """The path is a FIFO, a device, a folder or anything else that is not a file."""


class FileTooLargeError(OSError):
    """The file is larger than the cap for settings files."""


def read_small_file(path: Path, max_bytes: int = MAX_SETTINGS_FILE_BYTES) -> bytes:
    """Read a small settings file without ever blocking on it (M9 security review 3).

    Opened with O_NONBLOCK, then the open file itself (not the path) must be a regular
    file of at most `max_bytes`: a FIFO, `/dev/zero` or a huge file that a program of the
    user put in its place cannot hang or flood the caller. Raises OSError, as `open`
    would (FileNotFoundError, PermissionError, NotARegularFileError, FileTooLargeError).
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise NotARegularFileError(f"{path} is not a regular file")
        if info.st_size > max_bytes:
            raise FileTooLargeError(f"{path} is larger than {max_bytes} bytes")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise FileTooLargeError(f"{path} is larger than {max_bytes} bytes")
    return data
