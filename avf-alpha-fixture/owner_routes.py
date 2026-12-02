"""Build an owner configuration from exact, separately generated private enrollments."""
import json
from pathlib import Path
import runpy
import ssl

from owner_provider import load_chat_assignments, private_path


ROOT = Path(__file__).resolve().parents[1]
TLS_FILES = {"ca_file": "server.pem", "client_cert": "client.pem", "client_key": "client.key"}
FIELDS = {"workspace", "inventory_id", "endpoint_id", "address", "port", *TLS_FILES}


def enrolled_route(value):
    path = private_path(value, "enrolled owner route")
    owner = private_path(str(path.parent), "owner enrollment directory", directory=True)
    with path.open("rb") as stream:
        data = stream.read(4097)
    rows = json.loads(data) if len(data) <= 4096 else None
    if (path.name != "route.json" or not isinstance(rows, list) or len(rows) != 1
            or not isinstance(rows[0], dict) or set(rows[0]) != FIELDS):
        raise ValueError("Select one generated owner route per workspace")
    row = rows[0]
    if any(row[field] != str(owner / filename) for field, filename in TLS_FILES.items()):
        raise ValueError("Route TLS files must come from its own owner enrollment directory")
    paths = {field: private_path(row[field], "enrolled TLS file") for field in TLS_FILES}
    certs = []
    for field in ("ca_file", "client_cert"):
        with paths[field].open("r", encoding="ascii") as stream:
            pem = stream.read(16385).strip()
        if len(pem) > 16384:
            raise ValueError("Unexpected enrolled certificate size")
        certs.append(ssl.PEM_cert_to_DER_cert(pem))
    return row, certs


def prepare_routes(output, enrollments, *, authority=None, chat_assignments=None):
    if (authority is None) != (chat_assignments is None):
        raise ValueError("Supply both the exact authority and chat assignments, or omit both")
    path = Path(output)
    directory = private_path(str(path.parent), "route output directory", directory=True)
    if not 1 <= len(enrollments) <= 2:
        raise ValueError("Choose one or two separately enrolled owner routes")
    selected = [enrolled_route(value) for value in enrollments]
    certificates = [cert for _, certs in selected for cert in certs]
    if len(set(certificates)) != len(certificates):
        raise ValueError("Each enrolled TLS role requires its own certificate")
    rows = [row for row, _ in selected]
    probe_api = runpy.run_path(str(ROOT / "fusion-guest-probe.py"))
    probe = probe_api["probe_from_rows"](rows)
    threads = load_chat_assignments(chat_assignments) if chat_assignments is not None else None
    if threads is not None:
        if set(threads) != set(probe.routes):
            raise ValueError("The chat assignments must match the selected workspaces")
        for row in rows:
            row.update(codex_authority=authority, codex_thread_id=threads[row["workspace"]])
        probe_api["probe_from_rows"](rows, check_saved_pairing=True)
    store = runpy.run_path(str(ROOT / "guest_fixture_store.py"))
    store["persist"](directory, path, sorted(rows, key=lambda row: row["workspace"]), replace=False)
    return {"workspaces": sorted(probe.routes), "chat_assignments_included": threads is not None,
            "guest_routes_verified": False, "codex_binding_verified": False}
