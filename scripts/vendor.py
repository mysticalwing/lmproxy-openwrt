"""Download and select the vendor OpenWrt 25.x x86_64 APK."""

from __future__ import annotations

import re
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from lockfile import die, sha256_file

APK_RE = re.compile(r"(^|/)lmygfbapp-openwrt-speed-25\.\d+-[^/]+\.apk$")
ARM_RE = re.compile(r"-(?:arm64|armv7|armhf|arm|aarch64)\.apk$")
USER_AGENT = "lmproxy-openwrt-build/1.0"


def info(message: str) -> None:
    print(f"==> {message}")


def download(url: str, dest: Path) -> None:
    info(f"downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(request, timeout=120) as response, tmp.open(
                "wb"
            ) as handle:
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
        tmp.unlink(missing_ok=True)
        die(f"download failed: {last_error}")
    tmp.replace(dest)
    info(f"downloaded {dest} ({dest.stat().st_size / 1024 / 1024:.1f} MiB)")


def url_basename(url: str) -> str:
    path = unquote(urlparse(url).path)
    return Path(path).name


def is_zip(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(4) == b"PK\x03\x04"


def is_apk(path: Path) -> bool:
    with path.open("rb") as handle:
        magic = handle.read(4)
    return len(magic) == 4 and magic[:3] == b"ADB"


def select_apk_entry(names: list[str]) -> str:
    candidates = [
        name for name in names if APK_RE.search(name) and not ARM_RE.search(name)
    ]
    if len(candidates) != 1:
        die(f"expected exactly one OpenWrt 25.x x86 APK, found: {candidates!r}")
    return candidates[0]


def extract_apk_from_zip(zip_path: Path, out_dir: Path) -> Path:
    with zipfile.ZipFile(zip_path) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        print("Archive entries:")
        for name in names:
            print(f"  {name}")
        entry = select_apk_entry(names)
        basename = entry.rsplit("/", 1)[-1]
        target = out_dir / basename
        with archive.open(entry) as source, target.open("wb") as dest:
            shutil.copyfileobj(source, dest, length=1024 * 1024)
    info(f"selected {entry}")
    info(f"extracted {target}")
    return target


def copy_direct_apk(source: Path, out_dir: Path, basename: str) -> Path:
    if not APK_RE.search(basename) or ARM_RE.search(basename):
        die(f"APK name is not an OpenWrt 25.x x86 package: {basename}")
    target = out_dir / basename
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    info(f"selected {basename}")
    return target


def materialize_apk(
    *,
    out_dir: Path,
    url: str | None = None,
    zip_path: Path | None = None,
    apk_path: Path | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    sources = [item is not None for item in (url, zip_path, apk_path)]
    if sum(sources) != 1:
        die("provide exactly one of url, zip, or apk")

    if apk_path is not None:
        if not apk_path.is_file():
            die(f"vendor apk not found: {apk_path}")
        if not is_apk(apk_path):
            die(f"file is not an OpenWrt APK: {apk_path}")
        return copy_direct_apk(apk_path, out_dir, apk_path.name)

    if zip_path is not None:
        if not zip_path.is_file():
            die(f"vendor zip not found: {zip_path}")
        source = zip_path
        source_name = zip_path.name
    else:
        assert url is not None
        source_name = url_basename(url) or "vendor.download"
        source = out_dir / "vendor.download"
        download(url, source)

    if is_zip(source):
        zip_copy = out_dir / "vendor.zip"
        if source.resolve() != zip_copy.resolve():
            shutil.copy2(source, zip_copy)
        return extract_apk_from_zip(zip_copy, out_dir)
    if is_apk(source):
        basename = source_name if source_name.endswith(".apk") else source.name
        if url is not None:
            basename = url_basename(url) or basename
        return copy_direct_apk(source, out_dir, basename)
    die(f"download is neither a zip archive nor an OpenWrt APK: {source_name}")


def apk_sha256(path: Path) -> str:
    return sha256_file(path)
