"""Cooperative, Linux/POSIX scratch admission and finalization; not a test runner.

Only the current invocation's fresh workspace can be deleted. Legacy cleanup,
build retention, process supervision and archive management stay project-owned.
See ARTIFACT_LIFECYCLE.md for the caller's consumer/preservation obligations.
"""
from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

MiB = 1024 ** 2
GiB = 1024 ** 3
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_OWNER = ".dsm-artifact-pool.json"
_RUN = ".dsm-artifact-run.json"


class ArtifactError(RuntimeError):
    """Ownership, consumer, concurrency or finalization refusal."""


class CapacityError(ArtifactError):
    """Stop new output; this is not a warning or PASS result."""


@dataclass(frozen=True)
class Limits:
    run_bytes: int = 2 * GiB
    pool_bytes: int = 5 * GiB
    headroom_bytes: int = 10 * GiB
    large_bytes: int = 256 * MiB

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            if type(value) is not int or value < (0 if name == "headroom_bytes" else 1):
                raise ValueError(f"invalid byte limit: {name}")


def _absolute(path: Path | str) -> Path:
    path = Path(path)
    if ".." in path.parts:
        raise ArtifactError("traversal paths are not allowed")
    return Path(os.path.abspath(path))


def _descend(fd: int, parts: tuple[str, ...]) -> int:
    current = os.dup(fd)
    try:
        for part in parts:
            following = os.open(part, _DIR, dir_fd=current)
            os.close(current)
            current = following
        return current
    except BaseException:
        os.close(current)
        raise


def _directory(path: Path) -> int:
    fd = os.open(path.anchor, _DIR)
    try:
        return _descend(fd, path.parts[1:])
    finally:
        os.close(fd)


def _regular(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ArtifactError("expected a single-link regular file")
    return info


def _read_json(fd: int, name: str) -> dict:
    with os.fdopen(os.open(name, os.O_RDONLY | _FILE, dir_fd=fd), "r") as stream:
        if _regular(stream.fileno()).st_size > 64 * 1024:
            raise ArtifactError("oversized ownership marker")
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ArtifactError("invalid ownership marker")
    return value


def _write_json(fd: int, name: str, value: dict) -> None:
    with os.fdopen(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE,
                           0o600, dir_fd=fd), "w") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.fsync(fd)


def _publish_json(path: Path, value: dict) -> None:
    """Durable publication without overwriting an existing result."""
    fd = _directory(path.parent)
    temporary = f".dsm-receipt-{uuid.uuid4().hex}"
    published = False
    try:
        _write_json(fd, temporary, value)
        original = os.stat(temporary, dir_fd=fd, follow_symlinks=False)
        os.link(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd,
                follow_symlinks=False)
        published = True
        os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)
    except BaseException:
        if published:
            current = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if (original.st_dev, original.st_ino) == (current.st_dev, current.st_ino):
                os.unlink(path.name, dir_fd=fd)
        raise
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def _available(fd: int) -> int:
    space = os.fstatvfs(fd)
    return space.f_bavail * space.f_frsize


def _measure(fd: int, device: int) -> int:
    total = 0
    for name in os.listdir(fd):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if info.st_dev != device:
            raise ArtifactError("mounted output is outside the owned scope")
        if stat.S_ISDIR(info.st_mode):
            child = os.open(name, _DIR, dir_fd=fd)
            try:
                total += _measure(child, device)
            finally:
                os.close(child)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            total += info.st_size
        else:
            raise ArtifactError("symlink, hardlink or special file in scratch")
    return total


def _digest(fd: int) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while chunk := os.read(fd, MiB):
        digest.update(chunk)
    return digest.hexdigest()


