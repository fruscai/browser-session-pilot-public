"""Persist one owned guest fixture's exact result across worker restarts."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile


def private_workspace_directory(path):
    directory = Path(path)
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError("Use an existing absolute guest fixture directory without aliases")
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Guest fixture storage must be a private owner-controlled directory")
    return directory


def check_private_file(fd):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise ValueError("Unsafe guest fixture state file")
    return info


def persist(directory, path, value, *, replace=True):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8", prefix=".fixture-", delete=False) as output:
            temporary = Path(output.name)
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        if replace:
            temporary.replace(path)
        else:
            os.link(temporary, path)
            temporary.unlink()
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class FixtureProfile:
    def __init__(self, directory, scope, expected):
        self.directory = directory
        self.path = directory / "fixture-profile.json"
        self.scope = scope
        self.expected = expected
        self.write_uncertain = False
        try:
            self.description = read_description(self.path, scope, expected)
        except FileNotFoundError:
            self.description = None
            persist(directory, self.path, {**scope, "description": None})

    def read_saved(self):
        if self.write_uncertain:
            raise OSError("Restart and inspect the fixture after the unconfirmed save")
        saved = read_description(self.path, self.scope, self.expected)
        if saved != self.description:
            raise ValueError("Saved fixture changed while its worker was active")
        return saved

    def save(self, description):
        if self.write_uncertain:
            raise OSError("Restart and inspect the fixture before another save")
        if description != self.expected:
            raise ValueError("Only this workspace's exact fixture result can be saved")
        if self.description is not None:
            raise ValueError("This guest fixture already has a saved result")
        try:
            persist(self.directory, self.path, {**self.scope, "description": description})
        except OSError:
            self.write_uncertain = True
            raise
        self.description = description


def read_description(path, scope, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if check_private_file(fd).st_size > 4096:
            raise ValueError("Guest fixture profile is too large")
        saved = json.loads(stream.read(4097))
    description = saved.get("description") if isinstance(saved, dict) else None
    if saved != {**scope, "description": description} or description not in (None, expected):
        raise ValueError("Saved guest fixture does not match its workspace, endpoint or expected result")
    return description


def profile_scope(workspace, inventory_id, endpoint_id):
    if (workspace not in ("mixed-a", "mixed-b")
            or any(type(value) is not str or not value.strip() or len(value) > 256
                   for value in (inventory_id, endpoint_id))):
        raise ValueError("Guest storage requires an exact fixture workspace, inventory and endpoint")
    return {"format": "owned-guest-profile-v1", "workspace": workspace,
            "inventory_id": inventory_id, "endpoint_id": endpoint_id}


def inspect_fixture_profile(directory, workspace, inventory_id, endpoint_id, expected):
    """Read saved ownership without creating the profile or its lock."""
    scope = profile_scope(workspace, inventory_id, endpoint_id)
    try:
        fd = os.open(directory / ".fixture-worker.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        fd = None
    try:
        if fd is not None:
            check_private_file(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return "in_use"
        try:
            description = read_description(directory / "fixture-profile.json", scope, expected)
        except FileNotFoundError:
            return "empty"
        return "saved" if description is not None else "blank"
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def fixture_profile(directory, workspace, inventory_id, endpoint_id, expected):
    directory = private_workspace_directory(directory)
    scope = profile_scope(workspace, inventory_id, endpoint_id)
    fd = os.open(directory / ".fixture-worker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        check_private_file(fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another fixture worker owns this guest storage") from error
        yield FixtureProfile(directory, scope, expected)
    finally:
        os.close(fd)
