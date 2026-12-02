"""Prepare one owned desktop's private TLS files and matching route configuration."""
import argparse
import ipaddress
import json
from pathlib import Path
import secrets
import shutil
import subprocess

from guest_fixture_store import persist, private_workspace_directory, profile_scope


def certificate(directory, name, role, *, address=None, days):
    key = directory / (name + ".key")
    cert = directory / (name + ".pem")
    extensions = ["basicConstraints=critical,CA:FALSE", "keyUsage=critical,digitalSignature",
                  "extendedKeyUsage=" + role]
    if address is not None:
        extensions.append("subjectAltName=IP:" + address)
    command = ["openssl", "req", "-config", "/dev/null", "-x509", "-nodes", "-newkey", "ec",
               "-pkeyopt", "ec_paramgen_curve:P-256", "-days", str(days), "-subj",
               f"/CN=owned-fixture-{name}-{secrets.token_hex(8)}",
               "-keyout", str(key), "-out", str(cert)]
    for extension in extensions:
        command.extend(("-addext", extension))
    subprocess.run(command, check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=12)
    key.chmod(0o600)
    cert.chmod(0o600)
    return cert


def create_enrollment(destination, workspace, inventory, endpoint, address, port, days):
    private_workspace_directory(destination.parent)
    variant = {"alpha": "mixed-a", "beta": "mixed-b"}[workspace]
    profile_scope(variant, inventory, endpoint)
    ip = ipaddress.IPv4Address(address)
    if (not any(ip in ipaddress.IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
            or not 1 <= port <= 65535 or days <= 0):
        raise ValueError("Use the approved private guest address and port")

    destination.mkdir(mode=0o700)
    try:
        owner, guest = destination / "owner", destination / "guest"
        owner.mkdir(mode=0o700)
        guest.mkdir(mode=0o700)
        server_cert = certificate(guest, "server", "serverAuth", address=str(ip), days=days)
        client_cert = certificate(owner, "client", "clientAuth", days=days)
        for cert, copy in ((server_cert, owner / "server.pem"), (client_cert, guest / "client.pem")):
            shutil.copyfile(cert, copy)
            copy.chmod(0o600)
        route = {"workspace": workspace, "inventory_id": inventory, "endpoint_id": endpoint,
                 "address": str(ip), "port": port}
        persist(guest, guest / "worker.json", route, replace=False)
        persist(owner, owner / "route.json", [{**route, "ca_file": str(owner / "server.pem"),
                "client_cert": str(client_cert), "client_key": str(owner / "client.key")}], replace=False)
    except BaseException:
        shutil.rmtree(destination)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New directory under an existing private directory")
    parser.add_argument("--workspace", required=True, choices=("alpha", "beta"))
    parser.add_argument("--inventory-id", required=True, help="Exact verified runtime identity of this desktop")
    parser.add_argument("--endpoint-id", help="Use an already assigned endpoint ID, or generate a new one")
    parser.add_argument("--address", required=True, help="Approved private IPv4 address of this desktop")
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--days", type=int, default=30, help="Certificate validity in days, default 30")
    args = parser.parse_args()
    endpoint = args.endpoint_id if args.endpoint_id is not None else "owned-" + secrets.token_hex(16)
    try:
        create_enrollment(args.output, args.workspace, args.inventory_id, endpoint, args.address, args.port, args.days)
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "Enrollment not written. Check the approved private address, unused output and local OpenSSL.\n")
    print(json.dumps({"workspace": args.workspace, "enrollment": "prepared", "guest_route_verified": False}))


if __name__ == "__main__":
    main()
