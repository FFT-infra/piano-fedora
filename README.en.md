> **Experimental project.** Built for driver bring-up and hardware debugging, not as a stable daily driver.
> Flashing unlocks the bootloader, modifies the GPT, and overwrites the active `boot` slot and Linux partitions. Back up your tablet and data first. Provided as is under the [MIT license](LICENSE).

# Fedora 45 for Xiaomi Pad 8 Pro (piano)

English | [简体中文](README.md)

[![host-check](https://github.com/FFT-infra/piano-fedora/actions/workflows/host-check.yml/badge.svg)](https://github.com/FFT-infra/piano-fedora/actions/workflows/host-check.yml)

Native Fedora 45 (F2FS root, Linux 7.3.10 mainline port) on the Xiaomi Pad 8 Pro (`piano`, Snapdragon 8 Elite SM8750), dual-booted alongside stock HyperOS via [SunUEFI](https://github.com/slwyts/Project-SunUEFI). Switching works in both directions without a host PC.

Project SunUEFI supplies the boot chain, kernel patch series, Kbuild board device tree, and base UEFI patches. This repository adds the Fedora backend, end-to-end F2FS support, first-time partitioning, and boot patches. See [Architecture](docs/architecture.md) for the layer split and [NOTICE](NOTICE) for full license attribution.

## Hardware Support

Hardware enablement follows upstream [Project SunUEFI status](https://github.com/slwyts/Project-SunUEFI/blob/main/docs/status.md) (kernel, device tree, and firmware track the commit pinned in `sources.lock.json`). The table below summarizes subsystem status and Fedora-specific notes.

Legend: ✅ Working | ⚠️ Partially working (see notes) | ❌ Not implemented

| Subsystem | Status | Notes |
| --- | --- | --- |
| Display & GPU | ✅ | 3200×2136, 120 Hz default with low-res scaling, 144 Hz, 10-bit output, and HDR10/BT.2020; Mesa 26.3.2 Turnip/Freedreno (Adreno 830) acceleration; Fedora `kwin 6.8.4+` includes HDR-exit backlight restore (12-bit/FRC unimplemented, see [HDR notes](docs/known-issues.md#hdr)) |
| Touch | ✅ | In-kernel multitouch reporting (~144 Hz) with 5-stage adaptive fixed-point filtering, continuous-tail centroids, and per-panel electrode calibration (360 Hz unimplemented); user-space bridge kept as fallback |
| Keyboard & Trackpad | ✅ | Official magnetic keyboard typing, trackpad, backlight, and suspend resume; GNOME backlight hotplug refresh via optional `gnome-settings-daemon-piano` extras |
| Stylus | ✅ | Focus Pen Pro 120 Hz coordinates, pressure, and tilt via kernel evdev, plus magnetic attach, battery reporting, charge stop, and auto-re-pair; see [stylus notes](docs/known-issues.md#手写笔) |
| Video | ✅ | Iris V4L2 M2M 1080p H.264/HEVC encode/decode and `sm8750-video-accel` VA-API; Chrome and Firefox decode in hardware, Fedora Chromium falls back to software decode, see [known issues](docs/known-issues.md#触屏网络音频与相机) |
| Power & Battery | ✅ | Dual-cell battery, PD/Xiaomi fast charge, dock charging & OTG, lid resume, deep suspend and RTC/power-key wake, kernel `charge_control_*_threshold` sysfs (no hibernation) |
| Scheduling | ✅ | Three TuneD power profiles set CPU/GPU frequency ceilings switched via `tuned-ppd`; Fedora's balanced profile uses lower CPU caps to keep back-panel temps down, see [thermal notes](docs/known-issues.md#电源模式与发热) |
| Audio | ✅ | Four-speaker playback (FourSemi protection and factory 243 gain with updated UEFI NVMEM calibration, safe fallback to 235 on older UEFI; landscape Dolby EQ and dynamic pregain), dual side-mic stereo capture with stock noise reduction, DisplayPort audio routing, and suspend resume |
| Camera & Flash | ✅ | `piano-camerad` front/rear preview, video recording, AE/AF/AWB, hardware green privacy LED, and dual-LED torch/strobe flash, see [known issues](docs/known-issues.md#触屏网络音频与相机) |
| Wireless | ✅ | Wi-Fi 6E/7 (with full power-cycle recovery) and Bluetooth (p81 board NVM, factory address auto-read) |
| USB & Storage | ✅ | Type-C orientation/role switching, 5 Gbit/s USB debug network, UAS external storage, and FAT32/exFAT/NTFS read-write |
| Sensors & Auto-brightness | ✅ | SSC backend (`libssc` + `iio-sensor-proxy-ssc`) for auto-rotate, light, proximity, and compass; GNOME stock lux curve available via extras below |
| Fingerprint | ⚠️ | Ships `piano-fingerprint` / `piano-libfprint` (self-contained Linux Goodix TEE path), isolated from Android templates; init and `fprintd` enumeration ready, enrolment/match retest in [fingerprint notes](docs/known-issues.md#指纹红外与-hdr) |
| IR & NFC | ✅ | `/dev/lirc0` IR transmission ready; kernel enables `fmsh,fm19511` NFC driver |
| Virtualization & Containers | ✅ | `/dev/gunyah`, `librevm`, and `piano-crosvm` single-vCPU guest boot; kernel enables `PSI`, `WireGuard`, `fscrypt`, and `BTF` |
| Boot & Dual Boot | ✅ | `qbootctl.service` marks `Successful: 1`; hybrid BOOT switches between Linux and Android (`sunuefi-next-boot` / `piano-next-boot`), UEFI menu supports touch and official keyboard, see [dual-boot notes](docs/known-issues.md#双系统切换) |

## Desktops

All five profiles share the kernel, ESP, and installer scripts, differing only in rootfs and `root-install/`. Login managers, power policies, and profile quirks are covered in [Desktops](docs/desktops.md).

| Profile | Session | Login | Auto-rotate | Status |
| --- | --- | --- | --- | --- |
| `gnome` | GNOME 51 (default) | GDM autologin | Mutter | Booted to desktop, rotation verified on device |
| `kde` | KDE Plasma | `plasma-login-manager` | KWin (`qt6-qtsensors`) | Booted to desktop, rotation verified on device |
| `niri` | niri | greetd + tuigreet | None (manual `transform`) | Booted to desktop |
| `hyprland` | Hyprland (3rd-party COPR) | greetd + tuigreet | None (manual monitor rule) | Booted to desktop |
| `denial` | Denial (official upstream repo) | greetd + tuigreet | `iio-sensor-proxy` (0.7.6+, rotation unverified) | Session starts on device; see [known issues](docs/known-issues.md#denial-桌面) for what was verified |

### Optional extras

Default images ship stock Fedora desktop packages. For ambient-light auto-brightness, X11 stylus fixes, and related desktop patches, enable the opt-in `xinyang26/piano-fedora-extras` repo documented in [COPR repository](docs/copr-repository.md#可选的-extras-软件源):

| Feature | Profiles | Package & change |
| --- | --- | --- |
| Ambient auto-brightness & keyboard backlight hotplug | GNOME | `gnome-settings-daemon-piano` applies stock lux curve and refreshes keyboard backlight |
| Stylus input in X11 apps | All five | `gtk3` fixes XI2 tool atom lookup |
| GNOME KMS & startup guards | GNOME | `mutter` guards empty gamma LUT; `gdm` waits for KMS connector; `gnome-control-center` waits for `fprintd` verify |

## Install

Full walkthrough and troubleshooting live in the [installation guide](docs/installation.md). The manual path gives you every command explicitly; the one-step script runs the exact same flashes.

1. Unlock the bootloader and make sure `adb` and `fastboot` work on your host.
2. **Stock-GPT devices must partition first**: follow [First install from stock GPT/UFS](docs/installation.md#四-从原始-gptufs-开始的首次安装) to shrink `userdata`, create the Linux partitions, erase `userdata`, and boot Android once. **The one-step script cannot run without this step.**
3. Download `piano-<tag>-<profile>.sha256` and all `.part-*` files for your chosen profile from [Releases](https://github.com/FFT-infra/piano-fedora/releases) into an empty directory, verify, and extract (or run `bash scripts/unpack-release.sh --tag <tag> --desktop <profile>`):

   ```sh
   sha256sum -c piano-<tag>-<profile>.sha256
   cat piano-<tag>-<profile>.tar.zst.part-* | zstd -dc | tar -x
   sha256sum -c SHA256SUMS
   ```

   When building from source, pair `deploy-bundle-<profile>` from a `build-bundle` run with `root-install-<profile>` generated by `prepare-install` from that same run. Never mix assets across runs.
4. Run `./make-device-boot.sh` in the staging directory to repack your tablet's own stock BOOT into `device-boot/boot_linux.img`.
5. Power off, hold `Power + Volume Down` for Fastboot, and verify `fastboot getvar current-slot` returns `a` or `b`. Follow [Manual flashing](docs/installation.md#五-手动刷写-linux) to verify manifests and flash active `boot`, `sunuefi_esp`, and `sunuefi_root`, or run the one-step script:

   ```sh
   ./flash-linux.sh --ssh-key ~/.ssh/id_ed25519.pub   # Windows: flash-linux.bat (no SSH key injection)
   ```

6. The tablet reboots into your chosen desktop. Log in as `piano` (default password `piano123456`) and change the password immediately with `passwd`.

**Never erase `dtbo_a` or `dtbo_b`**: ABL refuses to boot if the active slot's DTBO is missing. Rollback instructions are in [Rollback to Android](docs/installation.md#4-回滚到-android).

### Switching between systems

- **Linux to Android**: click "Return to Android" in the app launcher, or run `sunuefi-next-boot android --reboot` (compatibility alias `piano-next-boot` kept).
- **Android to Linux**: switch via the "SunUEFI boot-assistant" KernelSU/SukiSU module, or press a volume key within 3 seconds at power-on.

Once installed, `sudo dnf upgrade --refresh` updates the kernel and platform packages directly without reflashing; see [Upgrade guide](docs/upgrade.md).

## Documentation & Release Artifacts

Maintainers trigger releases manually per tag. Each desktop ships as a single self-contained archive `piano-<tag>-<profile>.tar.zst` (split at 1900 MiB if over 2 GiB; GNOME ~2.1 GiB, niri ~1 GiB). See [Artifacts & pipeline](docs/artifacts.md#release-发布) for exact archive contents.

- [Documentation Hub](docs/README.md): full index for users, desktops, and maintainers
- [Maintainer & Verification Reference](docs/internals.md): CI pipeline gates, device smoke/media scripts, and PR checklist
- [Contributing](CONTRIBUTING.md): local tests, patch validation, and PR conventions
- [Security Policy](SECURITY.md): vulnerability reporting and scope

## Build and Test

```sh
make test                  # full offline suite (GPT math, image contracts, patches, doc links)
make plan RELEASEVER=45    # print the Fedora 45 default rootfs assembly plan
```

Original code is [MIT](LICENSE) licensed; third-party upstream sources and kernel patches retain their own licenses in [sources.lock.json](sources.lock.json) and [NOTICE](NOTICE).
