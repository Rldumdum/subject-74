"""Local LiveKit server for development: `subject74 livekit`.

Downloads the official livekit-server release for this OS into data_dir/bin on first use and
runs it in --dev mode (API key "devkey", secret "secret", ws://127.0.0.1:7880), which is what
Subject 74's defaults expect. For LiveKit Cloud instead, set SUBJECT74_LIVEKIT_URL / _API_KEY / _API_SECRET.
"""

from __future__ import annotations

import io
import platform
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from subject74.config import Settings

RELEASES = "https://api.github.com/repos/livekit/livekit/releases"


def _asset_suffix() -> str:
    system = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    return f"_{system}_{arch}." + ("zip" if system == "windows" else "tar.gz")


def ensure_binary(bin_dir: Path, version: str | None = None) -> Path:
    exe = bin_dir / ("livekit-server.exe" if sys.platform == "win32" else "livekit-server")
    if exe.exists():
        return exe
    bin_dir.mkdir(parents=True, exist_ok=True)
    url = f"{RELEASES}/tags/v{version}" if version else f"{RELEASES}/latest"
    release = httpx.get(url, timeout=30, follow_redirects=True).raise_for_status().json()
    suffix = _asset_suffix()
    asset = next((a for a in release["assets"] if a["name"].endswith(suffix)), None)
    if asset is None:
        raise SystemExit(f"No livekit-server build ending in {suffix} in release {release['tag_name']}")
    print(f"downloading {asset['name']} ({asset['size'] / 1e6:.0f} MB)…")
    data = httpx.get(asset["browser_download_url"], timeout=300, follow_redirects=True).raise_for_status().content
    if suffix.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            member = next(n for n in z.namelist() if Path(n).name == exe.name)
            exe.write_bytes(z.read(member))
    else:
        import tarfile

        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            member = next(m for m in t.getmembers() if Path(m.name).name == exe.name)
            exe.write_bytes(t.extractfile(member).read())
        exe.chmod(0o755)
    return exe


def lan_ip() -> str:
    """This PC's address on the local network (the one a phone on the same Wi-Fi can reach)."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.168.0.1", 9))  # no packet is sent; this only picks the outgoing interface
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def run_dev_server(settings: Settings, version: str | None = None, lan: bool = False, node_ip: str | None = None) -> None:
    exe = ensure_binary(settings.data_dir / "bin", version)
    if lan or node_ip:
        ip = node_ip or lan_ip()
        bind, advertise = "0.0.0.0", ip
        print(f"LiveKit dev server on ws://{ip}:7880 and ws://127.0.0.1:7880 (key devkey / secret secret).")
        print("Phones on this network can join. Allow TCP 7880-7881 and UDP 50000-60000 in Windows Firewall.")
    else:
        bind, advertise = "127.0.0.1", "127.0.0.1"
        print("LiveKit dev server on ws://127.0.0.1:7880 (key devkey / secret secret). Ctrl+C to stop.")
    try:
        subprocess.run([str(exe), "--dev", "--bind", bind, "--node-ip", advertise], check=False)
    except KeyboardInterrupt:
        pass