class ScratchWorkspace:
    """One fresh synchronous run, serialized with all users of the same pool.

    Parents must exist. A pre-existing root must already be helper-owned. No API
    adopts or deletes old runs. Incomplete runs count against later admission.
    """

    def __init__(self, root: Path | str, *, expected_peak_bytes: int,
                 consumers: set[str], limits: Limits = Limits(),
                 capture_campaign: bool = False):
        if type(expected_peak_bytes) is not int or expected_peak_bytes < 0:
            raise ValueError("expected_peak_bytes must be a nonnegative integer")
        if any(not isinstance(name, str) or not name.strip() for name in consumers):
            raise ValueError("consumers must have explicit names")
        self.root = _absolute(root)
        if self.root == Path(self.root.anchor):
            raise ArtifactError("a filesystem root cannot be a scratch pool")
        self.limits = limits
        self.expected = expected_peak_bytes
        self.pending = set(consumers)
        self.large = capture_campaign or self.expected >= limits.large_bytes
        self.name = f"run-{uuid.uuid4().hex}"
        self.path = self.root / self.name / "work"
        self._fds: list[int] = []
        self._writers = 0
        self._entered = self._exited = self._finalized = False
        self._capacity_failed = self._writer_failed = False
        self._retained: list[dict] = []

    def _keep(self, fd: int) -> int:
        self._fds.append(fd)
        return fd

    def _close(self) -> None:
        for fd in reversed(self._fds):
            os.close(fd)
        self._fds.clear()

    def __enter__(self) -> ScratchWorkspace:
        if self._entered:
            raise ArtifactError("workspace cannot be re-entered")
        self._entered = True
        if not shutil.rmtree.avoids_symlink_attacks:
            raise ArtifactError("descriptor-safe rmtree is required")
        try:
            parent = self._keep(_directory(self.root.parent))
            created = False
            try:
                os.mkdir(self.root.name, 0o700, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
            self._pool = self._keep(os.open(self.root.name, _DIR, dir_fd=parent))
            if created:
                _write_json(self._pool, _OWNER,
                            {"format": 1, "pool": uuid.uuid4().hex})
            self._owner = _read_json(self._pool, _OWNER)
            if (self._owner.get("format") != 1 or
                    not re.fullmatch(r"[0-9a-f]{32}", str(self._owner.get("pool")))):
                raise ArtifactError("unrecognized scratch pool")
            lock = self._keep(os.open(".lock", os.O_RDWR | os.O_CREAT | _FILE,
                                      0o600, dir_fd=self._pool))
            _regular(lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ArtifactError("scratch pool busy; serialize producers") from error
            self._device = os.fstat(self._pool).st_dev
            usage = self._pool_usage()
            if self.expected > self.limits.run_bytes:
                raise CapacityError("declared peak exceeds per-run allowance")
            self._admit(usage, self.expected)
            os.mkdir(self.name, 0o700, dir_fd=self._pool)
            self._run = self._keep(os.open(self.name, _DIR, dir_fd=self._pool))
            _write_json(self._run, _RUN,
                        {**self._owner, "run": self.name, "status": "UNFINALIZED",
                         "expected_peak_bytes": self.expected,
                         "consumers": sorted(self.pending)})
            os.mkdir("work", 0o700, dir_fd=self._run)
            self._work = self._keep(os.open("work", _DIR, dir_fd=self._run))
            return self
        except BaseException:
            self._close()
            raise

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self._exited = True
        if self._writers:
            # Do not release serialization while a registered writer is active.
            # Its finally block closes descriptors after the last writer stops.
            if exc_type is None:
                raise ArtifactError("writers still active; scratch and lock retained")
        else:
            self._close()

    def _open(self) -> None:
        if not self._fds or self._exited or self._finalized:
            raise ArtifactError("workspace is not open")
        for fd, parent, name in ((self._pool, self._fds[0], self.root.name),
                                 (self._run, self._pool, self.name),
                                 (self._work, self._run, "work")):
            actual = os.stat(name, dir_fd=parent, follow_symlinks=False)
            held = os.fstat(fd)
            if (actual.st_dev, actual.st_ino) != (held.st_dev, held.st_ino):
                raise ArtifactError("owned directory identity changed")

    def _pool_usage(self) -> int:
        total = 0
        for name in os.listdir(self._pool):
            if name in {_OWNER, ".lock"}:
                continue
            if not re.fullmatch(r"run-[0-9a-f]{32}", name):
                raise ArtifactError(f"unknown entry in scratch pool: {name}")
            fd = os.open(name, _DIR, dir_fd=self._pool)
            try:
                marker = _read_json(fd, _RUN)
                if (marker.get("pool") != self._owner["pool"] or
                        marker.get("run") != name or marker.get("format") != 1):
                    raise ArtifactError("unrecognized run ownership")
                if set(os.listdir(fd)) != {_RUN, "work"}:
                    raise ArtifactError("unknown or incomplete run layout")
                total += _measure(fd, self._device)
            finally:
                os.close(fd)
        return total

    def _admit(self, usage: int, additional: int) -> None:
        if usage + additional > self.limits.pool_bytes:
            raise CapacityError("provisional pool budget exceeded; stop new output")
        headroom = self.limits.headroom_bytes if self.large else 0
        if _available(self._pool) - additional < headroom:
            raise CapacityError("insufficient filesystem headroom; stop new output")

    def check_capacity(self) -> None:
        self._open()
        try:
            measured = _measure(self._work, self._device)
            if measured > min(self.expected, self.limits.run_bytes):
                raise CapacityError("measured output exceeds declared run peak")
            self._admit(self._pool_usage(), max(0, self.expected - measured))
        except CapacityError:
            self._capacity_failed = True
            raise

    @contextmanager
    def writer(self) -> Iterator[Path]:
        self.check_capacity()
        self._writers += 1
        try:
            yield self.path
            self.check_capacity()
        except BaseException as error:
            self._writer_failed = True
            if isinstance(error, OSError) and error.errno in {
                    errno.ENOSPC, errno.EDQUOT, errno.EFBIG}:
                self._capacity_failed = True
            raise
        finally:
            self._writers -= 1
            if self._exited and not self._writers:
                self._close()

    def consumer_done(self, name: str) -> None:
        self._open()
        if self._writers or name not in self.pending:
            raise ArtifactError("consumer is unknown, completed, or writers are active")
        self.pending.remove(name)

    def _outside(self, path: Path | str) -> Path:
        target = _absolute(path)
        if target.is_relative_to(self.root):
            raise ArtifactError("persistent output must be outside disposable pool")
        return target

    def promote_file(self, relative: str, target: Path | str, *, role: str,
                     consumer: str, reason: str) -> dict:
        self._open()
        source = Path(relative)
        if (source.is_absolute() or ".." in source.parts or not source.name or
                role not in {"pending-review", "retained-evidence"} or
                not consumer.strip() or not reason.strip() or self._writers):
            raise ArtifactError("promotion needs a safe file, role, consumer and reason")
        target = self._outside(target)
        parent = _descend(self._work, source.parts[:-1])
        temporary = f".dsm-promotion-{uuid.uuid4().hex}"
        destination = -1
        try:
            with os.fdopen(os.open(source.name, os.O_RDONLY | _FILE,
                                   dir_fd=parent), "rb") as original:
                before = _regular(original.fileno())
                destination = _directory(target.parent)
                headroom = self.limits.headroom_bytes if (
                    self.large or before.st_size >= self.limits.large_bytes) else 0
                if _available(destination) - before.st_size < headroom:
                    self._capacity_failed = True
                    raise CapacityError("insufficient space for persistent promotion")
                with os.fdopen(os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL |
                                       _FILE, 0o600, dir_fd=destination), "w+b") as copy:
                    shutil.copyfileobj(original, copy, MiB)
                    copy.flush()
                    os.fsync(copy.fileno())
                    digest = _digest(copy.fileno())
                    after = _regular(original.fileno())
                    if ((before.st_size, before.st_mtime_ns) !=
                            (after.st_size, after.st_mtime_ns) or
                            digest != _digest(original.fileno())):
                        raise ArtifactError("promotion source changed or copy mismatch")
                os.link(temporary, target.name, src_dir_fd=destination,
                        dst_dir_fd=destination, follow_symlinks=False)
                os.unlink(temporary, dir_fd=destination)
                os.fsync(destination)
                retained = {"path": str(target), "sha256": digest,
                            "bytes": before.st_size, "role": role,
                            "consumer": consumer, "reason": reason}
                self._retained.append(retained)
                return dict(retained)
        finally:
            os.close(parent)
            if destination >= 0:
                try:
                    os.unlink(temporary, dir_fd=destination)
                except FileNotFoundError:
                    pass
                os.close(destination)

    def finalize(self, receipt: Path | str, *, outcome: str, command: str,
                 identity: str, summary: object, limitations: list[str]) -> dict:
        self._open()
        if self.pending or self._writers:
            raise ArtifactError("complete consumers and stop writers before finalization")
        if (outcome not in {"PASS", "FAIL", "INCOMPLETE"} or
                not command.strip() or not identity.strip() or not summary or
                not isinstance(limitations, list)):
            raise ArtifactError("record outcome, command, identity, summary and limitations")
        try:
            self.check_capacity()
        except CapacityError:
            if outcome != "INCOMPLETE":
                raise
        if self._capacity_failed and outcome != "INCOMPLETE":
            raise ArtifactError("capacity failure is incomplete verification, never PASS")
        if self._writer_failed and outcome == "PASS":
            raise ArtifactError("a failed producer cannot be finalized as PASS")
        for retained in self._retained:
            target = Path(retained["path"])
            parent = _directory(target.parent)
            try:
                with os.fdopen(os.open(target.name, os.O_RDONLY | _FILE,
                                       dir_fd=parent), "rb") as stream:
                    if (_regular(stream.fileno()).st_size != retained["bytes"] or
                            _digest(stream.fileno()) != retained["sha256"]):
                        raise ArtifactError("required promoted file changed")
            finally:
                os.close(parent)
        result = {"format": 1, "run": self.name, "outcome": outcome,
                  "command": command, "identity": identity, "summary": summary,
                  "limitations": limitations, "retained": self._retained,
                  "scratch_release": "eligible after this receipt is durable"}
        _publish_json(self._outside(receipt), result)
        self._open()
        # Both the parent descriptor and run/work inode identities are pinned.
        # rmtree's fd-safe implementation cannot follow payload symlinks outward.
        shutil.rmtree("work", dir_fd=self._run)
        os.unlink(_RUN, dir_fd=self._run)
        os.rmdir(self.name, dir_fd=self._pool)
        os.fsync(self._pool)
        self._finalized = True
        return result
