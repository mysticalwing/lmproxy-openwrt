#!/usr/bin/env python3
"""Inspect a vendor APK URL and optionally refresh lock.json for a new image."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from apkmeta import parse_apk_info
from lockfile import ROOT, die, firmware_version, load_lock, sha256_file
from vendor import info, materialize_apk

README_PATH = ROOT / "README.md"
DEFAULTS_PATH = ROOT / "files" / "etc" / "uci-defaults" / "99z-lan-proxy"
LOCK_PATH = ROOT / "lock.json"
USER_AGENT = "lmproxy-openwrt-build/1.0"


def write_github_output(values: dict[str, str]) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        return
    with open(output, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def github_headers(token: str | None, accept: str) -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def github_json(url: str, token: str | None) -> dict | None:
    request = urllib.request.Request(
        url, headers=github_headers(token, "application/vnd.github+json")
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        die(f"GitHub API request failed ({exc.code}): {url}")
    except OSError as exc:
        die(f"GitHub API request failed: {exc}")
    return None


def github_bytes(url: str, token: str | None) -> bytes:
    request = urllib.request.Request(
        url, headers=github_headers(token, "application/octet-stream")
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except OSError as exc:
        die(f"failed to download GitHub asset {url}: {exc}")
    raise RuntimeError("unreachable")


def inspect_url(url: str, out_dir: Path) -> dict[str, str]:
    if not url.startswith(("https://", "http://")):
        die("vendor URL must start with http:// or https://")
    apk_path = materialize_apk(out_dir=out_dir, url=url)
    meta = parse_apk_info(apk_path)
    if meta["arch"] != "x86_64":
        die(f"APK architecture is {meta['arch']}, expected x86_64")
    lock = load_lock()
    vendor = {
        "url": url,
        "apk_name": apk_path.name,
        "apk_sha256": sha256_file(apk_path),
        "package": meta["package"],
        "version": meta["version"],
    }
    firmware = firmware_version({**lock, "vendor": vendor})
    result = {
        **vendor,
        "firmware": firmware,
        "tag": f"v{firmware}",
        "apk_path": str(apk_path),
        "service": vendor["package"].replace("-", "_"),
    }
    info(f"apk: {result['apk_name']}")
    info(f"sha256: {result['apk_sha256']}")
    info(f"package: {result['package']}")
    info(f"version: {result['version']}")
    info(f"firmware: {result['firmware']}")
    return result


def write_if_changed(path: Path, content: str) -> None:
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if current == content:
        info(f"{path.relative_to(ROOT)} already matches the parsed APK")
        return
    path.write_text(content, encoding="utf-8")
    info(f"updated {path.relative_to(ROOT)}")


def update_readme(firmware: str) -> None:
    text = README_PATH.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"(Current lock:\n\n```text\n)[^\n]+(\n```)",
        rf"\g<1>{firmware}\2",
        text,
        count=1,
    )
    if count != 1:
        die("README.md current lock block was not found")
    write_if_changed(README_PATH, updated)


def update_defaults(service: str) -> None:
    text = DEFAULTS_PATH.read_text(encoding="utf-8")
    updated, count = re.subn(
        r"^SERVICE='[^']+'$",
        f"SERVICE='{service}'",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if count != 1:
        die("uci-defaults SERVICE assignment was not found")
    write_if_changed(DEFAULTS_PATH, updated)


def write_lock(inspected: dict[str, str]) -> None:
    lock = load_lock()
    lock["vendor"] = {
        "url": inspected["url"],
        "apk_name": inspected["apk_name"],
        "apk_sha256": inspected["apk_sha256"],
        "package": inspected["package"],
        "version": inspected["version"],
    }
    write_if_changed(LOCK_PATH, json.dumps(lock, indent=2) + "\n")
    update_readme(inspected["firmware"])
    update_defaults(inspected["service"])


def check_release(inspected: dict[str, str], repo: str) -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    tag = inspected["tag"]
    release = github_json(
        f"https://api.github.com/repos/{repo}/releases/tags/{tag}", token
    )
    if release is None:
        info(f"release {tag} does not exist")
        return "missing"

    assets = {asset.get("name"): asset for asset in release.get("assets") or []}
    lock_asset = assets.get("lock.json")
    if lock_asset is None:
        die(f"release {tag} exists without lock.json; refusing to overwrite it")
    raw = github_bytes(lock_asset["url"], token)
    try:
        published = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        die(f"release {tag} lock.json is not valid JSON")
    published_vendor = published.get("vendor") or {}
    expected = {
        "apk_name": inspected["apk_name"],
        "apk_sha256": inspected["apk_sha256"],
        "package": inspected["package"],
        "version": inspected["version"],
    }
    actual = {key: published_vendor.get(key) for key in expected}
    if actual != expected:
        die(
            f"release {tag} already exists with a different vendor APK; "
            "refusing to overwrite an immutable firmware release"
        )
    sums_asset = assets.get("SHA256SUMS")
    if sums_asset is None:
        die(f"release {tag} exists without SHA256SUMS; refusing to skip a partial release")
    info(f"release {tag} already exists with matching vendor APK")
    return "exists"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Parse a vendor APK URL and optionally update lock.json."
    )
    parser.add_argument("--url", required=True, help="vendor zip or APK download URL")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / ".work",
        help="directory for the downloaded archive and extracted APK",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="write the parsed APK into lock.json and related files",
    )
    parser.add_argument(
        "--check-release",
        action="store_true",
        help="check whether the firmware release already exists on GitHub",
    )
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", ""),
        help="GitHub OWNER/REPO for --check-release",
    )
    args = parser.parse_args()

    inspected = inspect_url(args.url, args.out_dir)
    outputs = {
        "firmware": inspected["firmware"],
        "tag": inspected["tag"],
        "apk_name": inspected["apk_name"],
        "apk_sha256": inspected["apk_sha256"],
        "package": inspected["package"],
        "version": inspected["version"],
        "url": inspected["url"],
        "apk_path": inspected["apk_path"],
    }

    if args.write:
        write_lock(inspected)

    if args.check_release:
        if not args.repo:
            die("--check-release requires --repo or GITHUB_REPOSITORY")
        status = check_release(inspected, args.repo)
        outputs["exists"] = "true" if status == "exists" else "false"

    write_github_output(outputs)
    print(json.dumps(outputs, indent=2))


if __name__ == "__main__":
    main()
