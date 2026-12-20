"""Load lock.json and format the firmware version."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = ROOT / "lock.json"


def die(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def load_lock() -> dict:
    if not LOCK_PATH.is_file():
        die(f"missing lock file: {LOCK_PATH}")
    data = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    for key in ("openwrt_version", "target", "profile", "rootfs_partsize_mb"):
        if not data.get(key):
            die(f"lock.json {key} is empty")
    imagebuilder = data.get("imagebuilder")
    if not isinstance(imagebuilder, dict):
        die("lock.json is missing imagebuilder section")
    for key in ("filename", "sha256"):
        if not imagebuilder.get(key):
            die(f"lock.json imagebuilder.{key} is empty")
    vendor = data.get("vendor")
    if not isinstance(vendor, dict):
        die("lock.json is missing vendor section")
    for key in ("url", "apk_name", "apk_sha256", "package", "version"):
        if not vendor.get(key):
            die(f"lock.json vendor.{key} is empty")
    return data


def firmware_version(lock: dict) -> str:
    return f"lmproxy-{lock['vendor']['version']}+openwrt-{lock['openwrt_version']}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
