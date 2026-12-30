# OPxFlasher user guide

Everything OPxFlasher does, in the order you'd usually use it. For installing, see the
[README](../README.md#download); for every command, see the [command-line reference](CLI.md).

1. [How OPxFlasher keeps your phone safe](#how-opxflasher-keeps-your-phone-safe)
2. [Backup](#backup)
3. [ROM check (dry run)](#rom-check-dry-run)
4. [Flashing a ROM](#flashing-a-rom)
5. [Restore the whole ROM from a backup](#restore-the-whole-rom-from-a-backup)
6. [Region conversion and signal restore](#region-conversion-and-signal-restore)
7. [Root assistant](#root-assistant)
8. [Reboot and flash one image](#reboot-and-flash-one-image)
9. [Official ROMs](#official-roms)
    - [Convert to a full ROM](#convert-to-a-full-rom)
10. [Phone won't start?](#phone-wont-start)
11. [Apps (debloat)](#apps-debloat)
12. [Phone report](#phone-report)
13. [Diagnostics](#diagnostics)
14. [Everyday helpers](#everyday-helpers)

## How OPxFlasher keeps your phone safe

- **Fail closed.** If a check can't confirm something is safe, the tool stops.
- **Read-only by design.** The backup module can only run a small allow-list of
  read-only commands on the phone (`getprop`, `ls`, `blockdev --getsize64`,
  `sha256sum`, `dd if=` with no `of=`). Anything else is rejected before it is sent.
- **Verify everything.** Each image is hashed on the PC while it downloads and
  compared with `sha256sum` run on the phone.
- **Warn about known-bad firmware**, e.g. ColorOS 17 CN builds where rebooting to
  fastboot has bricked phones.

## Backup

| Mode | What it reads |
|---|---|
| **Network essentials** | `oplusstanvbk_a/b`, `my_region` – the files that carry region / signal setup |
| **Critical** (default) | Network + `persist*`, `modemst1/2`, `fsg`, `fsc`, `ocdt`, `devinfo`, `oplusreserve*` – IMEI, calibration and device identity |
| **Full firmware** | The whole Android OS: every physical partition (`super` includes all logical partitions), **none of your personal data** |

Empty space isn't stored: runs of zeros (a lot of `super`) are left as holes in the image
files, so a Full backup takes far less disk than the phone's partitions add up to, while
every file still reads back byte-for-byte (and hashes) the same. A Full backup is refused
while an OTA update is still being applied or merged, because `super` is half old, half new
until it finishes.

Your personal data is never backed up, in any mode: `userdata` (apps, photos,
files), `metadata` (its encryption data) and `frp` (Google account lock) are always
skipped. This is built into the code, so a device profile can't change it.

Backups need **root**: either a rooted system (Magisk / KernelSU / APatch, with root
granted to *Shell*) or a custom recovery with root ADB. Bootloader fastboot cannot
read partitions, so it is only used for information.

Each backup folder contains the `.img` files, a `manifest.json` (device, build,
slot, sizes, hashes, verification status) and a standard `SHA256SUMS` file.

## ROM check (dry run)

Point OPxFlasher at a firmware package and it tells you whether it is safe to
flash on **this** phone, and exactly what would be written where. Nothing is flashed.

- Reads **full OTA zips**, `payload.bin` and **folders of `.img` files**.
  A folder of loose images (for example the `OTA_FILES_HERE` folder of a fastboot "flasher"
  kit) has no OTA metadata, so OPxFlasher reads the phone model and build from the images' signed
  AVB data (`vbmeta_system`, `vbmeta_vendor`, `vbmeta`) instead. If those disagree about the device,
  or there's no such data, the device can't be confirmed and the check blocks. A flasher kit's
  *zip* can't be checked directly: unzip it and choose its images folder.
  Incremental OTAs are refused.
- Extracts any image from an OTA (hash-verified) – handy for `init_boot` when rooting.
- Compares the ROM with the **connected phone** (read-only) or a **backup folder**. With neither,
  it only checks the ROM itself (type, which phone it's for, its anti-rollback indexes) and asks you
  to connect the phone; nothing about the phone is guessed. Problems are listed first, then what
  passed, then notes.
- A phone **without root** is compared with what Android reports about it (model, variant, build,
  hardware project). Its partitions can't be read: the bootloader checks each image fits before
  writing, and the Qualcomm anti-rollback numbers are your decision (see *Anti-rollback you confirm*).
- A phone already in **fastboot / fastbootd / recovery** is compared with what it reported the last
  time OPxFlasher saw it in Android (same serial). Never seen in Android (or its Android doesn't
  start): it's known from the bootloader (e.g. `dodge` = OnePlus 13), so a ROM for another phone is
  still refused; the installed build and region can't be read, so you confirm "same or newer build"
  in the anti-rollback warning, and tick Wipe data yourself if the region changes.
- **Tabs:** *ROMs* gets, verifies and converts ROMs (nothing touches the phone); *Flash ROM* is
  just: choose the ROM → **Check ROM** → **Flash...**.
- **A backup is recommended, not required.** The Flash window asks for one; without it, choose
  *Go without a backup* (CLI: `opx flash --no-backup`, type `NO BACKUP`). Every other
  check stays: wrong phone, older build (fuse), region change (wipe + confirmation), ARB, identity
  partitions never written.
- **Mobile network files** (`oplusstanvbk`, `my_region`) aren't written by a same-region flash: the
  phone keeps its own. If the phone was converted from another region earlier, tick *This phone was
  converted...* to write your own ones from the backup you made before converting (Network
  essentials or Critical).

| Check | Blocks when |
|---|---|
| Package | the OTA is incremental, or can't be identified as full |
| Device match | the ROM's device codename differs from the phone's (e.g. an OnePlus 13 ROM on an OnePlus 15) |
| Variant | the ROM is for another variant of the same phone (e.g. CN PJZ110 vs Global CPH2653). You can go ahead by confirming it: tick *Yes, I want to flash this other variant* in the app (it starts unticked), or `--accept-variant-change` and typing CHANGE VARIANT on the command line. It's a region change, so a data wipe is required and your own signal files are restored |
| Known issue | the phone's current firmware is known to be dangerous (e.g. ColorOS 17 CN fastbootd) |
| Project | never blocks; warns when the ROM is built for another OPPO hardware project than the phone's (see *Cross-flashed phones* below) |
| Root | the connected phone has no root, so its partitions can't be compared |
| AVB rollback | the ROM's `vbmeta` rollback index is lower than the phone's |
| Qualcomm ARB | the ROM's anti-rollback version is lower than the phone's, **or the reader isn't validated yet** |
| Rollback fuse | OnePlus 13 / 13T / 15 on ColorOS 16.0.3.501 or later: the ROM (or backup) is **older than the installed build**, or its age can't be told. Installing an older build there blows a hardware fuse that nothing repairs, so this can't be overridden |
| Sizes | an image is bigger than its partition, or the dynamic groups don't fit in `super` |

`persist`, `modemst*`, `fsg`, `ocdt`, `devinfo`, `oplusreserve*`, `userdata`,
`metadata` and `frp` are always skipped. `oplusstanvbk` and `my_region` are the region / signal files:
they're **optional** (left as the phone has them, or restored from your own backup), unless the
ROM's vbmeta checks them at boot. Then they're always written from the ROM, because the phone's old
copy would fail verification with the new vbmeta. `odm` is build content and is always written.

### Cross-flashed phones (another hardware project)

OPPO and OnePlus number their hardware: the phone's board reports its **project**
(`ro.boot.prjname`, e.g. 24821), and a full OTA lists the projects it's built for
(`oplus_project_numbers`, e.g. 24875). Some shops convert one phone into another, for example an
OnePlus 13T (project 24821) running OnePlus 13s India firmware (CPH2723, project 24875). The
model and build then match the ROM, but the board doesn't.

On such a phone the phone's **own updater refuses** packages for another project: *Software
update* finds nothing, and *Local install* fails after a few seconds without installing anything.
OPxFlasher shows the ROM's project (in *Verify ROM* and next to the selected package) and the ROM
check warns when it differs from the phone's, with the NV id (region / carrier) of both.
OPxFlasher doesn't get around the phone's updater. Flashing from the bootloader (fastboot) doesn't
go through the updater, so this check isn't made there: OPxFlasher can flash a full ROM for the
phone's model that way, with root for the backup first and an unlocked bootloader (unlocking erases
the phone). **Don't relock the bootloader on a cross-flashed phone**: with any partition that
doesn't match what the bootloader expects, a locked phone won't start.

> **Qualcomm ARB is experimental.** The reader has not been validated against real
> OnePlus 13 firmware yet, so for now it always blocks and shows the raw numbers.
> Use `opx rom arb <image>` to compare them with values the community already knows;
> once confirmed, the profile is switched on.

## Verify a ROM

**ROMs → Verify ROM...** (also in the ROMs menu, or `opx rom verify <rom>`) checks any ROM
before you use it. No phone needed, nothing is written.

- **Integrity, every byte:** a full OTA's `payload.bin` against the SHA-256 in
  `payload_properties.txt` (or every data block against its own hash), an OPxFlasher full ROM
  against its recorded SHA-256 list, every zip entry against its CRC, sparse images chunk by chunk,
  and boot-type images (boot, init_boot, vendor_boot, dtbo, recovery) against the digests in the
  ROM's own `vbmeta`. For loose images (folders, flasher kits) the system-type images (system,
  vendor, product, odm, my_* ...) are also checked the way the phone does at boot: their dm-verity
  hash tree is rebuilt and its root compared with `vbmeta` (or the image's own AVB footer). A
  patched or damaged image fails. `--quick` (or unticking *Full check*) skips reading the data.
- **Complete:** the images a full ROM always has, and every partition the ROM's `vbmeta` chain
  covers. Logical images must be at least as big as the data `vbmeta` protects.
- **The right files:** boot, vendor_boot, vbmeta and dtbo must have their real headers; Qualcomm
  firmware must be signed ELF files.
- **Who can install it:** *OPxFlasher* (ROM check, then Flash), and *OrangeFox / AERA* (ready
  when it's an OPxFlasher recovery zip; otherwise after converting). When converting would make it
  usable, OPxFlasher lists the files it found and offers to convert it.

## Flashing a ROM

**Flash...** asks only what it has to, one question after the other. The one it needs next has a red number and a
pulsing ring; answered ones shrink to a line with a tick and **Change**. Everything else is chosen already: one line
says what, and **More options** has all of it (how to flash, quick setup, every option, the full list of steps). The
button at the bottom never just stays grey: it takes you to what's missing, or says what has to be fixed. The Flash
ROM, Root and Flash image pages point at the next step in the same way. With animations switched off in Windows, the
ring stands still.

What can be asked (whatever OPxFlasher knows already is ticked off for you):

- **Another model?** Only when the ROM is for another region of your phone.
- **Which hardware is your phone?** Only for the phones and ROMs where it matters; asked once, then remembered.
- **Your backup.** The newest one of this phone in your backup folder is used by itself. Or go without.
- **The anti-rollback warning**, when the versions can't be compared (see *Anti-rollback you confirm*).
- **A last look:** the versions, whether your data stays, and everything worth knowing about this flash. One click
  when nothing is erased and the ROM is surely for this phone and not older; otherwise you type `FLASH`. If you change
  anything afterwards, it asks again: you only ever agree to exactly what will be written.

Flashing only starts when **every** gate passes:

1. The ROM check has no blocking result. The single exception is the *unvalidated*
   Qualcomm ARB reader: one click when the phone itself shows that the ROM isn't older, else only through the
   anti-rollback warning (`ARB CHECKED` in the CLI). A lower ARB, a lower AVB index, a different
   device or an incremental OTA can never be overridden.
2. A **Critical or Full backup of this phone** is chosen (same serial; the model may differ only when the phone was
   converted to another region of the same phone), or you said you go without one.
3. The phone's current firmware is not known to break the reboot that is needed.
   On ColorOS 17 CN, OPxFlasher refuses to reboot to the bootloader or fastbootd at all.
4. You agreed to this exact flash: a click, or `FLASH` typed when data is erased or the versions can't be compared
   (always typed in the CLI).

How it flashes:

- Images are extracted and hash-checked **before** the phone is rebooted.
- Physical partitions go to **both slots** from the bootloader; `vbmeta` is written last.
- Logical partitions come from a `super.img` (flashed from the bootloader, no fastbootd),
  or through fastbootd only if you allow it and the firmware isn't flagged.
- Through fastbootd, if the current slot is missing a partition the firmware has (a phone converted
  from another region, say), fastbootd can't create it in the right group, and a partition made by
  hand would make the next OTA fail. OPxFlasher then rebuilds `super`'s layout (`wipe-super`) from
  the firmware's own partition groups, the same way the factory lays it out, and writes every logical
  partition into it. It only does this when the firmware brings every partition of the new layout and
  the phone has nothing that the layout would drop; otherwise it keeps the old behaviour and says why
  in the log (`super layout: ...`). `my_company` and `my_preload`, which full OTA packages leave out,
  get their empty factory stand-ins in both slots. The layout and the stand-ins come from
  LibreFastbootFirmwareFlasher (GPL-3.0).
- **Advanced: switch to the other slot** (off by default; CLI `--slot-switch`) is LibreFastbootFirmwareFlasher's
  Android 17 route. Everything is written from fastbootd: fastbootd can't write the modem of the slot it
  runs from, so the other slot is made active first; firmware goes to both slots (the modem to the new one
  only) and the system into the new slot, with `super` rebuilt if that slot has none. The phone then
  starts from the new slot. Not for China hardware, ROMs with a `super.img`, or ROMs without the system;
  a region file inside `super` must be included or restored, since the new slot has no copy of the
  phone's own. If it stops after the switch, don't start Android: Resume finishes it without switching
  again. The usual route stays the default because it's the one tested on these phones.
- A factory reset (`--wipe`, required for a region conversion) runs **first**, right after the
  bootloader check, while the bootloader is still the phone's own. With fastbootd, the flash ends
  there with a plain reboot instead of going back to the bootloader: a ColorOS / OxygenOS 17
  bootloader is reported to leave fastboot mode within a second on Chinese OnePlus 13 hardware.
- Never-flash partitions are refused again at the moment of writing.
- Every step is saved to `journal.json`. The run stops at the first error, and
  `opx flash --resume journal.json` continues without repeating finished steps.
  **Stop** waits for the current step; a running write is never interrupted.
- If the phone drops off USB or stops answering (fastboot says `Status read failed`,
  `Write to device failed`, `Too many links` or `no link`, or a question gets no reply), the flash
  stops right there. A silent phone is never taken for "this partition doesn't exist". That's the
  USB link, not the ROM: restart the phone into the bootloader (force it if it's stuck), use a port
  on the PC itself (a rear port, USB 2.0 if there is one, no hub or front-panel port) and a good data
  cable, then press **Resume**. The log names the fastboot used.
- **Phone hardware:** pick it once on the Phone page (**Hardware**, or **Phone → Phone hardware**):
  China, Global, Europe, India or North America. It's saved per phone and the flash and convert
  windows use it. Choose what the phone *is*, not what it runs: a Chinese phone converted to Global
  is still **China**.
- **Android 17 on a OnePlus 13 or 13T / 13s:** the flash window asks for the phone's hardware (only for Android 17
  and newer ROMs, or when the ROM's version can't be read; 15 → 16 and 16 → 16 flashes never ask). China hardware
  (PJZ110, PKX110, also when converted) keeps its Android 16 `abl` and `engineering_cdt` and
  never uses 17's fastboot (`--hardware cn` in the CLI). Recovery zips of such ROMs ask the same in
  Convert (`-cnhw.zip`); see *Convert to Global*. **On the 13T this rests on other owners' reports:**
  nobody has confirmed an Android 17 flash with OPxFlasher on one yet, and the app says so.
- On Windows the switch to fastbootd (and sometimes the link while in it) is often lost until the
  cable is plugged in again. When OPxFlasher can't see or reach the phone for about 10 seconds, it
  shows a yellow banner: **unplug the USB cable and plug it back in**, leaving the phone where it is.
  It then waits for the phone and does the step again, once, without stopping the flash. **Resume**
  also waits for the phone, and switches it between the bootloader and fastbootd if needed.
- **Keep my custom recovery** only works when nothing is written from fastbootd. fastbootd starts
  from the recovery partition, and a custom recovery made for another build may not start with the
  new boot images (AERA for 16 under a 17 ROM never brought fastbootd up). For a full ROM on the
  OnePlus 13 the ROM's own recovery is therefore written; put your custom recovery back
  afterwards with **Flash image**. Exception: China-hardware mode runs fastbootd from the phone's
  own recovery before any boot image changes, so there the box is honoured (AERA worked).
- The bootloader images (boot, dtbo, init_boot, modem, recovery, vbmeta*, vendor_boot on the
  OnePlus 13) go to `_a` then `_b` with no questions in between, the way Super Flasher writes them.
- Optional: factory reset (`--wipe`), don't reboot at the end (`--no-reboot`: the phone stays in the bootloader,
  or goes back to it from fastbootd),
  flash the ROM's region files (`--include oplusstanvbk,my_region`, usually off).

### Quick setup (presets)

The flash window's **Quick setup** sets the options below it with one click; you can still change them.

| Preset | Your data | Region / signal files | Recovery |
|---|---|---|---|
| Update | stays | the phone keeps its own | the ROM's |
| Update, keep my recovery | stays | the phone keeps its own | yours, when possible |
| Clean install | erased | the phone keeps its own | the ROM's |
| Full stock | erased | the ROM's | the ROM's |
| Convert, keep my signal (another region) | erased | your own, from the backup | the ROM's |

**Full stock** is the one for going back to a completely official phone, for example before selling it.

### Check for update

**Check for update** (Phone page, **Update** on the left, or Phone > Check for update...) finds the newest official build
for the phone's **own variant** and installs it the OPxFlasher way:

1. The phone must be in Android with USB debugging on: OPxFlasher reads its model, region
   (CPH2653 Global and CPH2653EEA EU are different variants) and the exact build it runs.
2. The OTA catalog is asked once (cached; nothing checks in the background). Only builds of the
   same model and region, and only **newer** than the installed one, are offered: never an older
   build (anti-rollback) and never another region.
3. **Download and install...** asks for the settings first, step by step (**Previous** / **Next**): what
   to make (an image folder for the PC, a zip for the custom recovery, or both), what stays on the
   phone (custom recovery, boot logo), China or Global hardware when the ROM needs to know, and where
   to save it. **Start cooking** then downloads and builds in the background, and the **Update** page opens (below).
   The settings can be saved as a **profile** for this phone: the next update starts with them, and so
   does the Official ROMs page when that phone is connected. Several profiles can be kept, picked and
   deleted in the second step. They're in `rom-profiles.json` next to the app's settings, on this PC
   only, and never part of an exported log. The hardware set on the Phone page wins over a profile's.
4. When it's ready, press **Check and flash...** there:
   the ROM is checked against the phone and the flash window opens. When OPxFlasher knows AERA is on
   the phone (it installed it, or saw the phone running it), route B (inside AERA) is preselected.

**The Update page** shows the whole way as steps, with one button for what comes next:

| Step | What happens |
|---|---|
| Download and build | How far it is. If it stopped: why, and **Continue** |
| Check and flash | Checks the ROM against the phone, then opens the flash window. Nothing is written before you confirm there |
| First start | Waits for the phone. It's done when the phone says it runs the new build |
| Get root back | Only when the phone had root. With an image saved on the Root page: **Re-root now**. Else the Root page with this ROM filled in, or a restart to the custom recovery to flash your kernel's zip there. **Look again** after that, or **Skip** |
| Look it over | What to try, and the phone report |

The steps follow what's really there: the files, the build the phone runs, whether it has root. So a step you did some
other way is ticked too, and you can close OPxFlasher or restart the phone in between.

Why not the phone's own updater: it writes everything in the package. On a China phone converted
to Global, Android 17's own `abl` / `engineering_cdt` break bootloader fastboot, and a custom
recovery is replaced. Through OPxFlasher, China-hardware mode keeps the phone's 16 `abl` /
`engineering_cdt`, and route B keeps AERA. Root (a patched init_boot or a custom kernel) is not
kept by any update: put it back afterwards.

Command line: `opx update` (check), `opx update --download FOLDER`, then
`opx install-in-recovery <zip>`.

### OnePlus 13 from 17.0.2.300 on: keep your modem (China hardware)

The developer of the GlobalCOS flasher compared the modem images and
[reports](https://sourceforge.net/projects/oneplus13-pjz110/files/17.0.2.300/) a new kind of region lock in the
modem of the Global and India builds 17.0.2.300, which 17.0.1.202 doesn't have. What's known and what isn't:

- He read it from the files. It **isn't active** in that build; he expects a later one to use it.
- Nobody else has confirmed it, and no phone locked by it has been reported.
- He ships 17.0.2.300 with 17.0.1.202's modem. That mix ran on a phone with the **India** build; for Global it's
  untested.
- The older region lock in the modem's settings is another thing. Keeping the modem doesn't change it.

So for **China hardware** (also when converted) OPxFlasher offers **Keep my phone's modem** with such a ROM: in the
update window, the flash window (both routes), Official ROMs and Build a full ROM. It's ticked by itself when the phone
runs 17.0.1.202 or newer and older than 17.0.2.300.

- An older modem can't stay (a 16 modem under 17 is reported to restart the phone every few minutes), nor one from
  another region's build: flash 17.0.1.202 first. The recovery zip (`-keepmodem`) checks this on the phone before it
  writes anything.
- If the network misbehaves afterwards, flash the ROM's own modem: **Flash image**, partition `modem`, with `modem.img`
  from the ROM's image folder. That brings the new region lock with it.
- Keep the 17.0.1.202 package or image folder too: its `modem.img` is the way back to that modem. A Critical backup
  holds the modem's settings (`modemst1`, `modemst2`, `fsg`), not the modem itself.
- The phone's own updater writes the new modem. So does an older OPxFlasher.
- **Custom kernel:** 17.0.2.300's `dtbo` turns off a modem memory region, and 6.18 custom kernels
  [hung at the logo](https://github.com/palazik/op13_kernel_6.18/releases/tag/test-96) until they were changed for that.
  Whether 6.6 ones are fine isn't known. Start the phone once with the ROM's own kernel, then flash yours, and keep the ROM's
  `boot.img` at hand.

Command line: `--keep-modem` with `opx flash`, `opx install-in-recovery` and `opx rom convert` (all with
`--hardware cn`).

### When the flash waits for the phone

A flash switches the phone between the bootloader and fastbootd. Usually that takes a few seconds
and you see nothing. When it takes longer (often Windows simply missing the switch to fastbootd
until the cable is plugged in again), a **Waiting for the phone** window opens instead of the flash
failing after a timeout:

- it says which mode the flash needs and what the phone's screen should show;
- it shows, live, what OPxFlasher sees: not on USB, in the bootloader, in fastbootd, listed but not
  answering, or started Android;
- it tells you what to do: unplug and replug the cable and press **Check now** (don't restart the
  phone); if fastbootd never comes up, what to write and how to Resume;
- as soon as the phone is in the right mode, **Continue flashing** lights up and the flash carries on
  by itself after 3 seconds;
- **Stop flashing** stops there: nothing more is written and Resume carries on from that step.

There's no time limit while the window is open. A USB link that drops in the middle of a step opens
the same window. (The command line keeps the old behaviour: it waits, hints at a replug, and stops
after a timeout.)

### Two ways to flash: from the PC (A) or inside AERA (B)

On phones with a known custom recovery (the OnePlus 13: AERA), the flash window starts with
**How to flash**:

- **A. From the PC (fastboot / fastbootd)**: everything above. Works with the stock recovery;
  changing region and wiping data are possible.
- **B. Inside the custom recovery (AERA)**: OPxFlasher makes a recovery zip that keeps AERA (or uses
  one you made with *Keep my custom recovery*), copies it to the phone's internal storage
  (`/sdcard/OPxFlasher`, about 10 GB free needed) while Android runs, and checks its SHA-256 on
  the phone. Then the phone restarts into AERA and a yellow banner tells you what to tap:
  **Install > Internal storage > OPxFlasher > the zip > swipe**. The phone reads and writes
  everything itself; the USB cable only carried the copy, so a flaky port or Windows driver can't
  stop it half way. OPxFlasher reads the installer's result over USB, saves its log, deletes the
  zip from the phone and restarts it to Android.

The recovery's screen starts with the name in big letters, **OPxFlasher by Ox1d3x3** and what the zip is: phone, ROM version and region, Android,
security patch, what your phone keeps (recovery, boot logo, modem, fastboot files) and the OPxFlasher version that made
it. Then comes the version the phone runs now. Read it before the writing starts: every check comes first. Zips made
before 0.8.0-rc.11 have the old, short header.

Route B is for the **same variant** only (an update, or the same build again): a region change
needs data formatted, which a zip read from internal storage can't do, so that stays route A. It
needs the phone in Android at the start and AERA installed; if the phone comes back in the stock
recovery, OPxFlasher says so. The installer checks everything again on the phone before writing
(variant, not older than installed, every file's SHA-256). If it stops before writing, nothing
changed; if it fails part way, don't reboot: install the zip again in AERA (it's still on the
phone). A drop during the copy just copies again; a zip already on the phone with the right
SHA-256 isn't copied twice.

**Install AERA first** (button in the same box, or *Flash image > Install AERA recovery*). It's
recommended for both routes; skip it to keep the stock recovery and use route A.

Command line: `opx install-in-recovery ROM.zip [--hardware cn|global] [--no-reboot] [--keep-zip]`.

## Restore the whole ROM from a backup

A **Full firmware** backup is an offline copy of your phone's whole Android OS (never your
personal data). If the ROM breaks, put it back:

- **App:** Backup page → **Use a backup → Restore full ROM...** → choose the backup folder.
- **Command line:** `opx restore-rom <backup-folder>` (add `--dry-run` to only see the checks).

The backup is checked like any ROM (phone, variant, known bad firmware, anti-rollback,
sizes), then written from the bootloader: firmware and boot images of the slot that was
active at backup time, then `super` (system, vendor, my_region, ...), then vbmeta.
Identity partitions and your data are never written.

- Only restores to **the phone it came from** (serial must match).
- Going back to an **older build** than the one installed needs a data wipe.
- If the phone **can't boot**, put it in fastboot. OPxFlasher then can't read the phone's
  current firmware, so you confirm it hasn't installed an update since the backup
  (`--not-updated`). Restoring older firmware over a newer anti-rollback version can
  hard-brick a phone.

### Restore without a PC: recovery zip

OPxFlasher can turn a Full firmware backup into a zip you flash in recovery, for
[AERA Recovery](https://aera-recovery.com) (OnePlus 13: *dodge*) or for OrangeFox / TWRP:

- **App:** Backup page → **Use a backup → Make recovery zip...** → pick the recovery → choose the backup.
- **Command line:** `opx restore-zip <backup-folder> --out <folder> [--recovery aera|orangefox]`
  (`--compress` for a smaller file).
- Before anything is packed, every image is re-hashed against the SHA-256 recorded when the backup
  was taken; a backup that was damaged on disk since then is refused and no zip is made.

**OrangeFox / TWRP zip:** a normal flashable zip with its own installer. Before writing anything
it checks the phone's board, **serial number** and active slot match the backup, that no system
update is half-applied, and that the bootloader firmware (`xbl_config`, `abl`) hasn't changed
since the backup, so an older backup can't trip anti-rollback. Then it verifies every file in the
zip, writes the firmware images to the current slot and the whole backed-up `super` partition, and
reads it all back. If a check fails, nothing is written.

**AERA zip:** uses the standard image-zip layout AERA installs natively: `android-info.txt`
(phone board), the backup's firmware and boot images, one image per partition inside
`super` (system, vendor, my_region, ...) and `super_empty.img`. AERA refuses it on another
phone model, checks every image, rebuilds only the current slot inside `super`, and compares
anti-rollback with the phone before writing.

**It's only for the phone the backup came from.** AERA can't check the serial number, so the
zip's name includes it. Identity partitions and your data are never in the zip.

## Region conversion and signal restore

Converting a phone to another region (for example a Chinese OnePlus 13 to an
Indian OxygenOS build) usually breaks mobile signal, because the new firmware's
region files don't match the phone's modem setup. OxygenOS updates can break it
again later by replacing those files.

**Conversion mode.** When the ROM is for a different region/variant of the same
device, OPxFlasher:

- requires a data wipe (the phone wouldn't boot with the old data),
- flashes the new firmware, then writes the phone's **own** `oplusstanvbk`
  (both slots), and `my_region` when the new ROM's vbmeta doesn't check it, back
  **from your backup**, so the modem keeps the setup that works with your SIM.

Some phones use a different device codename in each region (OnePlus 13: `OP5D0DL1` China,
`OP5D55L1` EU / India). Those listed in the phone's profile count as the same phone, so a Global ROM on
a Chinese OnePlus 13 reaches this conversion mode. After converting, the phone reports its new model
(e.g. CPH2653); your backup from before still counts as this phone's, because the serial number
matches. Step by step: **[Convert to Global](CONVERT_TO_GLOBAL.md)**.

**Signal restore on its own** (no ROM), for after an update took the signal away:
the *Signal / region* page or `opx region restore`. Restore `oplusstanvbk` first; restore
`my_region` only from a backup of the build that's installed now, because the installed vbmeta may
check it at boot.

Rules that always apply:

- Only region files (`oplusstanvbk`, `my_region`, `odm`) can be restored. Identity
  partitions (`persist`, `modemst*`, `fsg`, `ocdt` ...) never are.
- The backup must be from this same phone, and **every image is re-hashed against
  its manifest before anything is written**. One mismatch and nothing is touched.
- `my_region` lives inside `super`, so restoring it needs fastbootd (which is refused
  on firmware known to break it).
- A file can't come from both the ROM and your backup in the same run.

## Root assistant

Patching is done by your root app on the phone (Magisk, KernelSU or APatch), as
those projects recommend. OPxFlasher handles the error-prone parts around it:

1. **Stock image that matches the running build.** It's taken from a full OTA
   whose build fingerprint must equal the phone's, or from a Full backup made on
   the same build. A mismatched `init_boot` is the classic bootloop, so anything
   else is refused. Magisk and KernelSU use `init_boot`; APatch uses `boot`.
2. **Sent to the phone** as `Download/opx_stock_<partition>.img` for you to patch.
3. **Found, pulled and checked**: a valid boot image, same header version as stock,
   and actually different from stock.
4. **Flashed to the current slot only**, behind the usual gates (verified backup,
   known-bad firmware block, typed `ROOT`). The image is re-hashed right before writing.
   **First root:** a phone without root can't be backed up yet, so tick *Flash without a backup*
   (*I agree with the risk*; CLI: type `ROOT NO BACKUP`). Only init_boot / boot of the current slot is written, and the stock
   image from step 1 stays ready for *Restore stock image*. Make your Critical and Full backups
   right after.
5. **Unroot** writes the stock image back the same way (typed `UNROOT`).

After an OTA, run the same steps with the new build's full OTA. When OPxFlasher itself wrote the
update, it says root is off and fills in that ROM as the stock image.

### Re-root after an update

An update writes the ROM's own `boot` / `init_boot`, so root is off afterwards. Save your own image
once (Root page → *Re-root after an update*, or `opx root save <file>`):

- **Your custom kernel's `boot.img`** (KernelSU or SukiSU built in, GKI). Its KMI (for example
  `android15-6.6`) is read from the kernel inside it. Re-root asks the phone for the kernel it runs
  now (`uname -r`) and refuses a kernel of another KMI, whose modules wouldn't load with the new ROM.
- **A patched `init_boot`** (`--partition init_boot`). It only fits the build it was patched on,
  so after an update it's refused and you patch the new build with your root app instead (steps 1-4).

After each update, start the phone, then **Re-root now** (`opx root reroot --backup <folder>`, typed
`REROOT`). It writes the saved image to the current slot only, behind the same gates as a root
flash, and checks its hash right before writing. Ported from LibreFastbootFirmwareFlasher's KMI
reader (GPL-3.0).

## Unlock the bootloader

**Phone → Unlock bootloader...** (or `opx unlock`) unlocks with the phone maker's own command
(`fastboot flashing unlock`, or `fastboot oem unlock` on older OnePlus bootloaders); the phone
then asks you to confirm on its own screen. **Unlocking erases everything on the phone.**

1. Before you start: back up your photos and files, and turn on **OEM unlocking** and **USB
   debugging** in Developer options (Settings → About phone: tap the build number 7 times).
2. Read the warnings (security, warranty, data wipe, no liability): the button stays off for 30
   seconds, then answer a small sum and tick *I understand the risks of my action*. A last
   **Are you sure?** defaults to No.
3. OPxFlasher checks the phone: already unlocked → nothing to do; OEM unlocking off → it stops and
   says how to turn it on.
4. It reboots to the bootloader (never fastbootd, and not on firmware where that reboot is known to
   brick), checks `unlocked` again, and sends the unlock command.
5. On the phone, choose **UNLOCK THE BOOTLOADER** with the volume keys and press power. The phone
   erases itself and restarts; set it up again and turn USB debugging back on.

OPPO and realme phones usually also need the maker's Deep Testing approval before the bootloader
accepts the command.

## Reboot and flash one image

**Reboot buttons** (Phone page) and `opx reboot system|bootloader|fastbootd|recovery`
work from Android, recovery, the bootloader or fastbootd. On firmware known to brick on
those reboots (ColorOS 17 CN: fastbootd and the bootloader) the buttons are disabled with
the reason. From the bootloader OPxFlasher can't see the build, so Fastbootd asks first.

**Flash image** page and `opx flash-image <partition> <file.img> --backup <folder>`
flash a single image, such as a recovery, a (patched) boot or init_boot, vendor_boot,
dtbo or vbmeta, to the current slot, the other slot or both.
It refuses partitions holding the phone's identity or your data, partitions inside
`super` (use a full ROM flash), files of the wrong type (e.g. a vbmeta into boot), images
bigger than the partition, firmware with a broken bootloader, and the **bootloader chain**
(`abl`, `xbl`, `xbl_config`, `tz`, `hyp`, ...): one from another build can trip Qualcomm
anti-rollback, and a phone that can't start its bootloader can't be fixed with fastboot, so
those are only written as part of a full ROM after the ROM check. `--disable-verity`
(vbmeta only) flashes with verity and verification off. A Critical or Full backup of this
phone is required, the image is re-hashed right before writing, and you confirm by typing
FLASH. If the phone is already in fastboot, the backup tells OPxFlasher which phone it is.

**Without a backup** (e.g. installing a custom recovery on a phone that isn't rooted yet):
tick *Flash without a backup: I agree with the risk* (CLI: `--no-backup`, type `NO BACKUP`).
Everything above is still refused (identity partitions, `super`, the bootloader chain, wrong
types, firmware with a broken bootloader); only the backup isn't required. The phone can
already be in fastboot: OPxFlasher knows it by its serial number. A full ROM flash works the same
way (see ROM check).

**Presets:** the tiles at the top fill in the partition and slot; you only choose the file, then
**Check** and **Flash** as usual.

| Preset | Partition | Slot |
|---|---|---|
| Patched init_boot | `init_boot` | current |
| Custom kernel | `boot` | current |
| Recovery image | `recovery` | both |
| vbmeta, checks off | `vbmeta`, verity and verification disabled | current |
| vendor_boot / dtbo | the same name | current |
| Boot logo | `splash`, your own start-up picture | both |
| Signal file | `oplusstanvbk`, only from a backup of this same phone | both |

Images the phone's bootloader doesn't take (on the OnePlus 13: anything but the boot images, `recovery`, `dtbo`,
`modem` and `vbmeta`) are written from fastbootd instead; OPxFlasher picks the way by itself.

A file whose name says what it is (`init_boot_a.img`, `magisk_patched-30100.img`) sets the partition too.

### Install AERA (custom recovery)

On the OnePlus 13, AERA gave the cleanest flashes: its fastbootd never dropped the USB link, and
it installs OPxFlasher recovery zips. **Flash image > Install AERA recovery...**:

1. Open AERA's official download page from the link in the window
   ([OnePlus 13 / dodge](https://aera-recovery.com/devices/dodge)) and download the zip there.
   OPxFlasher never downloads or ships AERA itself.
2. Choose the zip you downloaded (or the recovery `.img` inside it). OPxFlasher finds the
   recovery image in the zip by what it is, not by its name, and stops if it can't tell which one.
3. Paste the SHA-256 from the page (*Verify SHA-256 checksum*): a file that doesn't match can't
   be used.
4. **Use this recovery** fills in the page: `recovery`, both slots. Check and Flash as usual; the
   bootloader writes it, no fastbootd needed.

Command line: `opx flash-image recovery AERA.zip --slot both --expect-sha256 <hash> --backup <folder>`.

### Fix bootloader fastboot (China hardware, ColorOS 17)

ColorOS / OxygenOS 17's own `abl` and `engineering_cdt` break the bootloader's fastboot mode on
China hardware (PJZ110, also after a conversion to Global): `fastboot` never shows up, while
Android and fastbootd still work. Writing Android 16's two images back fixes it. This is the
community fix from yashaswee-exe's AndroidGuides wiki ("Fixing bootloader on ColorOS17"), with
checks. **Flash image > Fix bootloader fastboot...** (CLI: `opx fixboot`):

- **Only for the OnePlus 13.** The 13T is reported to have the same problem, but no images are
  confirmed for it, and the OnePlus 13's `abl` on a 13T could leave it dead: OPxFlasher refuses.
- **Only for China hardware.** A converted phone reports a Global model, so OPxFlasher can't tell
  from the model: it warns, and uses the hardware set for the phone. Factory-Global phones don't
  need it.
- **Images:** from the last Android 16 build only: **PJZ110_16.0.10.501(CN01)**, or the last
  Global one, **16.0.10.600(EX01)**. Owners found that earlier 16 builds' images don't bring
  fastboot back. They come from:
  - the official server: OPxFlasher finds PJZ110_16.0.10.501 in the catalog (else 16.0.10.600
    for your model) and reads only `abl` and `engineering_cdt` out of the package (a few MB,
    not 9 GB);
  - your OPxFlasher backup taken on that build (`--backup`);
  - that build's ROM (`--rom`);
  - or `abl.img` / `engineering_cdt.img` files you downloaded yourself (`--abl`,
    `--engineering-cdt`), for example a build's single images from the OTA catalog at
    roms.danielspringer.at: their build isn't known, so you confirm they're from 16.0.10.501 /
    16.0.10.600 (`--android16`).
  `abl` must be a signed bootloader image and both must fit their partitions.
- **Two ways to write** (`--via`):
  - **fastbootd from the PC** (default): `adb reboot fastboot`, then both slots are written.
    Needs an unlocked bootloader, no root.
  - **root over adb** (KernelSU / Magisk, allow root for Shell): the phone's current `abl` /
    `engineering_cdt` (both slots) are saved to `OPxFlasher-backups/fixboot-<date>` first, then
    each slot is written with `dd` and read back. It also needs an unlocked bootloader. Root doesn't
    prove that: exploits such as GhostLock (CVE-2026-43499) give temporary root to locked phones. If
    the phone hides its state too well to be sure, use the fastbootd way, which asks the phone.
- Both slots, the inactive one first, so falling back to the other slot doesn't break fastboot
  again. Nothing else is written. Afterwards the phone restarts to the bootloader, and OPxFlasher
  checks that fastboot answers.
- **Relocking:** OPxFlasher doesn't relock. If you relock by hand, the phone must be completely
  stock first (no root, custom kernel or recovery, stock vbmeta): relocking with anything
  modified bricks it.

#### Lock check: is anything custom left?

**Phone → Lock check...** (or `opx lock-check <official ROM>`) compares the phone with the official full OTA of
exactly the build it runs. It only reads: **OPxFlasher doesn't lock the bootloader, and it never says that locking is
safe.** You lock at your own risk.

| Result | What it means |
|---|---|
| **Not ready** | Something is custom, and it's named: root, a custom kernel or recovery, partitions that differ, or firmware made for other hardware (cross-flashed). |
| **Can't tell** | Nothing custom was seen, but part of it can't be proved. |
| **Nothing custom found** | Every image of the ROM is accounted for, and nothing else was seen. Still not a promise. |

- **Rooted phone:** every partition of the active slot is read and compared (SHA-256). Root itself is custom, so a
  rooted phone is always *Not ready*: use the list to see what has to go back to stock.
- **Phone without root:** Android lets nobody read the partitions. The proof is then OPxFlasher's own record of a
  complete flash of that ROM from the PC (Flash ROM → **Full stock**), with nothing written over it by OPxFlasher
  since. What other tools or the phone's updater did, it can't know. Installing in a recovery, or the fastboot fix for
  China hardware, clears the record.
- The ROM file has to be the maker's own package too: before *Nothing custom found* its MD5 is looked up in the OTA
  catalog (needs internet).
- A matching `vbmeta` digest is mentioned but doesn't count: on an unlocked phone it stays the same with a patched
  `init_boot`.
- Only the active slot is looked at. Keep **OEM unlocking** switched on, so the phone can be unlocked again.

#### Relocking China hardware on ColorOS 17 (community report)

> **Not tested by OPxFlasher, and not supported. You relock at your own risk: OPxFlasher and its
> authors aren't responsible for any damage.** This section only passes on one community
> member's report.

What was reported (OnePlus 13 / 13R / 13S / 13T Telegram group, December 2026):

- Phone: OnePlus 13 China hardware on ColorOS **17.0.1.202 (CN)**, otherwise completely stock.
- For the fastboot fix, only **`abl_a` from CN 16.0.10.501** was flashed. The ColorOS 17
  `engineering_cdt` was kept.
- The bootloader was then relocked. The phone booted normally, Verified Boot showed green, and it
  passed strong integrity.
- An older `abl` *and* an older `engineering_cdt` together, relocked, was **not** tested.

What this is good for: relocking a phone you're about to sell or hand on, so it's back to a locked,
stock state.

What it isn't: a way to keep fastboot working long term. The next official update writes its
own ColorOS 17 `abl` again, and fastboot breaks again. With the bootloader locked, you'd then
need to unlock (which erases the phone) before fixing it again.

Before relocking, everything must be stock: no root, custom kernel or custom recovery, and the
ROM's own `vbmeta`. Relocking with anything modified bricks the phone.

## Official ROMs

OPxFlasher can find and download official OTA packages for your phone, using the
public [OTA catalog by Daniel Springer](https://roms.danielspringer.at) (thank you!).
Packages come straight from OPPO / OnePlus servers; OPxFlasher checks the size and MD5
(when the catalog has them) and that it's a real zip, then runs the usual ROM check.

How the download works:

- **The way the phone's updater asks.** OPPO's servers refuse downloads from anything
  that isn't the system updater, so OPxFlasher sends the updater's identity (a `Dalvik`
  User-Agent with your phone's model and Android version, and the updater's `userId`)
  and follows the server's redirect to the package. No browser and no extra downloader
  needed.
- **Fast and resumable.** Big packages download over 4 connections at once. A dropped
  connection is retried, and an expired download link (they last about an hour) is renewed
  automatically. **Pause** keeps what's there (`<name>.zip.part`), and **Resume** carries on from
  there, also after closing the app: unfinished downloads are listed again, paused, at the next start.
  A package that's already in the folder is checked (MD5), not downloaded again.
  **Cancel** stops at once and deletes the unfinished file in the background, and shows both: *Cancelling*, then
  *Cleaning up* with how far it is. If you close the app meanwhile, it finishes that at the next start.
- **In the background.** The button at the **top right** shows how far it is and the time left; click it
  (or press Ctrl+J) for the speed, Pause, Cancel and that download's log. Go on using OPxFlasher
  meanwhile, also for a backup or a flash. More than one download? They run one after the other.
  When it's done the button says **Ready**: **Use this ROM** checks it against your phone. Nothing is
  chosen or flashed by itself.
- **Checked.** The MD5 comes from the catalog, or from the server when the catalog has none.
  A package that fails the MD5 or isn't a complete zip is deleted.
- **Logged.** Every step goes into the app's log, so **Export log...** shows what happened.

**If the catalog goes away.** **ROMs → ROM catalog → Save ROM catalog snapshot...** keeps the whole list (every
phone, region and build with its official link, size and MD5) in one JSON file; save one now and
then. When the catalog can't be reached, OPxFlasher tries the mirror at `ota.ox1de.xyz`, then any
mirrors you added (**ROMs → ROM catalog → ROM catalog mirrors...**: add, test or remove a server that speaks the
same API, e.g. your own copy of opx-ota-mirror), then the last list it downloaded, then your snapshot (**ROMs → ROM catalog → Use a ROM catalog snapshot...** picks a
different one). Downloads always come straight from OPPO / OnePlus servers; the snapshot only
holds the links. Command line: `opx ota snapshot --out <folder>`, `opx ota mirrors --add <host>`.

- **App:** ROMs page → **Official ROMs...** (or the ROMs menu). With the phone connected it lists that
  phone's ROMs with its own region already picked; without a phone, type the model number. The
  newest is on top and each region is kept together: pick one region above the list, or click a
  column heading to sort by it. The last column says what's latest, downloaded or on its way. Other
  variants are marked and ask before downloading, because flashing them changes the region and
  needs a data wipe. **Save to** is remembered.
  - **Download only** saves the full OTA zip (MD5 checked). The file is
    OPPO's package name followed by the OS version, so you can see which build it is, e.g.
    `PJZ110_11.F.07_2070_202610080010-17-0-1-202.zip` for PJZ110_17.0.1.202(CN01).
  - **Download and convert** also makes the full ROM you tick under *Build it for*:
    **OPxFlasher (image folder)** is ticked by default; tick **OrangeFox / AERA (recovery zip)**
    to get a recovery zip as well. If converting fails or is stopped, the download is kept.
    Untick the image folder to get only the recovery zip; tick **Keep my custom recovery** so the
    zip leaves AERA / OrangeFox on the phone (its name gets `-keeprec`). For an Android 17 OnePlus 13 or 13T ROM
    the zip depends on the phone's hardware, so the page asks: **China hardware** (PJZ110, PKX110,
    also when converted) leaves out the ROM's `abl` and `engineering_cdt`, so the phone keeps its
    own and fastboot keeps working (the zip's name ends in `-cnhw`). The choice is filled in from
    the hardware set for the connected phone. Flash it in AERA / OrangeFox or with OPxFlasher, and
    don't take updates from the phone's own updater on China hardware: it writes the ROM's `abl` /
    `engineering_cdt`.
- **Command line:**
  ```sh
  opx ota list                      # ROMs for the connected phone
  opx ota list --model PJZ110       # or any model number
  opx ota download --id <id> --out ~/Downloads
  ```

Catalog answers are cached, and OPxFlasher only asks the catalog when you open it.

## Activity: jobs in the background

Downloading, building and verifying a ROM run in the background. The **Activity** button at the top right of the
window shows how far the job is; click it (or press Ctrl+J) for every job, with its own log.

- **Go on working:** back up, flash or browse meanwhile. One download runs at a time, and next to it one build or
  check; the others wait their turn.
- **Your files are safe:** *Replace* deletes an earlier build before making it again, so it waits while the phone is
  in use, or while a stopped flash still has to be resumed from that folder. And a flash doesn't start from a folder
  that's being rebuilt.
- **Notifications:** when OPxFlasher isn't the window you're in, a desktop notification says that a download, build,
  check, backup or flash is done or has stopped, or that a flash needs you (plug the cable in again, press Install).
  Turn it off in **Tools → Notify me when a job is done**.
- **Quitting** asks while a job runs. While the phone is being written OPxFlasher doesn't close: that could leave
  the phone unable to start.

## Convert to a full ROM

**ROMs → Build a full ROM...** (or `opx rom convert`) turns a ROM into a package you can
install from a custom recovery, keeping your data:

- **Input:** a full OTA zip (for example one from Official ROMs), a `payload.bin`, a folder of
  images, a fastboot flasher-kit zip, or an image set with `super.img` (also sparse or split into
  pieces). Incremental OTAs can't be converted: they only hold the changes between two builds.
- **First it tells you what the ROM is:** type, phone and model, build, Android version, security
  patch, how many images (firmware vs. inside super), anything a full ROM normally has that's
  missing, and which partitions are never written (identity and personal data are always left out).
- **Names show the OS version and end with the region** (CN, IN, EU, NA, GLO ...), from the phone
  model, e.g. `PJZ110_11.F.07_2070_202610080010-17-0-1-202-fullrom-CN.zip` or
  `CPH2649_11.H.05_3050_202610210133-17-0-0-102-fullrom-IN`. The version comes from the package's name
  or its metadata; when the version or the region can't be told for sure, it's left off rather than
  guessed.
- **Already converted?** If the output is already in that folder, OPxFlasher asks: **Verify and
  use** it (fully verified first, never reused if damaged) or **Replace** it. *Download and
  convert* verifies and reuses it automatically.
- **What to make:** the **OPxFlasher image folder** is ticked by default; tick the **recovery zip**
  too if you want to install from OrangeFox / TWRP / AERA (`--folder` / `--no-zip` on the command
  line).
- **Recovery zip** (`<name>-fullrom-<REGION>.zip`) for **OrangeFox, TWRP and AERA**. Copy it to the phone and
  flash it. Before writing anything the installer checks:
  - it's the phone the ROM is for (its device codename; the chip platform name, shared by many
    phones, never counts), and the **same variant**: a normal zip never changes region, which needs
    a data wipe (a **convert ready** zip does, see below). The installed model and build are read from `my_manifest`, `odm`, `vendor`,
    `product`, `system_ext` and `system`,
  - the ROM is **not older than the installed Android** (the newest build date of the installed
    partitions; reinstalling the exact installed build is fine): installing older software can blow
    the OnePlus 13 / 13T / 15 anti-rollback fuse,
  - no system update is half-applied,
  - every partition exists and is big enough, and `lptools` is available (for system, vendor, odm...),
  - **every file in the zip** matches its SHA-256.

  **Your network files stay yours:** `oplusstanvbk` (and `my_region` when the ROM's vbmeta doesn't
  check it at boot) isn't in the zip, so the phone keeps its own copy, exactly as when flashing from
  the PC. The image folder still contains them for OPxFlasher to decide.

  **Keep my custom recovery** (`--keep-recovery`): the ROM's recovery is left out of the zip
  (`...-keeprec.zip`), so AERA / OrangeFox stays installed. The Flash window (More options) has the same option
  when flashing from the PC.

  **Keep my boot logo** (`--keep-logo`): for a phone with its own start-up picture. The ROM's `splash` is left
  out (`...-keeplogo.zip`), so yours stays in both slots. The same box is in Official ROMs and in the flash window
  (also for route B), and once ticked it stays ticked for your next ROM. *Full stock* unticks it for that flash.
  An update installed by the phone's own updater still writes its own logo. With a custom logo, keep the
  bootloader unlocked.

  **Convert ready** (`--ready-for <backup>`): for changing region (e.g. China → Global) with one
  flash in recovery. The zip (`...-ready-<model>.zip`) carries **this phone's own** `oplusstanvbk` /
  `my_region` from your Network essentials or Critical backup (checked against the backup's
  SHA-256; ones the new ROM's vbmeta checks at boot come from the ROM). It **only installs on the
  phone the backup was made on** (serial number). In recovery it asks twice, with the volume keys
  (**Vol+ = yes, Vol- = no; no answer in 30 seconds = no**):
  1. when the model changes (e.g. PJZ110 → CPH2653): flash this ROM, at your own risk? No writes
     nothing;
  2. after the ROM is written: flash your own network files from the backup? No keeps the
     ones the phone has (restore yours later from Signal / region if needed).

  Then it **formats data** with the recovery's `twrp` command. If formatting fails it says so:
  format data yourself before rebooting. A convert ready zip is made on its own, never shared: it
  holds your phone's files. **Any earlier OPxFlasher zip** (`...-fullrom-*.zip`) can be made convert
  ready: open it in Convert and tick Convert ready.

  Then it writes the current slot (firmware, boot images, the logical partitions resized inside
  super, `vbmeta` last) and reads everything back. Images over 1 GiB are stored in parts, because
  some recoveries can't unzip bigger files.
- **Image folder** (`<name>-fullrom-<REGION>/`): plain images plus `opxflasher-rom.json`, for fastboot or
  OPxFlasher. **Use this ROM** loads the result, so OPxFlasher checks it against your phone
  before flashing, with all the usual safety checks.
- A ROM that doesn't say which phone it's for, or how new it is (some image kits), only gets an
  image folder: a recovery couldn't check it safely. Image kits often only carry the chip platform's
  build (for example `qti/canoe/canoe`), which many phones share, so that never counts as the phone.

AERA's own "image zip" format isn't used for converted ROMs, because it can't check for a
downgrade. AERA installs the recovery zip like any flashable zip.

## Phone won't start?

**Phone won't start?** (Phone page, or `opx rescue`) looks at what's connected and works out
the phone's state: fastboot, fastbootd, recovery, Android stuck while starting, ADB not
allowed, Qualcomm 9008 (EDL), or nothing at all. It then lists what to try, in order, each
with a button: restart, recovery, restore the full ROM from your backup, make a recovery zip,
download the official ROM, save logs, USB check.

**9008 (EDL) identify** (`opx edl-info`): a phone stuck in 9008 is only running the chip's
emergency loader. OPxFlasher can read its chip serial, hardware ID, OEM key hash and boot ROM
version over Qualcomm's Sahara protocol. That's read-only: no loader is sent and nothing is
written. EDL *flashing* isn't included. On OnePlus / OPPO it needs OnePlus's signed loader
and their authorisation, which only authorised service centres have. Windows needs the
"Qualcomm HS-USB QDLoader 9008" driver for this; on Linux add yourself to the `dialout` group.

## Apps (debloat)

The **Apps** page (or `opx apps`) removes system apps you don't use, **for your user only**:
nothing on the system partition changes, **Restore** puts an app back at any time, and a
factory reset brings everything back. No root needed. When ColorOS refuses to uninstall one of
its system apps, OPxFlasher disables it instead, and suspends it if that's refused too (the same
chain as OP Debloater); Restore undoes all three. Apps Android can't run without
(System UI, Settings, the phone app, the package installer, ...) are locked, and a device
profile can lock more (`keep_apps`: exact names, `prefix*` or `*contains*`). On OPPO / OnePlus /
realme phones that includes the ColorOS core services (athena, battery, security, cosa, smart
engine, scene service ...), Play services, WebView, overlays and root managers, and everything on OP Debloater's list of
protected apps, for other brands too.

**Built-in lists** come from [OP Debloater](https://github.com/ox1d3x3/op-debloat) and fit the system on the phone: one set
for **ColorOS (China)**, one for **OxygenOS / ColorOS (Global, EU, India, NA)**. A phone converted to Global gets the Global
ones; the other set is in a menu below. Opening a list removes nothing: you see each app, what it is and what happens on
this phone, tick what should go, and press **Remove**. Apps some people need are in the list but not ticked.

| List | What it removes |
|---|---|
| Minimal | Ads, telemetry and partner stubs. Safe for everyone. |
| Recommended | Minimal plus common bloat: stores and promotions, feeds, extras few people use. |
| Aggressive | Recommended plus apps some people use. Look through it first. |
| Breeno / AI, AI | The assistants and AI features. |
| CN Ecosystem | China: HeyTap / OPPO accounts, cloud, wallet and other services. |
| China apps, CN Preloads | Douyin, Weibo, Baidu and other Chinese apps some ROMs come with. |
| Google Extras | Optional Google apps (Meet, YouTube Music, TV, One, Gemini ...). Play services stay. |

- The **What it is** column says what an app does, for every app one of the lists knows. The search looks in there too.
- Remove or restore selected apps; **Restore all I removed** undoes everything OPxFlasher removed on this phone.
- **Built-in lists** menu, or share lists: **Save my list...** writes what you removed (one package per line); **Remove from list...** applies someone else's list, skipping anything locked or not on your phone.
- Command line: `opx apps list [--removed] [--search X]`, `opx apps remove <pkg>... | --from list.txt | --list rec`
  (`opx apps lists` shows the built-in ones; `--careful` adds the apps some people need),
  `opx apps restore <pkg>... | --all`, `opx apps export list.txt`.
- **Restore last run** puts back everything the last debloat run removed (every run is recorded).

### Debloat with an AI

1. **Export for AI...** saves every app on the phone (package, where it lives: system / product /
   my_* = part of the ROM, data = installed by you; its state; whether it's protected) as JSON. No
   serial number, accounts or personal data. A prompt is saved next to it and copied to the
   clipboard.
2. Paste the prompt into any AI chat and attach the JSON. It answers with a list: each app with a
   level (*safe*, *recommended*, *aggressive*, *keep*) and why. Save the answer as a `.json` file
   (pasting with the ```` ``` ```` fences is fine).
3. **Import recommendations...** matches it against the phone: safe and recommended apps are ticked,
   aggressive ones are shown unticked, and protected apps are never removed whatever the list says.
   Tick or untick, press **Remove**: one run, reversible with **Restore last run**. A plain text
   list (one package per line) works too.

### OP Debloater (rooted phones)

[OP Debloater](https://github.com/ox1d3x3/op-debloat) is a root module (SukiSU / KernelSU / Magisk /
APatch) that removes apps systemlessly with its own undo, keeps APK backups of user apps, re-applies
after OTAs and has a boot-loop guard. OPxFlasher speaks its list format:

- In **Import recommendations**, **Send to OP Debloater...** copies the ticked apps to the phone
  (`/sdcard/debloater/import/op-debloat_<model>_<label>_<time>.json`, and as a custom profile in
  `/sdcard/debloater/profiles/`). No root needed for that. With the module installed and root, it
  offers to apply them right away with the module's own engine
  (`/data/adb/modules/debloater_systemless_x1/bin/debloater`, so it works on KernelSU / SukiSU
  without a mount metamodule too). Afterwards it shows, per app, what the module did (removed,
  disabled when ColorOS refused the uninstall, skipped because the module protects it, or failed).
  Undo from the module's WebUI or `su -c 'sh /data/adb/modules/debloater_systemless_x1/bin/debloater undo'`.
- **Save my list...** can save in the module's format (choose `OP Debloater (*.json)`): a JSON +
  `.list` pair the module imports.
- OPxFlasher imports the module's exports too (**Import recommendations**).

### Let an AI do it

Connect your AI once. From then on, plug in the phone (USB debugging on) and say **"Debloat my phone"**.
It works with cloud and local models, in every program that speaks MCP. The program has to run on the PC
the phone is plugged into.

**Apps > Let an AI do it...** lists the programs OPxFlasher knows and connects them:

| Program | How | Who asks you before apps are removed |
|---|---|---|
| Claude Desktop | one click | Claude |
| Codex, ChatGPT desktop app | one click | Codex |
| LM Studio | one click | OPxFlasher, in a window on this PC with the list of apps |
| Cursor | one click | Cursor |
| AnythingLLM | one click | OPxFlasher, in a window on this PC |
| Claude Code | paste a command | Claude Code |
| Hermes Agent | paste a command | OPxFlasher, through Hermes (in its chat, Telegram and Discord too) |
| OpenClaw | paste a command | OPxFlasher, in a window on this PC |
| Any other MCP program | **Copy config** | OPxFlasher |

Where a program can pass on a question (Codex, Claude Code and Hermes do), OPxFlasher's own question with the list
of apps appears there.

A settings file is only added to; the old one stays next to it as `.bak`. If you told a program to always
allow a tool, it won't ask you again.

**What the AI gets.** It doesn't have to know a single package name: OPxFlasher checks the phone and gives it
its own advice, from the built-in lists above. That's what can go, what each app does, what to be careful with
and what to ask you. It's short enough for small local models. Then:

1. It shows you the list and asks what you use. "Keep the wallet and the browser" is enough.
2. You say yes, and the program or OPxFlasher asks you once more.
3. The apps are removed, and OPxFlasher checks on the phone that they're gone.
4. "Bring back the reader" or "undo it" puts apps back.

**What it can't do**, whatever it's told: flash, wipe or reboot; remove a protected app; remove the keyboard,
home screen, phone or messages app you're using; or remove an app that runs as part of Android and that nobody
has checked. Apps installed from a store can be removed too, but to have those back you install them again; you're
told before.

**Tips for local models**

- Pick a model that can use tools, and give it at least 8,000 tokens of context (16,000 is better).
- In AnythingLLM, start the message with `@agent`.
- Hermes in WSL2: use the path as WSL sees it, `/mnt/c/...`, for OPxFlasher.exe.
- To let an agent work without OPxFlasher's question, take `--confirm` out of its OPxFlasher entry. Then nothing
  but the AI itself stands between a wrong idea and your apps.

**After updating OPxFlasher:** the file name has the version in it, so your AI still starts the old one. Open
**Let an AI do it...** and press **Update** (for Claude Code, Hermes and OpenClaw: remove the server there, then
paste the new command). OPxFlasher's log tells you when that's needed.

## Phone report

**Phone report** (on the left, or `opx report`) checks the whole phone in a few seconds: press **Check the phone**. It
needs the phone in Android with USB debugging on, works **with and without root**, and changes nothing.

| Part | What it shows |
|---|---|
| **Battery** | Health in percent, charge cycles, how much a full charge holds now and when new, charge, temperature, voltage and current, when it was made, whether the phone calls it genuine, deep discharges, time since the last full charge |
| **Temperatures** | CPU, GPU, skin, modem ... and whether Android is slowing the phone down because of heat |
| **Storage and memory** | How much of the storage chip's rated life is used, free storage, free memory |
| **Crashes and restarts** | Why it last restarted, whether Android itself crashed, how many apps crashed or stopped answering in the last days |
| **Hardware** | Chip, cores, screen, how many cameras and which sensors Android sees |
| **Region lock** | OPPO / OnePlus: the phone's hardware, whether the firmware checks the region, what the phone's settings say, and how to see the lock's own state (below) |
| **Network, software and security** | SIM, signal, modem, build, security patch and its age, bootloader, root, SELinux, encryption |

- **Colours:** green is normal, amber is worth a look, red needs attention. White is only information.
- **Battery health** comes from the battery's own meter when the phone gives it out, else from Android's health service,
  else from a full charge now compared with new. A value with **~** is Android's own estimate from your last charges. Below
  80% a phone runs clearly shorter than when it was new; below 70% think about a new battery.
- **Without root** some phones keep a few values back (a OnePlus 13 on 17.0.2.300 gives charge cycles and storage wear
  only with root, and battery health as an estimate). The report then says at the end which ones root would add. What a
  phone doesn't tell at all is left out, never guessed.
- **Save report...** makes a web page (or a text file) to keep, print or send; **Copy as text** is for a chat. There's no
  serial number, IMEI, phone number, Wi-Fi name or app name in it.
- **Region lock:** phones made for China can block calls with SIM cards of some countries, also after they were converted
  to Global. The state is in the modem and Android shows it only on its own page: type `*#*#3932433284#*#*` in the phone's
  dialer and look at **state**. **1** or **3**: locked. **0**, **2**, **4** or **5**: unlocked. **-1**: not active, but a SIM
  from a country on the list can switch it on. (After [koaaN's list](https://github.com/koaaN/oplus-region-unlock#state-values);
  owners on XDA describe -1.) OPxFlasher only shows this. It doesn't change the lock.
- It reads what the phone measures itself. It can't see a cracked glass, burn-in, or a dead speaker or button.

`opx report --save report.html` does the same from the command line (exit code 1 when something needs attention).

## Diagnostics

- **Save phone logs...** (`opx logs`): Android log, kernel log and the log of the last crash or
  unexpected reboot (`/sys/fs/pstore`), plus the phone's properties, in one zip for a bug report.
  Serial numbers, Wi-Fi names, e-mail and hardware addresses, phone, IMEI and SIM numbers are hidden.
  App names and what apps logged stay in: look through it before you post it in public. Kernel and
  crash logs need root.
- **Known problems:** after saving, and with **Read a logs zip...** (`opx logs --read <zip>`) for
  logs saved earlier, OPxFlasher looks for well-known messages and says what they usually mean:
  kernel panic, verified boot / dm-verity rejecting a partition, system partitions or `/data`
  that won't mount, zygote or system_server crash loops, an unfinished update, a modem crash,
  and the last restart reason. They're hints, not a diagnosis; `findings.txt` in the zip has
  the matching lines.
- **List partitions** (`opx partitions --all`, `--csv file`): every partition with its size, slot
  and role (running slot, other slot, inside super, phone identity, your data). Read-only, needs root.

## Everyday helpers

- **Connection light** (top of the sidebar): **green** *Connected* with the mode (Android,
  recovery, bootloader, fastbootd), **amber** *Waiting* (allow USB debugging on the phone, or it's
  offline), **red** *Disconnected* (no phone, or adb / fastboot missing). OPxFlasher checks every few
  seconds and refreshes the phone details by itself when you plug a phone in or unplug it. It pauses
  while a backup, flash or other job runs, or while a dialog is open.
- **Menus:** *File* (backups folder, verify a backup, export log, quit), *Phone* (refresh with F5,
  phone report, reboot to Android / bootloader / fastbootd / recovery, phone not showing up, phone won't start),
  *Tools* (download adb and fastboot, read a logs zip, appearance, language) and *Help* (user
  guide with F1, command-line reference, report a problem, check for updates, releases, About).
- **About** (*Help → About OPxFlasher*, or `opx about`): version and build, developer, project
  links, support links, licence and credits. **Copy details** copies the version and system details
  for a bug report.
- **Appearance** (*Tools → Appearance*): dark, light, or the same as the system.
- **Interface size** (*Tools → Interface size*): automatic fits the interface to the screen, so every page shows all of
  its options on a 1080p laptop, whatever Windows' own scaling is. Pick 80% to 150% if you like it smaller or bigger.
  The window opens as big as suits the screen the first time, and after that where you left it.
- **adb and fastboot:** built in to the portable .exe / AppImage (platform-tools 37.0.3) and set up for
  your user on the first start; a newer OPxFlasher brings them up to date. If a phone's bootloader refuses
  the new fastboot (nothing is written then), the flash carries on with the tested 35.0.2 by itself.
  *Tools → Replace platform-tools* changes to another release, and that choice is kept.
- **Tool check at start-up:** OPxFlasher looks for adb and fastboot every time it starts. If they're
  missing (the pipx install) it asks to download Google's official platform-tools (about 10 MB, saved for your user
  only). **Download** fetches them with a progress bar and then looks for your phone; **Decline**
  opens the app with a *Tools not downloaded* banner and a **Click here to download** link.
- **Phone page, live values:** battery, temperature (the battery's), network, free storage, free memory and how long
  the phone has been running. Only while it runs Android with USB debugging: a phone in the bootloader, fastbootd or
  a recovery is never asked. They're read without root when the phone connects, and again every 30 seconds while the
  page is in view. The Wi-Fi network's name, addresses, phone numbers and IMEIs are never read.
- **Phone page, details:** the system (OxygenOS / ColorOS) and its version, Android, build, security patch, kernel,
  modem, model and variant (e.g. *OnePlus 13 China (PJZ110)*), chip, active slot, bootloader locked/unlocked (*Not sure* when Android says locked but the phone is
  rooted: a module may hide the unlock, or the root is a temporary one on a locked phone), root access and this phone's
  **last backup** (or a reminder to make one before flashing).
- **Battery below 50%:** before a ROM is flashed (from the PC, in the recovery, or a full restore) the battery is read
  again, and OPxFlasher asks you to charge first: **Check again**, **Flash anyway** or **Cancel**. In fastboot or a
  recovery it can't be read, so check it yourself. `opx flash` asks the same way.
- **Terminal** (always open, in its own space: under the page, or next to it when the window is wide; drag its edge
  to resize, **Hide terminal** to close it, both remembered): every adb and fastboot command OPxFlasher runs, live
  with its output, and OPxFlasher's own messages in between. It opens by itself when a backup or flash starts;
  on a page that needs the room it gets smaller or folds to one line, and opens again on the next page. The windows that download, verify, build a ROM or fix the bootloader have one
  too. Long answers are cut after 40 lines, and a question repeated while waiting is shown once. **Log** next to
  it shows OPxFlasher's messages only.
- **Command Prompt** (on the left, below Diagnostics, or **Ctrl+T**): a terminal inside OPxFlasher to type any `adb` or
  `fastboot` command yourself, with nothing to install.
  - **Only `adb` and `fastboot` run**, started directly and never through Windows' own shell. Anything else (`dir`, `del`,
    `&&`, `|`, `>`) is "not recognised". `help`, `cls` and `cd` are its own.
  - `adb shell` opens the phone's shell with its own prompt; `su` works, `exit` leaves it. What you type there goes to the
    phone unchecked. Programs that draw the whole screen (`top`, `vi`) need the window below.
  - **Files:** drop one on the screen, or use **Insert file...**; or `cd` to the folder first.
  - **Up / Down**: earlier commands. **Ctrl+C** or **Stop**: stops the command (inside `adb shell`: what runs on the
    phone). A `fastboot` command that writes asks once more, because a stopped write leaves a partition half written.
  - `fastboot` commands that erase the phone, write a boot chain partition (`abl`, `xbl` ...) or a whole ROM ask you to type `yes`.
  - `fastboot` commands that lock the bootloader, or write or erase the partitions that make the phone itself (IMEI,
    calibration ...), are refused. **`adb` isn't checked:** with root, `adb shell` can change anything on the phone,
    those partitions included.
  - While OPxFlasher works with the phone (a backup, a flash) nothing runs here, and while your `fastboot` command runs the rest of the app
    waits.
  - What you type and what comes back **isn't in the exported log**: it can hold anything that's on your phone.
- **Tools > Open Command Prompt window** (**Open terminal window** on Linux and macOS): the system's own command window
  with the same `adb` and `fastboot` on its PATH, for that window only and not as administrator. **Nothing is checked
  there.** It won't open while OPxFlasher is writing to the phone; don't use one that's open already then.
- **Export log...** (next to the terminal): saves the log, the terminal, app/OS versions, phone details and the
  last flash journals and the last phone report as a zip for a GitHub issue. `debloat-history.txt` in it says which
  apps were removed or put back on this phone, when and by whom (the Apps page, the command line, or which AI), and
  what failed. Serial numbers, Wi-Fi names, addresses, your user name in folder paths and the names of apps you
  installed yourself and removed with OPxFlasher are hidden.
- **Check for updates:** asks GitHub for newer releases (including release candidates) only
  when you click it. OPxFlasher sends nothing on its own.
- **Phone not showing up?** (Phone page, or `opx usb-check`): on Windows it finds a
  OnePlus / OPPO phone with a missing or broken USB driver, tells you whether it's the adb or the
  fastboot driver, and explains two fixes: Windows Update's optional driver updates (which often
  include the Android driver), or the Google USB driver (**Get the driver** opens Google's official
  page) applied in Device Manager, step by step (**Copy steps** puts them on the clipboard). In
  **fastbootd**, OnePlus / OPPO phones show up in Windows as **`ossi`**: pick *Android Bootloader
  Interface* for it in Device Manager (Update driver > Browse my computer > Let me pick > Android
  Device); if bootloader mode already worked, that driver is already installed. On Linux it checks your user may open the phone (udev rules /
  `plugdev`). It also spots a phone stuck in Qualcomm 9008 (EDL) mode. OPxFlasher never installs
  drivers, opens Windows settings or asks for administrator rights itself; only the driver install
  asks for approval.

## Anti-rollback you confirm

OPxFlasher can't always read the Qualcomm anti-rollback (ARB) version (no root, or a reader not yet
validated for the phone). It never goes down from one build to the next, so the ROM's version tells enough
when nothing is left to guess: the phone runs **Android right now**, the ROM is for the **same model** and the
**same hardware** (project number), and its version is the **same or newer**. Then the flash window shows both
versions and one click is enough.

In every other case (another region, a phone only in fastboot, a converted phone whose hardware the ROM doesn't
name, an unknown version, a full ROM backup you put back) the window has **Read the warning...**: a serious warning (a lower ARB bricks the phone; sometimes only an official OPPO / OnePlus service
centre can repair it), a minute of reading, a small sum, your agreement and a last "Are you sure?".

**Validate ROM / ARB** (ROM check row, and in that warning) helps you decide: with the phone running
Android it compares the ROM with the installed build. Same or newer: anti-rollback stays the same or
goes up. **Older: don't flash it** — it's refused then. The result is saved for
that phone and ROM, so it's shown later even with the phone in fastboot. In the CLI you type
`ARB CHECKED`.

## ROMs and Flash ROM

- **ROMs** page: get (Official ROMs), verify and convert ROMs. Nothing touches the phone.
- **Flash ROM** page: choose the ROM (zip, image folder, or a folder of `.img` files you extracted
  yourself), **Check ROM**, **Flash**. The phone can be in Android, recovery, fastboot or fastbootd.
  - In Android, OPxFlasher reads which build is installed. In fastboot only (e.g. Android doesn't
    start) it knows the phone from the bootloader (OnePlus 13: `dodge`), and in the anti-rollback
    warning you type the installed build (Settings > About) to compare, or confirm it yourself.
    Not sure? Cancel and flash the newest official ROM for your phone: it can't be older.
  - A folder of loose `.img` files has no metadata saying which phone or build it's for: you
    confirm both in the same warning. Identity partitions, sizes and the boot chain are still checked.
  - **Network files backup** (Flash window, More options): pick your Network essentials backup to write
    your own `oplusstanvbk` / `my_region`, separately from the main backup.
