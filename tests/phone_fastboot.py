"""A stand-in for fastboot used by the tests, backed by the same fake phone
folder as fake_adb.py plus a state file:

  $FAKE_DEVICE_DIR/fastboot.json
    mode              android | bootloader | fastbootd | brick
    serial, slot, unlocked, super_size
    fastbootd_broken  rebooting to fastbootd bricks the phone (ColorOS 17 CN)
    fail_flash        partition name whose flash fails
    refuse            {"bootloader": [...], "fastbootd": [...]}: partitions a mode won't write
    refuse_running    partitions fastbootd won't write for the slot it booted from (booted_slot): the modem
                      (real OnePlus 13: the bootloader refuses xbl, fastbootd refuses modem)
    silent            listed in `fastboot devices` but answers nothing (a stuck bootloader / dead USB link)
    drop_once         partition whose first flash loses the USB link; the phone stays where it is (a replug)
    drop_on_flash     partition name whose flash loses the USB link and the phone restarts to Android
    no_size           partition names whose partition-size isn't answered (real OnePlus 13 fastbootd: modem)
    unseen_fastbootd  Windows misses the switch to fastbootd: the phone is there but not listed until the cable is
                      plugged in again (a test clears it, as a replug would)
    fetch_first       the fastboot client fetches super before a flash in the bootloader, which answers
                      'unknown command' (seen with platform-tools 37.0.3 on a OnePlus 13): nothing is written
    abl_needed        hex prefix the active slot's abl must start with for the bootloader's fastboot to come up
                      (ColorOS 17 on China hardware: without it the phone falls through to Android)
    log               every command that changed something
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(os.environ["FAKE_DEVICE_DIR"])
STATE = ROOT / "fastboot.json"


def load() -> dict:
    return json.loads(STATE.read_text())


def save(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=1))


def err(text: str) -> None:
    sys.stderr.write(text + "\n")


def physical() -> dict:
    return {p.name: p.stat().st_size for p in (ROOT / "by-name").iterdir()}


def logical() -> dict:
    return {p.name: p.stat().st_size for p in (ROOT / "mapper").iterdir() if p.name != "control"}


def main(argv: list[str]) -> int:
    state = load()
    args = list(argv)
    if args[:1] == ["-s"]:
        args = args[2:]
    mode = state["mode"]
    if mode == "bootloader" and state.get("abl_needed"):
        abl = ROOT / "by-name" / f"abl_{state['slot']}"
        if not abl.read_bytes().startswith(bytes.fromhex(state["abl_needed"])):
            state["mode"] = mode = "android"  # no fastboot: the phone starts Android instead
            save(state)
    in_fastboot = mode in ("bootloader", "fastbootd")

    if state.get("unseen_fastbootd") and mode == "fastbootd":
        in_fastboot = False  # not listed, nothing answers: until the replug
    if args == ["devices"]:
        if in_fastboot:
            print(f"{state['serial']}\tfastboot")
        return 0
    if not in_fastboot:
        err("< waiting for any device >")
        return 1
    if state.get("silent"):
        err(f"{' '.join(args)} FAILED (Status read failed (Too many links))\nfastboot: error: Command failed")
        return 1

    slot = state["slot"]
    phys, logi = physical(), logical()

    def var(name: str) -> str | None:
        fixed = {
            "product": "testdevice",
            "unlocked": "yes" if state["unlocked"] else "no",
            "current-slot": slot,
            "slot-count": "2",
            "secure": "yes",
            "is-userspace": "yes" if mode == "fastbootd" else "no",
            "max-download-size": "0x10000000",
            "snapshot-update-status": state.get("snapshot", "none"),
        }
        if name in fixed:
            return fixed[name]
        if name.startswith("has-slot:"):
            p = name.split(":", 1)[1]
            return "yes" if f"{p}_a" in phys or f"{p}_a" in logi else "no"
        if name.startswith("partition-size:"):
            p = name.split(":", 1)[1]
            if p in state.get("no_size", []):
                return None
            if p == "super":
                return hex(state["super_size"])
            if p in phys:
                return hex(phys[p])
            if mode == "fastbootd" and p in logi:
                return hex(logi[p])
            return None
        if name.startswith("is-logical:"):
            p = name.split(":", 1)[1]
            return "yes" if p in logi else ("no" if p in phys or p == "super" else None)
        return None

    if args[:1] == ["getvar"]:
        name = args[1]
        if name == "all":
            for k in ("product", "unlocked", "current-slot", "is-userspace", "secure"):
                err(f"(bootloader) {k}:{var(k)}")
            if mode == "fastbootd":  # like real fastbootd: every logical partition, with its size
                for p_name in sorted(logi):
                    err(f"(bootloader) is-logical:{p_name}:yes")
                    err(f"(bootloader) partition-size:{p_name}:{hex(logi[p_name])}")
            err("all:\nFinished. Total time: 0.010s")
            return 0
        value = var(name)
        if value is None:
            err(f"getvar:{name} FAILED (remote: 'GetVar Variable Not found')")
            return 1
        err(f"{name}: {value}\nFinished. Total time: 0.001s")
        return 0

    def log(entry: str) -> None:
        state.setdefault("log", []).append(entry)

    vflags = []
    while args and args[0] in ("--disable-verity", "--disable-verification"):
        vflags.append(args.pop(0))
    if args[:1] == ["flash"]:
        part, image = args[1], Path(args[2])
        data = image.read_bytes()
        if (state.get("fetch_first") and state.get("mode") == "bootloader"
                and not os.environ.get("OPX_FAKE_OLD_FASTBOOT")):
            err("Fetching super (offset=0, size=100000)             FAILED (fetch:super:0x00000000:0x00100000 "
                "request failed: remote: 'unknown command')\nfastboot: error: Command failed")
            return 1
        if state.get("drop_once") == part:
            state["drop_once"] = None
            save(state)
            err(f"Sending '{part}' (4 KB)   FAILED (AdbWriteEndpointSync failed: The semaphore timeout period has "
                "expired. (121))\nfastboot: error: Command failed")
            return 1
        if state.get("drop_on_flash") == part:
            state["mode"] = "android"
            save(state)
            err(f"Sending '{part}' (98304 KB)   FAILED (Status read failed (Too many links))\n"
                "fastboot: error: Command failed")
            return 1
        if state.get("fail_flash") == part:
            err(f"Sending '{part}' OKAY\nWriting '{part}' FAILED (remote: 'Flash write failure')")
            return 1
        base = part[:-2] if part.endswith(("_a", "_b")) else part
        if base in state.get("refuse", {}).get(state.get("mode", ""), []):
            err(f"Sending '{part}' OKAY\nWriting '{part}' FAILED (remote: 'Flashing is not allowed for {part}')")
            return 1
        booted = state.get("booted_slot", slot)
        if mode == "fastbootd" and base in state.get("refuse_running", []) and (
                part == f"{base}_{booted}" or (part == base and slot == booted)):
            err(f"Sending '{part}' OKAY\nWriting '{part}' FAILED (remote: 'Operation not permitted')")
            return 1
        if part == "super":
            if len(data) > state["super_size"]:
                err("Writing 'super' FAILED (remote: 'image too large')")
                return 1
            (ROOT / "super.flashed").write_bytes(data)
        elif part in phys:
            if len(data) > phys[part]:
                err(f"Writing '{part}' FAILED (remote: 'image too large for partition')")
                return 1
            target = ROOT / "by-name" / part
            current = target.read_bytes()
            target.write_bytes(data + current[len(data):])
        elif mode == "fastbootd" and (part in logi or f"{part}_{slot}" in logi):
            (ROOT / "mapper" / (part if part in logi else f"{part}_{slot}")).write_bytes(data)
        else:
            err(f"Writing '{part}' FAILED (remote: 'partition does not exist')")
            return 1
        log(" ".join([*vflags, "flash", part]))
        save(state)
        err(f"Sending '{part}' OKAY\nWriting '{part}' OKAY\nFinished.")
        return 0

    if args[:1] == ["reboot"] or args[0] in ("reboot-bootloader", "reboot-fastboot"):
        target = args[1] if len(args) > 1 else {"reboot-bootloader": "bootloader", "reboot-fastboot": "fastboot"}.get(args[0], "")
        if target == "fastboot":
            state["mode"] = "brick" if state.get("fastbootd_broken") else "fastbootd"
            state["booted_slot"] = slot
        elif target == "bootloader":
            state["mode"] = "bootloader"
        elif target == "recovery":
            state["mode"] = "recovery"
        else:
            state["mode"] = "android"
        log(f"reboot {target}".strip())
        save(state)
        err("Rebooting\nFinished.")
        return 0

    if args[:1] == ["set_active"]:
        state["slot"] = args[1]
        log(f"set_active {args[1]}")
        save(state)
        return 0
    if args in (["flashing", "unlock"], ["oem", "unlock"]):
        style = state.get("unlock_style", "flashing")
        if args[0] != style:
            err("FAILED (remote: 'unknown command')")
            return 1
        if not state.get("oem_unlock_allowed", True):
            err("FAILED (remote: 'Flashing Unlock is not allowed')")
            return 1
        log(" ".join(args))
        if state.get("owner_confirms", True):  # the owner presses UNLOCK on the phone's screen
            state["unlocked"] = True
            state["wiped"] = True
        save(state)
        err("OKAY\nFinished.")
        return 0
    if args == ["-w"]:
        state["wiped"] = True
        log("wipe")
        save(state)
        err("Erasing 'userdata' OKAY\nErasing 'metadata' OKAY")
        return 0
    if args[:1] == ["wipe-super"] and len(args) == 2:
        if state.get("mode") != "fastbootd":
            err("FAILED (remote: 'unknown command')")
            return 1
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from opx import lp

        md = lp.read_image(Path(args[1]).read_bytes())  # a damaged image is refused, as liblp would
        if md.block_devices[0].size != state["super_size"]:
            err("FAILED (remote: 'super_empty.img does not match the super partition size')")
            return 1
        for f in (ROOT / "mapper").iterdir():
            if f.name != "control":
                f.unlink()
        for part in md.partitions:  # empty, in their groups; fastbootd grows each one when it's flashed
            (ROOT / "mapper" / part.name).write_bytes(b"")
        state["super_groups"] = {p.name: md.groups[p.group].name for p in md.partitions}
        log("wipe-super")
        save(state)
        err("Sending 'super_empty.img' OKAY\nUpdating super partition OKAY\nFinished.")
        return 0
    if args[:1] == ["delete-logical-partition"] and len(args) == 2:
        if state.get("mode") != "fastbootd":
            err("FAILED (remote: 'unknown command')")
            return 1
        target = ROOT / "mapper" / args[1]
        if not target.exists():
            err(f"FAILED (remote: 'Could not find partition {args[1]}')")
            return 1
        target.unlink()
        log(f"delete-logical-partition {args[1]}")
        save(state)
        return 0
    if args == ["snapshot-update", "cancel"]:
        state["snapshot"] = "none"
        log("snapshot-update cancel")
        save(state)
        return 0
    err(f"fake fastboot: unsupported {args}")
    return 99


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
