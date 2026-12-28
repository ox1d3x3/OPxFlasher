<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/wordmark-on-dark.svg">
    <img src="assets/brand/wordmark-on-light.svg" alt="OPxFlasher" width="420">
  </picture>
</h1>

<p align="center">
  <b>AIO tool for OnePlus / OPPO devices</b><br>
  Back up, check, flash, restore and rescue your phone, with checks that stop a bad flash before it starts.
</p>

<p align="center">
  <a href="https://github.com/ox1d3x3/OPxFlasher/releases"><img src="https://img.shields.io/github/v/release/ox1d3x3/OPxFlasher?include_prereleases&sort=semver&label=latest&color=D6322C" alt="Latest release"></a>
  <a href="https://github.com/ox1d3x3/OPxFlasher/releases"><img src="https://img.shields.io/github/downloads/ox1d3x3/OPxFlasher/total?label=downloads&color=2ea44f" alt="Downloads"></a>
  <a href="https://github.com/ox1d3x3/OPxFlasher/releases"><img src="https://img.shields.io/github/release-date-pre/ox1d3x3/OPxFlasher?label=released" alt="Release date"></a>
  <a href="https://github.com/ox1d3x3/OPxFlasher/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/ox1d3x3/OPxFlasher/ci.yml?branch=main&label=tests" alt="Tests"></a>
  <a href="https://github.com/ox1d3x3/OPxFlasher/actions/workflows/build.yml"><img src="https://img.shields.io/github/actions/workflow/status/ox1d3x3/OPxFlasher/build.yml?branch=main&label=build" alt="Build"></a>
  <br>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-1C1F26" alt="Platforms">
  <img src="https://img.shields.io/badge/python-3.10%2B-1C1F26" alt="Python 3.10+">
  <a href="#verify-your-download"><img src="https://img.shields.io/badge/builds-signed%20(Sigstore)-1C1F26" alt="Signed builds"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/ox1d3x3/OPxFlasher?color=1C1F26" alt="Licence"></a>
</p>

<p align="center">
  <a href="#download"><b>Download</b></a> ·
  <a href="docs/USER_GUIDE.md"><b>User guide</b></a> ·
  <a href="docs/CLI.md"><b>Command line</b></a> ·
  <a href="#supported-phones"><b>Supported phones</b></a> ·
  <a href="https://github.com/ox1d3x3/OPxFlasher/issues"><b>Report a problem</b></a>
</p>

<p align="center">
  <img src="assets/screenshots/phone.png" alt="OPxFlasher: the Phone page with a connected OnePlus 13" width="860">
</p>

---

## Why OPxFlasher

Flashing a OnePlus or OPPO phone usually means a folder of scripts, a ROM you hope is the
right one, and no way back if it isn't. OPxFlasher puts every step in one app, from backup
and ROM checks to flashing and recovery. Before anything is written, it checks that the
firmware fits **your** phone, and it recommends a verified backup to return to.

- **Fail closed.** If a check can't confirm something is safe, OPxFlasher stops and tells you why.
- **Your data stays yours.** `userdata`, its encryption metadata and the Google account lock are
  never backed up and never flashed. Identity partitions (IMEI, calibration) are never written.
- **Verified end to end.** Every image is hashed on the phone and on the PC, and re-checked right
  before it's written.
- **Nothing in the background.** No telemetry; the app only goes online when you ask it to.

## Features

