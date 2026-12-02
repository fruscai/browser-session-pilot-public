"""Persist owner dashboard pairing tests under synthetic identities only."""
from contextlib import closing, contextmanager
import fcntl
import os
import stat

from codex_binding import Denied, Identity, Registry


class FixturePairing:
    def __init__(self, registry, desktops):
        self.registry = registry
        self.desktops = dict(desktops)

    def identity(self, lane):
        if lane not in self.desktops:
            raise Denied("Unknown fixture workspace")
        return Identity("fixture", "owner-dashboard", "fixture-" + lane)

    def chat(self, lane):
        identity = self.identity(lane)
        try:
            self.registry.resolve(identity, lane, self.desktops[lane])
        except Denied:
            return None
        return identity.session

    def pair(self, lane):
        identity = self.identity(lane)
        desktop = self.desktops[lane]
        try:
            code = self.registry.issue(identity, lane, desktop, ttl=10)
            self.registry.redeem(code, identity, lane, desktop)
        except Denied:
            return False
        return self.chat(lane) is not None

    def revoke(self, lane):
        if self.chat(lane) is None:
            return False
        self.registry.revoke(lane)
        return self.chat(lane) is None


@contextmanager
def fixture_pairing(directory, desktops):
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError("Use an absolute fixture pairing directory without aliases")
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Fixture pairing requires an owner-only directory")
    path = directory / "owner-fixture-pairings.sqlite"
    with private_pairing_file(directory / "owner-fixture-pairings.lock") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another dashboard is using the fixture pairing database") from None
        with private_pairing_file(path):
            pass
        with closing(Registry(path)) as registry:
            yield FixturePairing(registry, desktops)


@contextmanager
def private_pairing_file(path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink != 1):
            raise ValueError("Fixture pairing storage must be private and owner-controlled")
        yield fd
    finally:
        os.close(fd)
