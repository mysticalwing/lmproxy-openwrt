#!/usr/bin/env python3
"""Read package name, version, and architecture from an OpenWrt APK v3 file."""

from __future__ import annotations

import argparse
import struct
import sys
import zlib
from pathlib import Path

ADB_TYPE_INT = 0x10000000
ADB_TYPE_INT_32 = 0x20000000
ADB_TYPE_INT_64 = 0x30000000
ADB_TYPE_BLOB_8 = 0x80000000
ADB_TYPE_BLOB_16 = 0x90000000
ADB_TYPE_BLOB_32 = 0xA0000000
ADB_TYPE_ARRAY = 0xD0000000
ADB_TYPE_OBJECT = 0xE0000000
ADB_VALUE_MASK = 0x0FFFFFFF
ADB_TYPE_MASK = 0xF0000000

ADBI_PKGINFO_NAME = 1
ADBI_PKGINFO_VERSION = 2
ADBI_PKGINFO_ARCH = 5
ADBI_PKG_PKGINFO = 1


def die(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(1)


def u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        die("APK metadata is truncated")
    return struct.unpack_from("<I", data, offset)[0]


def decompress_apk(raw: bytes) -> bytes:
    if len(raw) < 4 or raw[:3] != b"ADB":
        die("file is not an OpenWrt APK v3 package")
    kind = raw[3:4]
    if kind == b".":
        body = raw
    elif kind == b"d":
        body = zlib.decompress(raw[4:], wbits=-15)
    elif kind == b"c":
        if len(raw) < 6:
            die("APK compression header is truncated")
        algo = raw[4]
        payload = raw[6:]
        if algo == 0:
            body = payload
        elif algo == 1:
            body = zlib.decompress(payload, wbits=-15)
        elif algo == 2:
            try:
                from compression import zstd
            except ImportError:
                die("APK uses zstd compression, which this Python build cannot read")
            body = zstd.decompress(payload)
        else:
            die(f"unsupported APK compression method: {algo}")
    else:
        die(f"unsupported APK header: {raw[:4]!r}")
    if body[:8] != b"ADB.pckg":
        die("APK body is not a package")
    return body


def block_header(body: bytes, offset: int) -> tuple[int, int, int]:
    type_size = u32(body, offset)
    if type_size >> 30 != 0b11:
        block_type = type_size >> 30
        size = type_size & 0x3FFFFFFF
        header_size = 4
    else:
        if offset + 16 > len(body):
            die("APK metadata block header is truncated")
        block_type = type_size & 0x3FFFFFFF
        size = struct.unpack_from("<Q", body, offset + 8)[0]
        header_size = 16
    if size < header_size or offset + size > len(body):
        die("APK metadata block size is invalid")
    return block_type, header_size, size


class AdbPayload:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def value(self, typed: int):
        kind = typed & ADB_TYPE_MASK
        offset = typed & ADB_VALUE_MASK
        if typed == 0:
            return None
        if kind == ADB_TYPE_INT:
            return offset
        if kind == ADB_TYPE_INT_32:
            return u32(self.payload, offset)
        if kind == ADB_TYPE_INT_64:
            if offset + 8 > len(self.payload):
                die("APK metadata integer is truncated")
            return struct.unpack_from("<Q", self.payload, offset)[0]
        if kind == ADB_TYPE_BLOB_8:
            if offset >= len(self.payload):
                die("APK metadata blob is truncated")
            length = self.payload[offset]
            start = offset + 1
            end = start + length
            if end > len(self.payload):
                die("APK metadata blob is truncated")
            return self.payload[start:end]
        if kind == ADB_TYPE_BLOB_16:
            if offset + 2 > len(self.payload):
                die("APK metadata blob is truncated")
            length = struct.unpack_from("<H", self.payload, offset)[0]
            start = offset + 2
            end = start + length
            if end > len(self.payload):
                die("APK metadata blob is truncated")
            return self.payload[start:end]
        if kind == ADB_TYPE_BLOB_32:
            length = u32(self.payload, offset)
            start = offset + 4
            end = start + length
            if end > len(self.payload):
                die("APK metadata blob is truncated")
            return self.payload[start:end]
        if kind in (ADB_TYPE_ARRAY, ADB_TYPE_OBJECT):
            count = u32(self.payload, offset)
            if count < 1:
                die("APK metadata object is empty")
            items = [None]
            for index in range(1, count):
                items.append(self.value(u32(self.payload, offset + 4 * index)))
            return items
        die(f"unsupported APK metadata type: {kind:#x}")


def blob_text(value, field: str) -> str:
    if not isinstance(value, (bytes, bytearray)):
        die(f"APK metadata {field} is missing")
    text = bytes(value).decode("utf-8")
    if not text:
        die(f"APK metadata {field} is empty")
    return text


def parse_apk_info(path: Path) -> dict[str, str]:
    body = decompress_apk(path.read_bytes())
    block_type, header_size, size = block_header(body, 8)
    if block_type != 0:
        die("APK metadata block is missing")
    payload = body[8 + header_size : 8 + size]
    if len(payload) < 8:
        die("APK metadata payload is truncated")
    root = u32(payload, 4)
    reader = AdbPayload(payload)
    root_obj = reader.value(root)
    if not isinstance(root_obj, list) or len(root_obj) <= ADBI_PKG_PKGINFO:
        die("APK package info is missing")
    info = root_obj[ADBI_PKG_PKGINFO]
    if not isinstance(info, list):
        die("APK package info is missing")
    if len(info) <= ADBI_PKGINFO_ARCH:
        die("APK package architecture is missing")
    return {
        "package": blob_text(info[ADBI_PKGINFO_NAME], "name"),
        "version": blob_text(info[ADBI_PKGINFO_VERSION], "version"),
        "arch": blob_text(info[ADBI_PKGINFO_ARCH], "arch"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Print OpenWrt APK package metadata.")
    parser.add_argument("apk", type=Path)
    args = parser.parse_args()
    if not args.apk.is_file():
        die(f"APK not found: {args.apk}")
    info = parse_apk_info(args.apk)
    print(f"package: {info['package']}")
    print(f"version: {info['version']}")
    print(f"arch: {info['arch']}")


if __name__ == "__main__":
    main()