| | |
|---|---|
| **Backup** | Network essentials, Critical (identity and calibration) or the whole OS. Hash-verified, with empty space stored as holes so Full backups stay small. |
| **ROMs** / **Flash ROM** | Get, verify and convert ROMs; then a dry run of any full OTA, `payload.bin` or image folder against the phone: device, variant, known-bad firmware, AVB and Qualcomm anti-rollback, partition sizes. |
| **Guarded flashing** | Flashes only when every check passes. A verified backup is recommended, not forced (choose *Go without a backup* without one). Each image goes where the phone takes it (OnePlus 13: boot images from the bootloader, firmware and system from fastbootd, both slots), a phone that doesn't answer is never guessed about, and a resumable journal survives interruptions. If the USB link drops (common on Windows in fastbootd), a banner asks you to replug the cable and the flash carries on. |
| **Check for update** | One button: the newest official build of your phone's own variant (newer only, never another region), downloaded, built with your saved settings and installed by OPxFlasher, so a China-hardware phone keeps its abl / engineering_cdt and AERA stays, which the phone's own updater would replace. The **Update** page leads through it: download, build, flash, first start, root back. |
| **Flash inside AERA** | Two routes: from the PC (fastboot), or **inside the custom recovery**: OPxFlasher copies a recovery zip to the phone, checks it there and restarts into AERA, where you press Install. The cable only carries the copy. Installing AERA itself is guided: official download page, your file, its SHA-256. |
| **China hardware on Android 17** | ColorOS / OxygenOS 17 breaks fastboot on Chinese OnePlus 13 hardware (PJZ110, also when converted to Global), and reportedly on the 13T (PKX110). OPxFlasher asks which hardware the phone is and, for China hardware, keeps its Android 16 `abl` and `engineering_cdt`, runs fastbootd from the phone's own recovery and writes the boot images last. Recovery zips do the same (`-cnhw.zip`). |
| **Keep my modem** | OnePlus 13 from 17.0.2.300 on: a developer reports a new region lock for China hardware in the modem (not active yet, not confirmed by others). OPxFlasher warns before the download and leaves your 17.0.1.202 modem in place, on every route. |
| **Anti-rollback fuse guard** | OnePlus 13 / 13T / 15 on ColorOS 16.0.3.501+: never flashes a build older than the one installed, because that blows a hardware fuse. When it can't read the numbers (no root, phone in fastboot), you decide behind a serious warning, and **Validate ROM / ARB** compares the ROM with the installed build. |
| **ROM detection & conversion** | Recognises full / incremental OTAs, payload.bin, image folders, flasher-kit zips, sparse and split images. Converts any full ROM into a **recovery zip** for OrangeFox / TWRP / AERA (checks phone, variant and downgrade before writing; keeps your data) or an image folder. |
| **Lock check** | For someone who wants to lock the bootloader again: compares the phone with the official ROM of its build and names what's custom, or what can't be proved. Read-only: OPxFlasher doesn't lock, and never says it's safe. |
| **Verify ROM** | Checks any ROM byte by byte against its own hashes (payload, full-ROM SHA-256 list, zip CRCs, vbmeta digests), that it's complete and the files are what their names say, and whether OPxFlasher or OrangeFox / AERA can install it, offering to convert when needed. |
| **Bootloader unlock** | Guided unlock with the maker's own command: warnings, a 30-second read, a sum and your agreement first; checks OEM unlocking and never reboots via fastbootd. Erases the phone. |
| **Full ROM restore** | Put a Full backup back from the PC, or make a recovery zip for **AERA** or **OrangeFox / TWRP**. |
| **Region & signal** | Convert regions and restore the phone's own signal files from its backup. |
| **Root assistant** | Magisk, KernelSU or APatch: matching stock image, patch on the phone, checked flash, unroot. |
| **Debloat, with AI if you like** | Remove apps for your user (reversible, no root), with [OP Debloater](https://github.com/ox1d3x3/op-debloat)'s lists for China and Global systems that say what every app is. Export the phone's apps for any AI, import its recommendations (safe / recommended / aggressive) and apply them in one run. Or connect **your own AI** once (Claude, Codex, LM Studio, AnythingLLM, Hermes, OpenClaw and other MCP programs, cloud or local) and say "Debloat my phone". Protected apps are never removed. |
| **One-click presets** | Flashing a ROM: *Update*, *Update, keep my recovery*, *Clean install*, *Full stock* or *Convert, keep my signal* set the options for you. Flash image: patched init_boot, custom kernel, recovery, vbmeta with checks off, vendor_boot, dtbo, boot logo and more fill in the partition and slot. Every check still runs. |
| **Live terminal** | Every adb and fastboot command and its output as it happens, in the main window, also for the ROM jobs that run in the background. It goes into the exported log too (serials hidden). |
| **Command Prompt** | A green-screen terminal inside the app (Ctrl+T) for any `adb` or `fastboot` command, `adb shell` with `su` included. Nothing else runs in it. `fastboot` commands that erase the phone ask first; those that lock the bootloader or write the phone's identity partitions are refused. |
| **Phone report** | Battery health and charge cycles, temperatures, storage wear, crashes, sensors, network and security on one page, with what needs attention on top. With or without root, read-only; save it as a web page. |
| **Keep what's yours** | Your custom recovery and your own boot logo (`splash`) can stay when you flash or build a ROM. |
| **Everyday tools** | Reboot buttons, single-image flashing, official ROM downloads in the background (download only, or download and build the full ROM; pause, resume and queue), logs with problem hints, partition explorer. |
| **Rescue** | *Phone won't start?* works out the phone's state (fastboot, recovery, boot loop, 9008 ...) and walks you through what to try. |

<p align="center">
  <img src="assets/screenshots/terminal.png" alt="Live terminal while flashing an image" width="49%">
  <img src="assets/screenshots/downloads.png" alt="Official ROMs: download in the background, progress at the top right" width="49%">
  <img src="assets/screenshots/flash-image.png" alt="Flash image page: presets that fill in the form" width="49%">
</p>
<p align="center"><sub>Screenshots taken with OPxFlasher's built-in phone simulator.</sub></p>

## Download

Get the newest build from the **[Releases page](https://github.com/ox1d3x3/OPxFlasher/releases)**.

| Platform | File | How to run |
|---|---|---|
| **Windows 10 / 11** (x64) | `OPxFlasher-<version>-windows-x64.exe` | Double-click. SmartScreen may warn because the file isn't code-signed: *More info → Run anyway*. |
| Windows, portable folder | `OPxFlasher-<version>-windows-x64.zip` | Unzip anywhere and run `OPxFlasher.exe` inside. Same app; use it if your antivirus objects to the single `.exe`. |
| **Linux** (x86-64) | `OPxFlasher-<version>-linux-x86_64.AppImage` | `chmod +x OPxFlasher-*.AppImage`, then run it. If FUSE is missing, install `libfuse2`. |
| **macOS** and any OS with Python | via [pipx](https://pipx.pypa.io) | `pipx install "opxflasher[gui,zstd] @ git+https://github.com/ox1d3x3/OPxFlasher"`, then `opxflasher`. |

The portable files are self-contained: no installer, no admin rights.
The `opx` command-line tool comes with the pipx install.

**adb and fastboot are built in** to the portable files: Google's platform-tools 37.0.3, set up for your
user on the first start. The fastboot of 35.0.2 comes along too: some bootloaders (seen on a OnePlus 13)
refuse the newer one before anything is written, and OPxFlasher then carries on with the older one by
itself. The pipx install has none: it offers to download them from Google (or `opx tools fetch`; on macOS
`brew install android-platform-tools`). A `platform-tools` folder next to the app is always used first.

### Verify your download

Every release file is signed by GitHub's build service ([Sigstore](https://www.sigstore.dev)).
With the [GitHub CLI](https://cli.github.com):

```sh
gh attestation verify OPxFlasher-<version>-windows-x64.exe --repo ox1d3x3/OPxFlasher
```

This confirms the file was built from this repository by its release workflow and hasn't been
changed since. Alternatively, compare its SHA-256 with `SHA256SUMS.txt` in the release
(Windows: `certutil -hashfile <file> SHA256`, Linux / macOS: `sha256sum <file>`).

## Quick start

1. **Start the app and prepare the phone.** On first start OPxFlasher checks for adb and
   fastboot and offers to download them. Turn on *USB debugging* (Developer options) and connect
   the phone. Backups and partition reads need root (Magisk, KernelSU or APatch) or a custom recovery.
2. **Back up first (recommended).** Open the app, choose **Critical** (or **Full firmware** for an
   offline copy of the whole OS) and press **Start backup**. Every image is verified. No root? You
   can still flash: tick *I agree with the risk*.
3. **Check the ROM.** On the **Flash ROM** page, pick an OTA zip (or **ROMs → Official ROMs...** to
   download one). Nothing is flashed; you see exactly what would be written where.
4. **Flash.** If every check passes, **Flash...** asks what it still needs to know, one question
   at a time, and the next one lights up. Data gets erased? Then you type `FLASH`. Each step is journaled: **Resume** carries on where an interrupted flash stopped.
   Use a USB port on the PC itself (rear / motherboard), not a front-panel port or hub.
5. **If something goes wrong,** press **Phone won't start?**. It tells you which state the
   phone is in and what to do next, including restoring from your backup.

The full walkthrough of every feature is in the **[user guide](docs/USER_GUIDE.md)**.

## FAQ

**Does it need administrator / root rights on my computer?** No. OPxFlasher runs as a normal user
on Windows, Linux and macOS. The only time Windows asks for approval is if you install a USB driver.
On Linux, phone access comes from udev rules (the app tells you if they're missing).

**Windows Defender says the `.exe` is a virus. Is it?** No. Single-file Python apps built with
PyInstaller are a well-known false positive for Defender's machine-learning detection, because
their generic launcher is also used by malware. OPxFlasher's release builds compile their own
launcher and carry full version details to avoid this, and every file is signed by GitHub's build
service, so you can [verify it](#verify-your-download) came from this repository unchanged. If
Defender still removes it, use the `.zip` version, and report the false positive to Microsoft
([submit a file](https://www.microsoft.com/en-us/wdsi/filesubmission), choose *Incorrectly
detected*). Please don't turn your antivirus off.

**Do I need USB drivers?** Linux and macOS: no. Windows: usually the Google USB driver for adb and
fastboot. If the phone doesn't show up, press **Phone not showing up?**: it finds the problem,
links to the official driver and explains the Windows Update / Device Manager steps. Drivers aren't
bundled, because they can't be redistributed.

**Does the phone need root?** For backups and reading partitions, yes (Magisk, KernelSU / SukiSU or
APatch, or a custom recovery). Flashing doesn't: a full ROM, the first root and single images such as
a custom recovery can all be flashed without a backup when you tick *I agree with the risk*, even
with the phone only in fastboot (Android broken). Reboots, debloat, Android logs and ROM checks work
without root; a ROM check against an unrooted phone compares what Android reports (model, build,
hardware project).

**The phone drops off USB in the middle of a flash.** Almost always the port or cable: use a port
on the PC itself (rear / motherboard), not the case's front panel or a hub. On Windows, fastbootd is
often lost until the cable is plugged in again; OPxFlasher shows a banner asking for that, waits,
and carries on.

**Will it touch my photos and apps?** No. Personal data is never backed up and never flashed. Only
an explicit factory reset, which you choose and confirm, erases it.

## Supported phones

| Phone | Models | Status |
|---|---|---|
| **OnePlus 13** | PJZ110 (China), CPH2653 (Global; product CPH2653EEA = EU), CPH2655 (NA), CPH2649 (India) | Full profile, **tested on a real phone**: China → Global conversion (recovery zip in AERA), full PC flashes of 16 EU and Global 17 (China-hardware mode), Global 17 recovery zip in AERA (board `dodge`), fuse guard |
| **OnePlus 13T / 13s** | PKX110 (China), CPH2723 (India) | New profile: backup, ROM check, fuse guard, China-hardware mode for Android 17 (from owners' reports; not confirmed on a real 13T yet) |
| **OnePlus 15** | PLK110 (China), CPH2747 (Global) | New profile: backup, ROM check, fuse guard |
| Other OnePlus / OPPO | — | Generic profile: backup and ROM check |

Until the Qualcomm anti-rollback reader has been validated against real firmware for a phone,
flashing asks you to confirm the numbers yourself (a warning you accept; Validate ROM / ARB compares the ROM with the installed build). Phones are described by
small JSON profiles; to add yours, see **[Adding a device](docs/ADDING_A_DEVICE.md)**.

## Project status

OPxFlasher is in the **0.8.0 release-candidate** phase: every update is published as a
pre-release (`v0.8.0-rc.N`) with signed builds, and the app's title shows the exact build.
All features are covered by an automated test suite of about 780 tests, run on Windows,
Linux and macOS against a simulated phone and synthetic firmware that reproduces the real
OnePlus 13's quirks. On a real OnePlus 13 (Nov 2026): region conversion, full PC flashes
(Android 16, and Global 17 on China hardware) and recovery-zip installs in AERA are done;
backup, root, signal restore and debloat on 17 come before the final 0.8.0.

## Documentation

| | |
|---|---|
| [User guide](docs/USER_GUIDE.md) | Every feature: backup, ROM check, flashing, restore, region, root, rescue, apps, diagnostics |
| [Command-line reference](docs/CLI.md) | All `opx` commands |
| [Convert to Global](docs/CONVERT_TO_GLOBAL.md) | Step by step: a Chinese OnePlus 13 to Global / EU / India |
| [Adding a device](docs/ADDING_A_DEVICE.md) | Write and test a profile for a new phone |
| [Translating](docs/TRANSLATING.md) | Translate the app into your language |
| [Contributing](CONTRIBUTING.md) | Development setup, tests and pull requests |
| [Security](SECURITY.md) | Reporting a vulnerability |

## Contributing

Bug reports, device profiles, translations and debloat lists are all welcome. When reporting a
problem, attach the zip from **Export log...** (serial numbers, addresses and Wi-Fi names are hidden). See
[CONTRIBUTING.md](CONTRIBUTING.md) for the development setup.

## Developer

OPxFlasher is developed by **Mahabub Subhany** ([@ox1d3x3](https://github.com/ox1d3x3)).
If it saved your phone (or your weekend), you can support development on
[Ko-fi](https://ko-fi.com/mahabubsubhany) or [PayPal](https://paypal.me/mason7gg).
**Help → About OPxFlasher** in the app (or `opx about`) shows the exact version and build.

## Credits

OPxFlasher is an independent, clean-room project, built on the groundwork of the OnePlus / OPPO
modding community: koaaN's Flasher_Builder, Daniel Springer's SuperFlasher and OTA catalog,
docnok63, Jonas Salo, FTH PHONE 1902, Venkayy, the AERA Recovery Project and many more.
See [CREDITS.md](CREDITS.md).

## Licence

OPxFlasher is free software, released under the [GNU General Public License v3.0 or later](LICENSE).

> **Disclaimer:** modifying phone firmware can permanently damage your device and may void its
> warranty. OPxFlasher checks everything it can, but you use it at your own risk. OnePlus and
> OPPO are trademarks of their respective owners; this project is not affiliated with them.
