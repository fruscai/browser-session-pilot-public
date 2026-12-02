"""Open the owner view against a dedicated, already authorized Codex profile."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess

from codex_stdio import paired_avf_owner_view
from owner_status_check import CHECK_DISABLED_FEATURES, DiagnosticConfigError


def private_path(value, label, *, directory=False):
    if type(value) is not str or not value:
        raise ValueError(f"Specify an existing private {label}.")
    path = Path(value)
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ValueError(f"Use an absolute, non-aliased {label} path.")
        info = path.lstat()
    except OSError:
        raise ValueError(f"An existing private {label} is required.") from None
    expected_kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not expected_kind or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError(f"The {label} must be private and owned by this user.")
    return path


def dedicated_profile(value):
    home = private_path(value, "Codex profile", directory=True)
    if home == (Path.home() / ".codex").resolve():
        raise ValueError("Use a dedicated, already authorized Codex profile.")
    return home


def valid_threads(threads, lanes):
    return (isinstance(threads, dict) and bool(threads) and set(threads) <= set(lanes)
            and all(type(thread) is str and thread and thread.strip() == thread for thread in threads.values())
            and len(set(threads.values())) == len(threads))


def load_chat_assignments(path):
    path = private_path(path, "chat assignments file")
    with path.open("rb") as stream:
        data = stream.read(4097)
    threads = json.loads(data) if len(data) <= 4096 else None
    if not valid_threads(threads, ("alpha", "beta")):
        raise ValueError("Select distinct existing chats for Alpha and Beta, or for either lane alone")
    return threads


def load_config(path, lanes):
    path = private_path(str(path), "provider config")
    with path.open("rb") as stream:
        data = stream.read(4097)
    try:
        config = json.loads(data) if len(data) <= 4096 else None
    except (ValueError, UnicodeError):
        config = None
    options = {"enable_preview", "enable_status_check"}
    if (not isinstance(config, dict) or set(config) - ({"codex_home", "pairing_db", "authority", "threads"} | options)
            or any(type(config.get(option, False)) is not bool for option in options)):
        raise ValueError("Invalid private Codex provider configuration.")
    enable_preview = config.get("enable_preview", False)
    enable_status_check = config.get("enable_status_check", False)
    if enable_preview and enable_status_check:
        raise ValueError("Use a status-only connection for owner checks.")
    authority = config.get("authority")
    threads = config.get("threads")
    if (type(authority) is not str or not authority or authority.strip() != authority
            or not valid_threads(threads, lanes)):
        raise ValueError("Select a provider authority and distinct existing chats for the configured lanes.")
    home = dedicated_profile(config.get("codex_home"))
    pairing_db = private_path(config.get("pairing_db"), "pairing registry")
    return home, authority, threads, pairing_db, enable_preview, enable_status_check


@contextmanager
def private_provider_process(home, *, reduced_tools=False):
    program = shutil.which("codex")
    if program is None:
        raise ValueError("An installed Codex CLI with stdio App Server is required.")
    command = [program, "app-server", "--listen", "stdio://", "-c", 'cli_auth_credentials_store="file"']
    if reduced_tools:
        command.extend(["-c", 'web_search="disabled"'])
        for feature in CHECK_DISABLED_FEATURES:
            command.extend(["--disable", feature])
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=home,
        env={"PATH": os.environ.get("PATH", os.defpath), "CODEX_HOME": str(home)},
    ) as process:
        try:
            yield process
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@contextmanager
def provider_view(session, config_path):
    home, authority, threads, pairing_db, enable_preview, enable_status_check = load_config(config_path, session.desktop_ids)
    try:
        with private_provider_process(home, reduced_tools=enable_status_check) as process:
            with paired_avf_owner_view(process, authority, session, threads, pairing_db,
                                       enable_preview=enable_preview, resume_existing=True,
                                       status_check_dir=home if enable_status_check else None) as (server, _):
                yield server
    except DiagnosticConfigError:
        raise
    except (OSError, ValueError, sqlite3.Error):
        raise ValueError("Could not open the private App Server owner view.") from None
