"""Read-only diagnostics within the add-on's current container."""

import errno
import re
import shutil
import socket
import subprocess
from pathlib import Path


def proc_fields():
    with Path("/proc/self/status").open() as status:
        return dict(line.rstrip("\n").split(":\t", 1) for line in status if ":\t" in line)


def bluez_client_version():
    client = shutil.which("bluetoothctl")
    if client is None:
        return None
    try:
        result = subprocess.run([client, "--version"], capture_output=True, text=True,
                                check=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    version = re.search(r"\b[0-9]+\.[0-9]+(?:\.[0-9]+)?\b", result.stdout)
    return version.group() if version else None


def runtime_status():
    try:
        fields = proc_fields()
    except OSError:
        fields = {}
    try:
        confinement = Path("/proc/self/attr/current").read_text().strip()
    except OSError:
        confinement = "unavailable"
    try:
        with socket.socket(getattr(socket, "AF_BLUETOOTH", 31), socket.SOCK_RAW,
                           getattr(socket, "BTPROTO_HCI", 1)):
            socket_result = "available"
    except OSError as exc:
        socket_result = errno.errorcode.get(exc.errno, "OS_ERROR")
    capabilities = int(fields.get("CapEff", "0"), 16)
    return {
        "hci_socket": socket_result,
        "bluez_client_version": bluez_client_version(),
        "seccomp": fields.get("Seccomp", "unknown"),
        "apparmor": confinement,
        "cap_net_raw": bool(capabilities & (1 << 13)),
        "cap_net_admin": bool(capabilities & (1 << 12)),
    }
