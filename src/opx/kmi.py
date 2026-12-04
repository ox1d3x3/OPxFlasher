"""The KMI (kernel module interface, e.g. android15-6.6) of the kernel inside a boot image.

A GKI kernel only loads modules built for its KMI, and the phone's vendor_dlkm / system_dlkm modules come
with the ROM. A custom kernel (or KernelSU's LKM) therefore only fits a ROM whose own kernel has the same
KMI. Ported from LibreFastbootFirmwareFlasher's root.rs (GPL-3.0, mrFrok), with pure-Python gzip / lz4.
"""

from __future__ import annotations

import gzip
import re
import struct
from pathlib import Path

BOOT_MAGIC = b"ANDROID!"
LZ4_LEGACY = 0x184C2102
LZ4_FRAME = 0x184D2204
MAX_KERNEL = 256 << 20


class KmiError(ValueError):
    pass


def boot_kernel(data: bytes) -> bytes:
    """The kernel blob of a boot image (header v0-v4)."""
    if len(data) < 44 or data[:8] != BOOT_MAGIC:
        raise KmiError("not an Android boot image")
    kernel_size, = struct.unpack_from("<I", data, 8)
    version, = struct.unpack_from("<I", data, 40)
    page = 4096 if version >= 3 else struct.unpack_from("<I", data, 36)[0]
    if kernel_size == 0:
        raise KmiError("the boot image has no kernel (an init_boot or a vendor_boot?)")
    if not page or page > 1 << 20:
        raise KmiError("the boot image header is damaged")
    if page + kernel_size > len(data):
        raise KmiError("the boot image is cut short")
    return data[page:page + kernel_size]


def lz4_block(src: bytes, limit: int = MAX_KERNEL) -> bytes:
    """Decompress one raw LZ4 block."""
    out = bytearray()
    i, n = 0, len(src)
    while i < n:
        token = src[i]
        i += 1
        length = token >> 4
        if length == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        out += src[i:i + length]
        i += length
        if i >= n:
            break
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if not offset or offset > len(out):
            raise KmiError("damaged lz4 data")
        match = token & 15
        if match == 15:
            while True:
                b = src[i]
                i += 1
                match += b
                if b != 255:
                    break
        match += 4
        start = len(out) - offset
        for k in range(match):  # may overlap itself
            out.append(out[start + k])
        if len(out) > limit:
            raise KmiError("the kernel unpacks to more than expected")
    return bytes(out)


def _lz4_legacy(data: bytes) -> bytes:
    out, pos = bytearray(), 4
    while pos + 4 <= len(data):
        size, = struct.unpack_from("<I", data, pos)
        pos += 4
        if size == LZ4_LEGACY:
            continue
        if pos + size > len(data):
            break  # padding after the last block
        out += lz4_block(data[pos:pos + size])
        pos += size
    return bytes(out)


def _lz4_frame(data: bytes) -> bytes:
    flags = data[4]
    pos = 6 + (8 if flags & 0x08 else 0) + (4 if flags & 0x01 else 0) + 1  # FLG, BD, [size], [dict id], HC
    block_checksum = bool(flags & 0x10)
    out = bytearray()
    while pos + 4 <= len(data):
        size, = struct.unpack_from("<I", data, pos)
        pos += 4
        if size == 0:
            break
        raw, size = size & 0x80000000, size & 0x7FFFFFFF
        block = data[pos:pos + size]
        out += block if raw else lz4_block(block)
        pos += size + (4 if block_checksum else 0)
    return bytes(out)


def decompress_kernel(kernel: bytes) -> bytes:
    if kernel[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(kernel)
        except (OSError, EOFError) as e:
            raise KmiError(f"could not unpack the gzip kernel: {e}") from e
    magic = struct.unpack_from("<I", kernel, 0)[0] if len(kernel) >= 4 else 0
    if magic == LZ4_LEGACY:
        return _lz4_legacy(kernel)
    if magic == LZ4_FRAME:
        return _lz4_frame(kernel)
    return kernel


def parse_kmi(release: str) -> str | None:
    """`6.6.30-android15-8-o-g...` -> `android15-6.6`; None for a kernel that isn't GKI."""
    m = re.match(r"(\d+)\.(\d+)\D", release + " ")
    a = re.search(r"android(\d+)", release)
    return f"android{a.group(1)}-{m.group(1)}.{m.group(2)}" if m and a else None


def kmi_from_kernel(kernel: bytes) -> str | None:
    """The KMI from the `Linux version ...` banner inside a kernel image."""
    for m in re.finditer(rb"Linux version ([^\s\x00]+)", kernel):
        kmi = parse_kmi(m.group(1).decode("ascii", "replace"))
        if kmi:
            return kmi
    return None


def kmi_of_boot(data: bytes) -> str:
    kmi = kmi_from_kernel(decompress_kernel(boot_kernel(data)))
    if not kmi:
        raise KmiError("the kernel in this boot image isn't a GKI kernel (no androidNN in its version)")
    return kmi


def kmi_of_boot_file(path: Path | str) -> str:
    return kmi_of_boot(Path(path).read_bytes())
