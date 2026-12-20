#!/usr/bin/env python3
"""Download the vendor OpenWrt 25.x x86_64 APK and verify it against lock.json."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lockfile import ROOT, die, firmware_version, load_lock, sha256_file
from vendor import info, materialize_apk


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
    source.add_argument("--url", help="vendor archive or APK download URL")
    source.add_argument("--zip", type=Path, help="existing vendor zip archive")
    source.add_argument("--apk", type=Path, help="existing vendor APK")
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
    if (
        apk_path.is_file()
        and not args.url
        and args.zip is None
        and args.apk is None
        and sha256_file(apk_path) == vendor["apk_sha256"]
    ):
        verify_apk(apk_path, vendor)
        write_github_output(apk_path, apk_path.name)
        print(apk_path)
        return

    if args.apk is not None:
        apk_path = materialize_apk(out_dir=out_dir, apk_path=args.apk)
    elif args.zip is not None:
        apk_path = materialize_apk(out_dir=out_dir, zip_path=args.zip)
    else:
        apk_path = materialize_apk(out_dir=out_dir, url=args.url or vendor["url"])

    if apk_path.name != vendor["apk_name"]:
        die(f"APK name {apk_path.name} does not match lock.json ({vendor['apk_name']})")
    verify_apk(apk_path, vendor)
    write_github_output(apk_path, apk_path.name)
    print(apk_path)


if __name__ == "__main__":
    main()
