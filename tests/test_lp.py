"""Super (liblp) metadata built from a firmware's own partition-group layout."""

import json
from pathlib import Path

from opx import lp
from opx.stubs import stub_image


def test_firmware_layout_matches_libre_fastboot_firmware_flasher_byte_for_byte():
    """tests/data/lp/*.img were written by LibreFastbootFirmwareFlasher's super_layout.rs (GPL-3.0); the .json
    next to each says what was asked for."""
    cases = sorted((Path(__file__).parent / "data" / "lp").glob("*.json"))
    assert len(cases) >= 5
    for case in cases:
        c = json.loads(case.read_text())
        md = lp.layout_from_groups([tuple(g) for g in c["groups"]], c["virtual_ab"], c["device_size"],
                                       stubs={n: len(stub_image(n)) for n in c.get("stubs", [])})
        image = lp.write_image(md)
        assert image == case.with_suffix(".img").read_bytes(), case.stem
        assert [x.name for x in lp.read_image(image).partitions] == [x.name for x in md.partitions]
