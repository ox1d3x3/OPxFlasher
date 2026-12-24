# Adding a phone to OPxFlasher

OPxFlasher knows each phone through a small JSON **profile**. Adding your phone means
writing one profile, trying it locally, and opening a pull request.

## 1. Collect the facts (USB debugging on)

```sh
adb shell getprop ro.product.model     # e.g. CPH2581  (one per variant)
adb shell getprop ro.product.device    # codename, e.g. OP595DL1
adb shell getprop ro.build.display.id
adb shell ls /dev/block/by-name        # partition names
```

Ask owners of the other variants (CN / IN / EU / NA / Global) for their `ro.product.model`.

## 2. Write the profile

`oneplus-12.json`:

```json
{
  "id": "oneplus-12",
  "name": "OnePlus 12",
  "inherits": "oplus-generic",
  "match": { "ro.product.model": ["PJD110", "CPH2581", "CPH2583", "CPH2573"] },
  "variants": { "PJD110": "China", "CPH2581": "EU", "CPH2583": "NA", "CPH2573": "India" },
  "codenames": ["OP595DL1", "OP595EL1"],
  "recovery_boards": ["waffle"],
  "notes": "Where the variant list came from, anything special about this phone."
}
```

- `inherits` must be `oplus-generic`; you get its backup lists and its **never-flash** list.
  You can add partitions to `never_flash`, never remove them.
- `known_issues` (optional): builds that brick on certain reboots, e.g.
  `{"match": {"ro.build.display.id": "CPH2581_15.0.0.1*"}, "severity": "danger", "blocks": ["fastbootd"], "message": "..."}`.
  `blocks` may contain `fastbootd` and `bootloader`.
- `codenames` (optional): the phone's `ro.product.device` in each region, when they differ (OnePlus 13:
  `OP5D0DL1` China, `OP5D55L1` EU / India). Listed codenames count as the same phone, so a ROM for another
  region reaches the Variant check (the user confirms the change) instead of a Device match STOP. Leave a
  region out until you've seen its real value: an unknown codename still stops.
- `recovery_boards` (optional): the board name custom recoveries report (for restore zips).
- `keep_apps` (optional): apps the **Apps** page must never remove on this phone, e.g.
  `["com.oplus.battery", "com.oplus.telephony*"]` (a trailing `*` matches a prefix). Only adds to the built-in list.
- `firmware_in_fastbootd: true` when the phone's bootloader fastboot refuses firmware partitions
  (`xbl`, `abl` ...; OnePlus 13): every physical image is then written from fastbootd.
- `cn_hardware_keep` / `cn_hardware_from_android` (OnePlus 13: `["abl", "engineering_cdt"]`, `17`):
  from that Android version the flash dialog asks whether the phone is China hardware; if it is, those
  images stay as the phone has them, fastbootd runs first from the phone's own recovery, and the
  bootloader images (recovery included) are written last from the old bootloader. `cn_hardware_note`
  is shown with it, e.g. that nobody has tested it on that phone yet.
- `modem_hold` (OnePlus 13): from build `from` on, the ROMs of these `regions` bring a modem China hardware had better
  not take; a phone that runs `keep` or newer may keep its own. `sha256` is how that modem's hash starts, `built`
  when the Global `keep` build was made (`ro.build.date.utc`). Give a source for it in the pull request.
- `custom_recoveries` (optional): official download pages of custom recoveries built for this phone,
  e.g. `[{"name": "AERA", "url": "https://aera-recovery.com/devices/dodge"}]` (https only). OPxFlasher
  only links to them: the owner downloads the file and loads it in Flash image.
- Leave `qcom_arb_validated` out. It's only set after anti-rollback numbers are checked
  against real firmware.

## 3. Try it

```sh
opx profile check oneplus-12.json      # validates it
opx profile install oneplus-12.json    # copies it to your user profiles folder
opx info                               # should now say "Profile: OnePlus 12"
```

User profiles never replace built-in ones; remove the file from the folder
`opx profile list` shows to uninstall it.

## 4. Send it

Put the file in `src/opx/profiles/` and open a pull request. CI checks every bundled
profile (`tests/test_profiles.py`), on Windows, Linux and macOS. Please say which phone you
tested it on and what you ran (backup? ROM check?).
