"""KMI of the kernel in a boot image: raw, gzip, lz4 legacy and lz4 frame kernels (fixtures made with lz4)."""

import gzip
from pathlib import Path

import pytest
import romfactory as rf

from opx import kmi

DATA = Path(__file__).parent / "data" / "kmi"


def test_kmi_from_every_kernel_packing():
    raw = (DATA / "kernel.raw").read_bytes()
    packed = {"raw": raw, "gzip": gzip.compress(raw), "lz4-legacy": (DATA / "kernel.lz4-legacy").read_bytes(),
              "lz4-frame": (DATA / "kernel.lz4-frame").read_bytes()}
    for name, kernel in packed.items():
        assert kmi.decompress_kernel(kernel) == raw, name
        for version in (2, 4):
            assert kmi.kmi_of_boot(rf.build_kernel_boot(kernel, version)) == "android15-6.6", (name, version)


def test_parse_kmi():
    assert kmi.parse_kmi("6.6.30-android15-8-o-g1a2b") == "android15-6.6"
    assert kmi.parse_kmi("6.12.23-android16-5-maybe-dirty") == "android16-6.12"
    assert kmi.parse_kmi("5.4.0-qgki") is None


def test_not_a_kernel():
    with pytest.raises(kmi.KmiError, match="no kernel"):
        kmi.kmi_of_boot(rf.build_boot_image())  # an init_boot: ramdisk only
    with pytest.raises(kmi.KmiError, match="not an Android boot image"):
        kmi.kmi_of_boot(b"\0" * 8192)
    with pytest.raises(kmi.KmiError, match="isn't a GKI kernel"):
        kmi.kmi_of_boot(rf.build_kernel_boot(b"Linux version 4.19.157-perf+ #1\0"))
