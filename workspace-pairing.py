"""Local pairing registry. Only trusted provider adapters supply identities."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import secrets
import sqlite3
import time


class Denied(Exception):
    """Pairing or routing was denied, without exposing secret material."""


@dataclass(frozen=True)
class Identity:
    provider: str
    authority: str
    session: str

    def fields(self):
        return self.provider, self.authority, self.session


class Registry:
    def __init__(self, path, clock=time.time, *, read_only=False, concurrent_reads=False):
        self.clock = clock
        if concurrent_reads and not read_only:
            raise ValueError("Concurrent pairing connections must be read-only")
        if read_only:
            path = Path(path).resolve(strict=True)
            if not path.is_file():
                raise ValueError("Select an existing pairing database")
            self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0,
                                      check_same_thread=not concurrent_reads)
            return
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("""CREATE TABLE IF NOT EXISTS pairing (
            workspace TEXT PRIMARY KEY, desktop TEXT NOT NULL UNIQUE,
            provider TEXT NOT NULL, authority TEXT NOT NULL, session TEXT NOT NULL,
            digest BLOB, expires REAL NOT NULL, active INTEGER NOT NULL DEFAULT 0,
            UNIQUE(provider, authority, session)
        )""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS pairing_endpoint (
            workspace TEXT PRIMARY KEY REFERENCES pairing(workspace) ON DELETE CASCADE,
            endpoint TEXT NOT NULL UNIQUE
        )""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS pairing_owner (
            workspace TEXT PRIMARY KEY REFERENCES pairing(workspace) ON DELETE CASCADE,
            principal TEXT NOT NULL
        )""")

    def close(self):
        self.db.close()

    def issue(self, identity, workspace, desktop, ttl=120, *, endpoint=None):
        try:
            with self.db:
                return self._issue(identity, workspace, desktop, ttl, endpoint)
        except sqlite3.IntegrityError:
            raise Denied("Binding conflict") from None

    def _issue(self, identity, workspace, desktop, ttl, endpoint):
        fields = (*identity.fields(), workspace, desktop)
        if any(type(value) is not str or not value for value in fields):
            raise Denied("Invalid binding")
        if type(ttl) is not int or not 0 < ttl <= 600:
            raise Denied("Invalid pairing lifetime")
        if endpoint is not None and (type(endpoint) is not str or not endpoint):
            raise Denied("Invalid endpoint")
        code = secrets.token_urlsafe(32)
        digest = hashlib.sha256(code.encode()).digest()
        now = self.clock()
        self.db.execute("DELETE FROM pairing WHERE active = 0 AND expires <= ?", (now,))
        self.db.execute("""INSERT INTO pairing
            (workspace, desktop, provider, authority, session, digest, expires)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (workspace, desktop, *identity.fields(), digest, now + ttl))
        if endpoint is not None:
            self.db.execute("INSERT INTO pairing_endpoint VALUES (?, ?)", (workspace, endpoint))
        return code

    def redeem(self, code, identity, workspace, desktop):
        with self.db:
            self._redeem(code, identity, workspace, desktop)

    def _redeem(self, code, identity, workspace, desktop):
        if type(code) is not str or len(code) != 43:
            raise Denied("Pairing denied")
        digest = hashlib.sha256(code.encode()).digest()
        change = self.db.execute("""UPDATE pairing SET active = 1
            WHERE workspace = ? AND desktop = ? AND provider = ? AND authority = ?
              AND session = ? AND digest = ? AND active = 0 AND expires > ?""",
            (workspace, desktop, *identity.fields(), digest, self.clock()))
        if change.rowcount != 1:
            raise Denied("Pairing denied")

    def bind_owner(self, identity, workspace, desktop, endpoint, principal):
        """Approve a verified route and its owning provider account atomically."""
        if (type(principal) is not str or not re.fullmatch(r"[0-9a-f]{64}", principal)
                or type(endpoint) is not str or not endpoint):
            raise Denied("Exact provider account and guest endpoint required")
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                existing = self.db.execute("SELECT active FROM pairing WHERE workspace = ?", (workspace,)).fetchone()
                if existing == (1,):
                    self.revision(identity, workspace, desktop, endpoint=endpoint)
                else:
                    code = self._issue(identity, workspace, desktop, 120, endpoint)
                    self._redeem(code, identity, workspace, desktop)
                saved = self.db.execute("SELECT principal FROM pairing_owner WHERE workspace = ?", (workspace,)).fetchone()
                if saved is not None:
                    if saved[0] != principal:
                        raise Denied("The saved provider account is different")
                    return "already_paired"
                self.db.execute("INSERT INTO pairing_owner VALUES (?, ?)", (workspace, principal))
                return "paired"
        except sqlite3.IntegrityError:
            raise Denied("Binding conflict") from None

    def owner_revision(self, identity, workspace, desktop, endpoint, principal):
        row = self.db.execute("""SELECT pairing.digest FROM pairing
            JOIN pairing_endpoint USING (workspace) JOIN pairing_owner USING (workspace)
            WHERE workspace = ? AND desktop = ? AND provider = ? AND authority = ?
              AND session = ? AND active = 1 AND endpoint = ? AND principal = ?""",
            (workspace, desktop, *identity.fields(), endpoint, principal)).fetchone()
        if row is None or row[0] is None:
            raise Denied("The exact route needs an approved provider account pairing")
        return hashlib.sha256(row[0]).hexdigest()

    def revoke_owner(self, identity, workspace, desktop, endpoint, principal, expected_revision):
        """Revoke only the exact owner-approved row shown to the user."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.owner_revision(identity, workspace, desktop, endpoint, principal) != expected_revision:
                raise Denied("The pairing changed before revocation")
            self.db.execute("DELETE FROM pairing WHERE workspace = ?", (workspace,))

    def resolve(self, identity, workspace, desktop):
        row = self.db.execute("""SELECT desktop FROM pairing
            WHERE workspace = ? AND desktop = ? AND provider = ? AND authority = ?
              AND session = ? AND active = 1""",
            (workspace, desktop, *identity.fields())).fetchone()
        if row is None:
            raise Denied("Route unavailable")
        return row[0]

    def revision(self, identity, workspace, desktop, *, endpoint=None):
        row = self.db.execute("""SELECT digest, pairing_endpoint.endpoint FROM pairing
            LEFT JOIN pairing_endpoint USING (workspace)
            WHERE workspace = ? AND desktop = ? AND provider = ? AND authority = ?
              AND session = ? AND active = 1""",
            (workspace, desktop, *identity.fields())).fetchone()
        if row is None or row[0] is None or (endpoint is not None and endpoint != row[1]):
            raise Denied("Binding renewal required")
        return hashlib.sha256(row[0]).hexdigest()

    def revoke(self, workspace):
        with self.db:
            self.db.execute("DELETE FROM pairing WHERE workspace = ?", (workspace,))
