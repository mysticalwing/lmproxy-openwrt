#!/usr/bin/env python3
"""Download the vendor OpenWrt 25.x x86_64 APK and verify it against lock.json."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lockfile import ROOT, die, firmware_version, load_lock, sha256_file

APK_RE = re.compile(r"(^|/)lmygfbapp-openwrt-speed-25\.\d+-[^/]+\.apk$")
ARM_RE = re.compile(r"-(?:arm64|armv7|armhf|arm|aarch64)\.apk$")


def info(message: str) -> None:
    print(f"==> {message}")


def download(url: str, dest: Path) -> None:
    info(f"downloading {url}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "lmproxy-openwrt-build/1.0"}
    )
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                with dest.open("wb") as handle:
                    shutil.copyfileobj(response, handle, length=1024 * 1024)
            last_error = None
            break
        except OSError as exc:
            last_error = exc
            if attempt == 3:
                break
            print(f"warning: download failed ({exc}); retrying...", file=sys.stderr)
            time.sleep(5)
    if last_error is not None:
        die(f"download failed: {last_error}")
    info(f"downloaded {dest} ({dest.stat().st_size / 1024 / 1024:.1f} MiB)")


def extract_apk(zip_path: Path, out_dir: Path, expected_name: str) -> Path:
    with zipfile.ZipFile(zip_path) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        print("Archive entries:")
        for name in names:
            print(f"  {name}")
        candidates = [
            name
            for name in names
            if APK_RE.search(name) and not ARM_RE.search(name)
        ]
        if len(candidates) != 1:
            die(f"expected exactly one OpenWrt 25.x x86 APK, found: {candidates!r}")
        entry = candidates[0]
        basename = entry.rsplit("/", 1)[-1]
        if basename != expected_name:
            die(f"APK name {basename} does not match lock.json ({expected_name})")
        target = out_dir / basename
        with archive.open(entry) as source, target.open("wb") as dest:
            shutil.copyfileobj(source, dest, length=1024 * 1024)
    info(f"selected {entry}")
    info(f"extracted {target}")
    return target


def verify_apk(path: Path, vendor: dict) -> None:
    actual = sha256_file(path)
    expected = vendor["apk_sha256"]
    if actual != expected:
        die(f"APK sha256 mismatch: expected {expected}, got {actual}")
    info(f"apk: {path.name}")
    info(f"sha256: {actual}")
    info(f"package: {vendor['package']}")
    info(f"version: {vendor['version']}")


def write_github_output(path: Path, name: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        return
    with open(output, "a", encoding="utf-8") as handle:
        handle.write(f"path={path}\n")
        handle.write(f"name={name}\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download or reuse the vendor zip and extract the locked APK."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--url", help="vendor archive download URL")
    source.add_argument("--zip", type=Path, help="existing vendor zip archive")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / ".work",
        help="directory for the downloaded zip and extracted APK",
    )
    args = parser.parse_args()

    lock = load_lock()
    vendor = lock["vendor"]
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    info(f"firmware: {firmware_version(lock)}")

    apk_path = out_dir / vendor["apk_name"]
    if apk_path.is_file() and not args.url and args.zip is None:
        verify_apk(apk_path, vendor)
        write_github_output(apk_path, apk_path.name)
        print(apk_path)
        return

    zip_path = out_dir / "vendor.zip"
    if args.zip is not None:
        if not args.zip.is_file():
            die(f"vendor zip not found: {args.zip}")
        zip_path = args.zip
    else:
        download(args.url or vendor["url"], zip_path)

    apk_path = extract_apk(zip_path, out_dir, vendor["apk_name"])
    verify_apk(apk_path, vendor)
    write_github_output(apk_path, apk_path.name)
    print(apk_path)


if __name__ == "__main__":
    main()
