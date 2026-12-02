"""Compare approved Fusion VM records with the enrolled guest routes."""
from base64 import b64encode
from collections import Counter
import http.client
from ipaddress import ip_address
import json
from pathlib import Path
import re
import ssl

from owner_provider import private_path


MEDIA_TYPE = "application/vnd.vmware.vmw.rest-v1+json"


def check_fusion_inventory(config, routes):
    return read_fusion_inventory(config, routes)[0]


def read_fusion_inventory(config, routes):
    addresses = {lane: ip_address(route.address) for lane, route in routes.items()}
    return inspect_inventory(config, addresses=addresses)


def check_fusion_registration(config, volume, *, paths=None):
    """Check the staged bundle registrations before any guest endpoint exists."""
    volume = Path(volume)
    if not volume.is_absolute() or volume.resolve(strict=True) != volume or not volume.is_mount():
        raise ValueError("Select the exact approved mounted VM storage")
    root = volume / "Parallel Browser VMs"
    if root.is_symlink() or root.stat().st_dev != volume.stat().st_dev:
        raise ValueError("The dedicated Fusion directory must be on the approved mount")
    selection = dict(zip(("alpha", "beta"), map(str, paths))) if paths is not None else None
    status, _ = inspect_inventory(config, approved_root=root, selection=selection)
    return {"fusion_registration": status, "guest_boot_verified": False, "launch_authorized": False}


def inspect_inventory(config, *, addresses=None, approved_root=None, selection=None):
    path = private_path(config, "Fusion inventory config")
    with path.open("rb") as stream:
        data = stream.read(8193)
    settings = json.loads(data) if len(data) <= 8192 else None
    if not isinstance(settings, dict) or set(settings) != {"root", "vmx", "port", "ca_file", "username", "password"}:
        raise ValueError("Invalid Fusion inventory configuration")
    selected = settings["vmx"]
    if (not isinstance(selected, dict) or not selected or not selected.keys() <= {"alpha", "beta"}
            or (addresses is not None and selected.keys() != addresses.keys())
            or (selection is not None and selected != selection)):
        raise ValueError("Select an exact Fusion configuration for each chosen workspace")
    for key in ("root", "ca_file", "username", "password"):
        if type(settings[key]) is not str or not settings[key]:
            raise ValueError("Missing Fusion inventory configuration")
    root = Path(settings["root"])
    ca = Path(settings["ca_file"])
    if approved_root is not None and root != approved_root:
        raise ValueError("The inventory root must match the dedicated directory on the selected mount")
    if (not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir()
            or not ca.is_absolute() or not ca.is_file()):
        raise ValueError("Select the exact approved Fusion root and an absolute TLS trust file")
    assignments = {}
    for lane, value in selected.items():
        if type(value) is not str:
            raise ValueError("Select an absolute VMX file")
        vmx = Path(value)
        if vmx.parent.parent != root or vmx.parent.suffix != ".vmwarevm" or vmx.suffix != ".vmx":
            raise ValueError("Select an exact VMX inside a dedicated approved guest bundle")
        assignments[lane] = vmx
    if (len({vmx.parent for vmx in assignments.values()}) != len(assignments)
            or (addresses is not None and len(set(addresses.values())) != len(assignments))):
        raise ValueError("Select separate Fusion bundles and guest addresses")
    status = dict.fromkeys(("alpha", "beta"), "unconfigured")
    matches = {}
    files = {}
    root_device = root.stat().st_dev if approved_root is not None else None
    for lane, vmx in assignments.items():
        try:
            if vmx.resolve(strict=True) == vmx and vmx.is_file():
                info = vmx.stat()
                if info.st_nlink == 1 and (root_device is None or info.st_dev == root_device):
                    files[lane] = vmx
                    continue
        except OSError:
            pass
        status[lane] = "vm_config_unavailable"
    if not files:
        return status, matches
    port = settings["port"]
    username, password = settings["username"], settings["password"]
    if (type(port) is not int or not 1 <= port <= 65535 or ":" in username
            or not all(32 <= ord(char) <= 126 for char in username + password)):
        raise ValueError("Invalid Fusion API port or credentials")
    authorization = "Basic " + b64encode(f"{username}:{password}".encode("ascii")).decode("ascii")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(ca))

    def get(endpoint):
        connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=2, context=context)
        try:
            connection.request("GET", endpoint, headers={"Authorization": authorization,
                                                          "Accept": MEDIA_TYPE, "Connection": "close"})
            with connection.getresponse() as response:
                if response.status in (401, 403):
                    raise PermissionError("Fusion inventory access was refused")
                if response.status != 200:
                    raise OSError("Fusion inventory response was unavailable")
                if response.headers.get_content_type() not in (MEDIA_TYPE, "application/json"):
                    raise ValueError("Fusion inventory response is not JSON")
                body = response.read(262145)
                if len(body) > 262144:
                    raise ValueError("Fusion inventory response exceeds limit")
                return json.loads(body)
        finally:
            connection.close()

    def read_inventory():
        records = get("/api/vms")
        if not isinstance(records, list) or any(
            not isinstance(row, dict) or type(row.get("id")) is not str or type(row.get("path")) is not str
            for row in records
        ):
            raise ValueError("Invalid Fusion inventory response")
        return records

    def compare(lane, records, id_counts):
        registered_ids = [row["id"] for row in records if row["path"] == str(files[lane])]
        if not registered_ids:
            return "vm_not_registered"
        vm_id = registered_ids[0]
        if len(registered_ids) != 1 or id_counts[vm_id] != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", vm_id):
            return "ambiguous_vm_identity"
        prefix = f"/api/vms/{vm_id}"
        power = get(prefix + "/power")
        state = power.get("power_state") if isinstance(power, dict) else None
        registration = {
            "poweredOn": "registered_powered_on",
            "poweredOff": "registered_powered_off",
            "paused": "registered_paused",
            "suspended": "registered_suspended",
        }
        if type(state) is not str or state not in registration:
            raise ValueError("Invalid Fusion power state")
        if addresses is None:
            return registration[state]
        if state != "poweredOn":
            return "vm_not_powered_on"
        guest = get(prefix + "/ip")
        if not isinstance(guest, dict) or type(guest.get("ip")) is not str:
            raise ValueError("Invalid Fusion guest address")
        if ip_address(guest["ip"]) != addresses[lane]:
            return "guest_address_mismatch"
        matches[lane] = (vm_id, str(files[lane]))
        return "matched"

    def read_error(error):
        if isinstance(error, ssl.SSLError):
            return "tls_unverified"
        if isinstance(error, PermissionError):
            return "access_refused"
        if isinstance(error, ValueError):
            return "invalid_response"
        return "api_unavailable"

    try:
        records = read_inventory()
    except (OSError, http.client.HTTPException, ValueError) as error:
        status.update(dict.fromkeys(files, read_error(error)))
        return status, matches
    id_counts = Counter(row["id"] for row in records)
    for lane in files:
        try:
            status[lane] = compare(lane, records, id_counts)
        except (OSError, http.client.HTTPException, ValueError) as error:
            status[lane] = read_error(error)
    return status, matches
