#!/usr/bin/env python3
"""Build a preconfigured OpenWrt LAN-proxy image with Image Builder."""

from __future__ import annotations

import argparse
import gzip
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lockfile import ROOT, die, firmware_version, load_lock, sha256_file

WORK_DIR = ROOT / ".work"
DIST_DIR = ROOT / "dist"
FILES_DIR = ROOT / "files"
IMAGE_PACKAGES = ("luci-ssl", "qemu-ga")
REQUIRED_TRAVERSABLE_DIRS = (
    "etc",
    "lib",
    "usr/lib",
    "usr/share/rpcd",
    "www",
)
REQUIRED_READABLE_FILES = (
    "etc/group",
    "etc/passwd",
)
REQUIRED_EXECUTABLES = (
    "sbin/ubusd",
    "usr/sbin/uhttpd",
    "usr/bin/qemu-ga",
    "etc/init.d/qemu-ga",
    "etc/hotplug.d/virtio-ports/00-virtio-ports",
    "etc/hotplug.d/virtio-ports/10-qemu-ga",
)
REQUIRED_ENABLED_SERVICES = ("qemu-ga",)

REQUIRED_TOOLS = (
    "make",
    "gcc",
    "gawk",
    "getopt",
    "unzip",
    "rsync",
    "wget",
    "file",
    "tar",
    "python3",
    "qemu-img",
)


def info(message: str) -> None:
    print(f"==> {message}")


def require_tools() -> None:
    missing = [name for name in REQUIRED_TOOLS if shutil.which(name) is None]
    if missing:
        die("missing build tools: " + ", ".join(missing))
    if shutil.which("zstd") is None and shutil.which("unzstd") is None:
        die("missing build tools: zstd")


def download(url: str, dest: Path) -> None:
    info(f"downloading {url}")
    request = urllib.request.Request(
        url, headers={"User-Agent": "lmproxy-openwrt-build/1.0"}
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    with urllib.request.urlopen(request, timeout=120) as response, tmp.open("wb") as out:
        shutil.copyfileobj(response, out, length=1024 * 1024)
    tmp.replace(dest)
    info(f"downloaded {dest} ({dest.stat().st_size / 1024 / 1024:.1f} MiB)")


def fetch_apk(zip_path: Path | None) -> Path:
    command = [sys.executable, str(ROOT / "scripts" / "fetch_apk.py")]
    if zip_path is not None:
        command.extend(["--zip", str(zip_path)])
    subprocess.run(command, check=True)
    lock = load_lock()
    apk_path = WORK_DIR / lock["vendor"]["apk_name"]
    if not apk_path.is_file():
        die(f"vendor APK not found after fetch: {apk_path}")
    return apk_path


def imagebuilder_url(lock: dict) -> str:
    version = lock["openwrt_version"]
    filename = lock["imagebuilder"]["filename"]
    return (
        f"https://downloads.openwrt.org/releases/{version}/targets/"
        f"{lock['target']}/{filename}"
    )


def ensure_imagebuilder(lock: dict) -> Path:
    archive = WORK_DIR / lock["imagebuilder"]["filename"]
    expected = lock["imagebuilder"]["sha256"]
    if not archive.is_file() or sha256_file(archive) != expected:
        download(imagebuilder_url(lock), archive)
    actual = sha256_file(archive)
    if actual != expected:
        die(f"Image Builder sha256 mismatch: expected {expected}, got {actual}")

    extract_root = WORK_DIR / "imagebuilder"
    marker = extract_root / ".extracted-sha256"
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == expected:
        matches = list(extract_root.glob("openwrt-imagebuilder-*"))
        if len(matches) == 1 and matches[0].is_dir():
            return matches[0]

    if extract_root.exists():
        shutil.rmtree(extract_root)
    extract_root.mkdir(parents=True)
    info(f"extracting {archive.name}")
    subprocess.run(
        ["tar", "-xf", str(archive), "-C", str(extract_root)],
        check=True,
    )
    matches = [path for path in extract_root.iterdir() if path.is_dir()]
    if len(matches) != 1:
        die(f"expected one Image Builder directory, found: {matches!r}")
    marker.write_text(expected + "\n", encoding="utf-8")
    return matches[0]


def write_release_file(overlay: Path, lock: dict) -> None:
    release = overlay / "etc" / "lmproxy-openwrt-release"
    release.parent.mkdir(parents=True, exist_ok=True)
    release.write_text(
        "\n".join(
            [
                f"FIRMWARE_VERSION={firmware_version(lock)}",
                f"OPENWRT_VERSION={lock['openwrt_version']}",
                f"LMPROXY_VERSION={lock['vendor']['version']}",
                f"LMPROXY_PACKAGE={lock['vendor']['package']}",
                "",
            ]
        ),
        encoding="utf-8",
    )


def stage_imagebuilder(builder_dir: Path, apk_path: Path, lock: dict) -> None:
    packages_dir = builder_dir / "packages"
    packages_dir.mkdir(exist_ok=True)
    vendor = lock["vendor"]
    staged_name = f"{vendor['package']}-{vendor['version']}.apk"
    staged = packages_dir / staged_name
    shutil.copy2(apk_path, staged)
    info(f"staged {staged.name}")

    overlay = builder_dir / "files"
    if overlay.exists():
        shutil.rmtree(overlay)
    shutil.copytree(FILES_DIR, overlay)
    defaults = overlay / "etc" / "uci-defaults" / "99z-lan-proxy"
    defaults.chmod(0o755)
    static_dns = overlay / "etc" / "hotplug.d" / "iface" / "99-lan-static-dns"
    static_dns.chmod(0o755)
    write_release_file(overlay, lock)


def imagebuilder_env() -> dict[str, str]:
    env = os.environ.copy()
    cleaned = []
    for entry in env.get("PATH", "").split(":"):
        if entry.startswith("/") and " " not in entry and "\\" not in entry:
            cleaned.append(entry)
    env["PATH"] = ":".join(cleaned) if cleaned else "/usr/bin:/bin"
    return env


def image_packages(lock: dict) -> str:
    return " ".join((*IMAGE_PACKAGES, lock["vendor"]["package"]))


def find_rootfs(builder_dir: Path) -> Path:
    matches = sorted(
        path
        for path in (builder_dir / "build_dir").glob("target-*/root-*")
        if path.is_dir()
    )
    if len(matches) != 1:
        die(f"expected one Image Builder rootfs, found: {matches!r}")
    return matches[0]


def normalize_rootfs_permissions(rootfs: Path) -> None:
    """Restore directories the vendor APK installs as mode 0700.

    apk applies the package directory ACL on install, so a 0700 /usr/lib
    prevents the ubus user from loading shared libraries and boot stops.
    """
    fixed: list[str] = []
    for path in sorted(rootfs.rglob("*")):
        if path.is_symlink() or not path.is_dir():
            continue
        mode = path.stat().st_mode & 0o777
        if mode != 0o700:
            continue
        path.chmod(0o755)
        fixed.append(str(path.relative_to(rootfs)))
    if fixed:
        info("normalized directory permissions: " + ", ".join(fixed))
    else:
        info("rootfs directory permissions already allow non-root access")


def verify_rootfs(rootfs: Path) -> None:
    for relative in REQUIRED_TRAVERSABLE_DIRS:
        path = rootfs / relative
        if not path.is_dir():
            die(f"rootfs is missing directory: {relative}")
        mode = path.stat().st_mode & 0o777
        if mode & 0o005 != 0o005:
            die(f"rootfs directory is not traversable: {relative} mode {mode:04o}")
    for relative in REQUIRED_READABLE_FILES:
        path = rootfs / relative
        if not path.is_file():
            die(f"rootfs is missing file: {relative}")
        mode = path.stat().st_mode & 0o777
        if mode & 0o004 != 0o004:
            die(f"rootfs file is not readable: {relative} mode {mode:04o}")
    for relative in REQUIRED_EXECUTABLES:
        path = rootfs / relative
        if not path.is_file():
            die(f"rootfs is missing executable: {relative}")
        mode = path.stat().st_mode & 0o777
        if mode & 0o001 != 0o001:
            die(f"rootfs executable is not runnable: {relative} mode {mode:04o}")
    rc_dir = rootfs / "etc" / "rc.d"
    for service in REQUIRED_ENABLED_SERVICES:
        enabled = sorted(rc_dir.glob(f"S*{service}"))
        if not enabled:
            die(f"rootfs service is not enabled: {service}")
    info(f"verified rootfs: {rootfs}")


def run_imagebuilder(builder_dir: Path, lock: dict) -> Path:
    bin_dir = builder_dir / "bin"
    if bin_dir.exists():
        shutil.rmtree(bin_dir)
    packages = image_packages(lock)
    command = [
        "make",
        "image",
        f"PROFILE={lock['profile']}",
        f"PACKAGES={packages}",
        "FILES=files/",
        f"ROOTFS_PARTSIZE={lock['rootfs_partsize_mb']}",
        "ROOTFS_FILESYSTEM=ext4",
    ]
    info("building image: " + " ".join(command))
    subprocess.run(command, cwd=builder_dir, check=True, env=imagebuilder_env())

    rootfs = find_rootfs(builder_dir)
    normalize_rootfs_permissions(rootfs)
    verify_rootfs(rootfs)

    rebuild = [
        "make",
        "build_image",
        f"USER_PROFILE={lock['profile']}",
        f"CONFIG_TARGET_ROOTFS_PARTSIZE={lock['rootfs_partsize_mb']}",
    ]
    info("rebuilding images after permission fix: " + " ".join(rebuild))
    subprocess.run(rebuild, cwd=builder_dir, check=True, env=imagebuilder_env())

    target_dir = builder_dir / "bin" / "targets" / lock["target"]
    if not target_dir.is_dir():
        die(f"Image Builder output not found: {target_dir}")
    return target_dir


def artifact_name(original: str, lock: dict) -> str:
    prefix = f"openwrt-{lock['openwrt_version']}-"
    if not original.startswith(prefix):
        die(f"unexpected image name: {original}")
    return f"{firmware_version(lock)}-{original[len(prefix):]}"


PVE_IMAGE_SUFFIXES = (
    "-generic-ext4-combined.img.gz",
    "-generic-ext4-combined-efi.img.gz",
)


def decompress_gzip(source: Path, dest: Path) -> None:
    with gzip.open(source, "rb") as src, dest.open("wb") as out:
        shutil.copyfileobj(src, out)


def export_qcow2(image_gz: Path, dest: Path) -> None:
    qemu_img = shutil.which("qemu-img")
    if qemu_img is None:
        die("missing build tools: qemu-img")
    raw = dest.with_suffix(".img")
    decompress_gzip(image_gz, raw)
    try:
        subprocess.run(
            [
                qemu_img,
                "convert",
                "-f",
                "raw",
                "-O",
                "qcow2",
                "-c",
                str(raw),
                str(dest),
            ],
            check=True,
        )
    finally:
        raw.unlink(missing_ok=True)


def export_artifacts(target_dir: Path, lock: dict) -> Path:
    version = lock["openwrt_version"]
    firmware = firmware_version(lock)
    out_dir = DIST_DIR / firmware
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    images = sorted(
        path
        for path in target_dir.iterdir()
        if path.is_file()
        and path.name.startswith(f"openwrt-{version}-")
        and path.name.endswith(PVE_IMAGE_SUFFIXES)
    )
    if not images:
        die(f"no PVE disk images found in {target_dir}")

    exported: list[Path] = []
    for image in images:
        dest = out_dir / artifact_name(image.name[: -len(".img.gz")] + ".qcow2", lock)
        export_qcow2(image, dest)
        exported.append(dest)

    sums = out_dir / "SHA256SUMS"
    lines = [f"{sha256_file(path)}  {path.name}" for path in sorted(exported)]
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    info(f"firmware: {firmware}")
    info(f"artifacts in {out_dir}")
    for path in sorted(exported):
        info(f"  {path.name}")
    return out_dir


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build the OpenWrt LAN-proxy image with the vendor APK."
    )
    parser.add_argument(
        "--zip",
        type=Path,
        help="use an already downloaded vendor zip instead of fetching it",
    )
    parser.add_argument(
        "--print-version",
        action="store_true",
        help="print the firmware version and exit",
    )
    args = parser.parse_args()

    lock = load_lock()
    if args.print_version:
        print(firmware_version(lock))
        return

    require_tools()
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    info(f"firmware: {firmware_version(lock)}")

    apk_path = fetch_apk(args.zip)
    builder_dir = ensure_imagebuilder(lock)
    stage_imagebuilder(builder_dir, apk_path, lock)
    target_dir = run_imagebuilder(builder_dir, lock)
    export_artifacts(target_dir, lock)


if __name__ == "__main__":
    main()
