#!/usr/bin/env python3
"""Rebuild the three patched Fedora desktop SRPMs from pinned Fedora sources.

The build is intentionally boring: download one Fedora SRPM, verify its spec
and tarball, apply the SunUEFI patches, and let rpmbuild produce both the
binary and source packages.  The RPMs feed the optional extras repository;
the default image and COPR never depend on them.

Run as root in a native aarch64 Fedora container:

    python3 scripts/build-fedora-desktop-patches.py \
        --sunuefi build/sources/sunuefi --output build/fedora-desktop
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUS = "FEDORA_DESKTOP_PATCHES_BUILT_NOT_DEVICE_VERIFIED"


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def run(*command):
    subprocess.run(command, check=True)


def query(*command):
    return subprocess.check_output(command, text=True).strip()


def verify(path, expected, label):
    actual = sha256(path)
    if actual != expected:
        raise ValueError(f"{label} changed: {path} ({actual})")


def replace_once(text, old, new):
    count = text.count(old)
    if count != 1:
        raise ValueError(f"expected one spec anchor, found {count}: {old!r}")
    return text.replace(old, new, 1)


def add_patches(text, patch_names):
    """Append patches to the spec's contiguous Patch0..N chain.

    %autopatch stops at the first undefined PatchN, so Patch999 alone never
    runs.  Continue from the existing contiguous chain instead; a gap means
    the Fedora spec changed shape in a way this script should not guess at.

    Patch tags must live in the main preamble.  Inserting them before %prep
    is too late: Fedora specs put %description first, and rpm treats the
    lines after that as description text, silently ignoring the tags.
    """
    if not patch_names:
        raise ValueError("package has no patches")
    used = sorted(int(match.group(1))
                  for match in re.finditer(r"^Patch(\d+):", text, re.MULTILINE))
    bare = len(re.findall(r"^Patch:", text, re.MULTILINE))
    if used and bare:
        raise ValueError("spec mixes numbered and unnumbered Patch tags")
    if used and used != list(range(used[-1] + 1)):
        raise ValueError(f"existing Patch numbers are not contiguous from 0: {used}")
    # Fedora 的 gdm 用不带编号的 `Patch:`，rpm 按出现顺序把它们编成 0..N-1。
    # 追加时从 bare 之后开始，否则显式 Patch0 会和第一条撞名。
    start = used[-1] + 1 if used else bare
    lines = []
    for offset, patch_name in enumerate(patch_names):
        slot = start + offset
        marker = f"Patch{slot}:"
        if re.search(rf"^{marker}", text, re.MULTILINE):
            raise ValueError(f"spec already carries {marker}")
        lines.append(f"{marker}        {patch_name}")
    section = re.search(r"^%(?:description|package|prep)\b.*$", text, re.MULTILINE)
    if section is None:
        raise ValueError("spec has no section marker to anchor patch tags")
    return replace_once(text, section.group(0) + "\n",
                        "\n".join(lines) + "\n\n" + section.group(0) + "\n")


def add_changelog(text, version, release, note):
    entry = (f"* Mon Dec 21 2026 FFT-infra <dev@piano.invalid> - {version}-{release}\n"
             f"- {note}\n\n")
    return replace_once(text, "%changelog\n", "%changelog\n" + entry)


def adapt_gsd(text):
    """Rename GSD and make the Fedora original resolve to this package."""
    text = replace_once(text, "Name:           gnome-settings-daemon\n",
                        "Name:           gnome-settings-daemon-piano\n")
    text = replace_once(text, "Release:        %autorelease\n",
                        "Release:        4.piano1%{?dist}\n")
    text = replace_once(
        text,
        "Source0:        https://download.gnome.org/sources/%{name}/"
        "%{gnome_major_version}/%{name}-%{gnome_tarball_version}.tar.xz\n",
        "Provides:       gnome-settings-daemon = %{version}-%{release}\n"
        "Provides:       gnome-settings-daemon%{?_isa} = %{version}-%{release}\n"
        "Obsoletes:      gnome-settings-daemon < %{version}-%{release}\n"
        "Conflicts:      gnome-settings-daemon%{?_isa}\n"
        "Source0:        https://download.gnome.org/sources/gnome-settings-daemon/"
        "%{gnome_major_version}/gnome-settings-daemon-"
        "%{gnome_tarball_version}.tar.xz\n")
    text = replace_once(text, "%autosetup -p1 -n %{name}-%{gnome_tarball_version}\n",
                        "%autosetup -p1 -n gnome-settings-daemon-"
                        "%{gnome_tarball_version}\n")
    text = replace_once(text, "%find_lang %{name} --with-gnome\n",
                        "%find_lang gnome-settings-daemon --with-gnome\n")
    text = replace_once(text, "%files -f %{name}.lang\n",
                        "%files -f gnome-settings-daemon.lang\n")
    devel_requires = "Requires:       %{name}%{?_isa} = %{version}-%{release}\n"
    text = replace_once(text, devel_requires, devel_requires +
                        "Provides:       gnome-settings-daemon-devel = "
                        "%{version}-%{release}\n"
                        "Provides:       gnome-settings-daemon-devel%{?_isa} = "
                        "%{version}-%{release}\n"
                        "Obsoletes:      gnome-settings-daemon-devel < "
                        "%{version}-%{release}\n"
                        "Conflicts:      gnome-settings-daemon-devel%{?_isa}\n")
    return add_patches(text, ["piano-ambient-profile.patch",
                              "piano-keyboard-backlight.patch",
                              "piano-screensaver-state.patch"])


def adapt_gtk3(text):
    text = replace_once(text, "Release: %autorelease\n",
                        "Release: 8.piano1%{?dist}\n")
    return add_patches(text, ["piano-gtk3-xi2.patch"])


def adapt_mutter(text):
    # 0003-wayland-touch-ignore-cancelled-grab.patch 已进入 Mutter 51.2 上游，
    # 本包只保留空 KMS gamma LUT 守卫。
    text = replace_once(text, "Release:       %autorelease\n",
                        "Release:       1.piano1%{?dist}\n")
    return add_patches(text, ["piano-mutter-kms-gamma.patch"])


def adapt_gdm(text):
    text = replace_once(text, "Release:        %autorelease\n",
                        "Release:        1.piano1%{?dist}\n")
    return add_patches(text, ["piano-gdm-kms-connectors.patch",
                              "piano-gdm-reauthentication-close.patch"])


def adapt_gcc(text):
    """只加 release 后缀与补丁；包名与 Fedora 相同，靠 priority 选中。"""
    text = replace_once(text, "Release:        %autorelease\n",
                        "Release:        2.piano1%{?dist}\n")
    return add_patches(text, ["piano-fingerprint-wait.patch"])


PACKAGES = (
    {
        "source": "gnome-settings-daemon",
        "binary": "gnome-settings-daemon-piano",
        "version": "51.1",
        "release": "4.piano1",
        "url": "https://kojipkgs.fedoraproject.org/packages/gnome-settings-daemon/"
               "51.1/2.fc45/src/gnome-settings-daemon-51.1-2.fc45.src.rpm",
        "srpm_sha256": "c51efff3e8911f4e692658bd83434325732455e919e3424db4bf985c26ef5814",
        "spec_sha256": "ec6324702bed660010732a8292152becbe8e1eb3c544fecc91e5209d924b89f5",
        "tarball_sha256": "e7de8d30ae2d63c7a9a21f8f0247219275cbc1d7f5ed09205e4a47642666f6ae",
        "patches": [
            ("gnome-settings-daemon/0001-power-optional-device-ambient-profile-51.patch",
             "5c27bf914802dad89a41f306d2810fb90dd1e28e1f9f8e30bd1676e04e09d3c2",
             "piano-ambient-profile.patch"),
            # 50.1 的原始补丁和 ambient 补丁都在 gsd_power_manager_stop() 里插入
            # 清理代码，直接叠加时后一个 hunk 匹配不上。这份本地补丁以 51.1 +
            # ambient 补丁为基线重排了那个 hunk，其余改动与 SunUEFI 补丁相同，
            # 包括 backlight_iface_emit_changed() 里只给键盘接口加 Steps 的守卫。
            ("repo:patches/gnome-settings-daemon/51.1/"
             "0001-power-refresh-keyboard-backlight-after-hotplug.patch",
             "80fd66b103753c13509bec1ce9b42300e6e0027292ab3b4dadb4492fdf515416",
             "piano-keyboard-backlight.patch"),
            # 上游 0002 用 gsd_screen_saver_call_get_active_sync()，51.1 没有这个
            # 生成包装，只留 g_dbus_proxy_call_sync。这份按 51.1 + ambient + 键盘
            # 背光叠加之后的基线改用通用 D-Bus 调用读 GetActive。
            ("repo:patches/gnome-settings-daemon/51.1/"
             "0002-power-restore-screensaver-state-on-startup.patch",
             "cf484fc1afd5374d23985f3c05d997081293313eb39d71fcbe19654d43aca49d",
             "piano-screensaver-state.patch"),
        ],
        "runtime": ("gnome-settings-daemon-piano",),
        "required": ("gnome-settings-daemon-piano",),
        "desktops": ("gnome",),
        "adapt": adapt_gsd,
        "changelog": "Rebase piano ambient-light profile and keyboard backlight hotplug onto 51.1-2",
    },
    {
        "source": "gtk3",
        "binary": "gtk3",
        "version": "3.24.52",
        "release": "8.piano1",
        "url": "https://kojipkgs.fedoraproject.org/packages/gtk3/3.24.52/7.fc45/src/"
               "gtk3-3.24.52-7.fc45.src.rpm",
        "srpm_sha256": "b7156a61e1a4c6e7779f179cbcefc933dce9f26d6191b3877019e7eb588f84b4",
        "spec_sha256": "abb9166ee3d0c83ad37757607a0f55970af69db8b3991072f2d61fa7afed9f5f",
        "tarball_sha256": "80931fa472a77b9a164f6740e3c0b444fac6770054632d35a7ff9d679e5e7b9f",
        "patches": [
            ("gtk/3.24.52/0001-x11-use-device-display-for-tool-atoms.patch",
             "27a599dc9e565dafb6fc8df9e4ac8b9f26467f2041bb3d8494fae3b59c308b20",
             "piano-gtk3-xi2.patch"),
        ],
        "runtime": ("gtk3", "gtk3-immodules", "gtk3-immodule-xim"),
        "required": ("gtk3", "gtk3-immodules", "gtk3-immodule-xim"),
        "desktops": ("gnome", "kde", "niri", "hyprland"),
        "adapt": adapt_gtk3,
        "changelog": "Rebase XI2 tool-atom fix onto gtk3 3.24.52-7",
    },
    {
        "source": "mutter",
        "binary": "mutter",
        "version": "51.2",
        "release": "1.piano1",
        "url": "https://kojipkgs.fedoraproject.org/packages/mutter/51.2/1.fc45/src/"
               "mutter-51.2-1.fc45.src.rpm",
        "srpm_sha256": "aac9abf3dac3dc2b4bb39dfd9045fb2fcc0f2568b5ee3eb4e4e28c7f54729a14",
        "spec_sha256": "2058ca72497003af37257a3947d52af2bce25984b1558b3fe6afaa6006395ac4",
        "tarball_sha256": "6dbdcb65e7ee8b7821ca97875347d804ba9207720169eba307a321f025181b3d",
        "patches": [
            ("linux/desktops/gnome/patches/mutter/"
             "0001-kms-empty-gamma-bypass.patch",
             "c9c3bf53ca666aa85e7208aa59d422ad4ab0543b52c97cb8a46df3a644f4d974",
             "piano-mutter-kms-gamma.patch"),
        ],
        "runtime": ("mutter", "mutter-common"),
        "required": ("mutter", "mutter-common"),
        "desktops": ("gnome",),
        "adapt": adapt_mutter,
        "changelog": "Rebase onto mutter 51.2; keep empty KMS gamma LUT bypass (cancelled touch-grab fix is now upstream)",
    },
    {
        "source": "gdm",
        "binary": "gdm",
        "version": "51.2",
        "release": "1.piano1",
        "url": "https://kojipkgs.fedoraproject.org/packages/gdm/51.2/1.fc45/src/"
               "gdm-51.2-1.fc45.src.rpm",
        "srpm_sha256": "d3166e692744754f66763faa3de0f3d39051beb7e040183e9d8f69bc646c1852",
        "spec_sha256": "eb62e83903a77d0c768b1f7745c779d4e7b13e1792051f1f3bb5c7dc22c17ee0",
        "tarball_sha256": "b9e5f940ba8a4a2a488f84f756c1be5b79c520931e054e82db4fe91d37feb03d",
        "patches": [
            ("gdm/51.0/0001-local-display-wait-for-kms-connectors.patch",
             "9528d83ec19a8dc007e9a47ecc15e1ed89c51eaf0da01d12081e3e647f84e663",
             "piano-gdm-kms-connectors.patch"),
            # 取消或替换的重新认证会话只 unref，会话本身还握着 PAM worker 与
            # 它的 D-Bus 连接；反复锁屏解锁会把登录 worker 的 fd 耗光。
            ("gdm/51.0/0003-session-worker-close-cancelled-reauthentication.patch",
             "c47546d7814ce481d26f766fc6dfddd265999af9c7bab364664e120fd6a9bf83",
             "piano-gdm-reauthentication-close.patch"),
        ],
        "runtime": ("gdm",),
        "required": ("gdm",),
        "desktops": ("gnome",),
        "adapt": adapt_gdm,
        "changelog": "Rebase KMS connector wait and reauthentication session cleanup onto gdm 51.2",
    },
    {
        # 指纹录入：fprintd 在 VerifyStop 回复之前一直占着验证动作，控制中心
        # 立刻发 EnrollStart 会拿到 AlreadyInProgress。上游 44926f54 还没进
        # 51.2.1，按 51.2.1 源码套 SunUEFI 的同一份补丁（--fuzz=0 可套）。
        "source": "gnome-control-center",
        "binary": "gnome-control-center",
        "version": "51.2.1",
        "release": "2.piano1",
        "url": "https://kojipkgs.fedoraproject.org/packages/gnome-control-center/"
               "51.2.1/2.fc45/src/gnome-control-center-51.2.1-2.fc45.src.rpm",
        "srpm_sha256": "e45615df8be8ad2f69f6bea1060104c3e798526c07b0bb03b4cfbbd1b1d030ff",
        "spec_sha256": "614f382f66f6e9ad2ebf9003aff1a85184ab5761eb338e0cfc92495750b1494b",
        "tarball_sha256": "6dab67eab50ec842ae55c797b180b853b8a8d3f0292cf4325a081fbb5b75ffc1",
        "patches": [
            ("gnome-control-center/51.0/"
             "0001-users-wait-for-verification-before-enrolling.patch",
             "77c25d89c145dcbfcda69e7dea9ce981c2d7a76044c90cf5b640f699e9211bd0",
             "piano-fingerprint-wait.patch"),
        ],
        "runtime": ("gnome-control-center", "gnome-control-center-filesystem"),
        "required": ("gnome-control-center", "gnome-control-center-filesystem"),
        "desktops": ("gnome",),
        "adapt": adapt_gcc,
        "changelog": "Rebase fingerprint enrollment wait onto gnome-control-center 51.2.1-2",
    },
)


def install_build_dependencies(spec, srpm, top):
    # 复用 Fedora 的完整 BuildRequires，不手列 KWin/GTK3 的几十个开发包。
    run("dnf", "-y", "builddep", "--define", "_topdir " + str(top),
        "--spec", str(spec), "--srpm", str(srpm))


def build_one(entry, sun, output):
    source = entry["source"]
    work = output / source
    work.mkdir()
    srpm = work / "source.src.rpm"
    with urllib.request.urlopen(entry["url"], timeout=180) as incoming, srpm.open("xb") as stream:
        shutil.copyfileobj(incoming, stream)
    verify(srpm, entry["srpm_sha256"], "source RPM")

    top = work / "rpmbuild"
    for directory in ("SOURCES", "SPECS", "BUILD", "BUILDROOT", "RPMS", "SRPMS"):
        (top / directory).mkdir(parents=True)
    run("rpm", "-i", "--nodeps", "--define", "_topdir " + str(top), srpm)

    specs = sorted((top / "SPECS").glob("*.spec"))
    if len(specs) != 1:
        raise ValueError(f"{source}: expected one spec, found {[p.name for p in specs]}")
    spec = specs[0]
    verify(spec, entry["spec_sha256"], "spec")

    tarballs = sorted(path for path in (top / "SOURCES").glob("*.tar.*")
                      if path.suffix not in (".sig", ".asc"))
    if len(tarballs) != 1:
        raise ValueError(f"{source}: expected one source tarball")
    verify(tarballs[0], entry["tarball_sha256"], "source tarball")

    effective = entry["adapt"](spec.read_text())
    effective = add_changelog(effective, entry["version"],
                              entry["release"], entry["changelog"])
    spec.write_text(effective)

    patch_proofs = []
    for patch_rel, patch_sha, patch_name in entry["patches"]:
        if patch_rel.startswith("repo:"):
            patch = ROOT / patch_rel.removeprefix("repo:")
        elif patch_rel.startswith("linux/"):
            # GNOME 桌面补丁在上游树根下的 linux/desktops/，不在 patches/。
            patch = sun / patch_rel
        else:
            patch = sun / "patches" / patch_rel
        verify(patch, patch_sha, "patch")
        shutil.copyfile(patch, top / "SOURCES" / patch_name)
        patch_proofs.append({"file": patch_name, "upstream": patch_rel,
                             "sha256": patch_sha})

    install_build_dependencies(spec, srpm, top)
    run("rpmbuild", "-ba", "--define", "_topdir " + str(top),
        "--define", "_smp_build_ncpus 4", "--define", "_smp_mflags -j4",
        "--define", "debug_package %{nil}", spec)

    built = {}
    for rpm in sorted((top / "RPMS").glob("**/*.rpm")):
        built[query("rpm", "-qp", "--qf", "%{NAME}", rpm)] = rpm
    missing = [name for name in entry["required"] if name not in built]
    if missing:
        raise ValueError(f"{source}: missing runtime packages: {missing}")
    collected = {name: built[name] for name in entry["runtime"] if name in built}
    for name, path in collected.items():
        nevra = query("rpm", "-qp", "--qf",
                      "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}", path)
        if "piano1" not in nevra:
            raise ValueError(f"{source}: {name} is not the piano build: {nevra}")

    main = collected[entry["binary"]]
    main_nevra = query("rpm", "-qp", "--qf",
                       "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}", main)
    release = query("rpm", "-qp", "--qf", "%{RELEASE}", main)
    if entry["source"] == "gnome-settings-daemon":
        if query("rpm", "-qp", "--qf", "%{NAME}", main) != "gnome-settings-daemon-piano":
            raise ValueError("GSD payload is not the renamed package")
        provides = query("rpm", "-qp", "--provides", main)
        if "gnome-settings-daemon = " not in provides:
            raise ValueError("GSD package does not provide the Fedora name")
        if "gnome-settings-daemon" not in query("rpm", "-qp", "--obsoletes", main):
            raise ValueError("GSD package does not obsolete the Fedora name")
        payload = work / "payload"
        run("rpm", "--root", str(payload), "--initdb")
        run("rpm", "--root", str(payload), "--define", "_pkgverify_level none",
            "--nodeps", "--noscripts", "-i", str(main))
        profile = payload / "usr/share/gnome-settings-daemon/ambient-profiles/piano.ini"
        if not profile.is_file():
            raise ValueError("GSD payload lacks the piano ambient profile")

    srpms = sorted((top / "SRPMS").glob("*.src.rpm"))
    if len(srpms) != 1:
        raise ValueError(f"{source}: expected one SRPM, found {len(srpms)}")
    row = {
        "source_package": source,
        "binary_package": entry["binary"],
        "desktops": list(entry["desktops"]),
        "release": release,
        "nevra": main_nevra,
        "source_url": entry["url"],
        "source_rpm_sha256": entry["srpm_sha256"],
        "original_spec_sha256": entry["spec_sha256"],
        "effective_spec_sha256": sha256(spec),
        "source_tarball_sha256": entry["tarball_sha256"],
        "patches": patch_proofs,
        "packages": {name: query("rpm", "-qp", "--qf",
                                 "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}", path)
                     for name, path in collected.items()},
        "rpms": {},
        "srpms": {},
    }
    if entry["source"] == "gnome-settings-daemon":
        row["payload_proofs"] = {
            "usr/share/gnome-settings-daemon/ambient-profiles/piano.ini":
                sha256(profile)}
    for name, path in collected.items():
        row["rpms"][path.name] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
    for path in srpms:
        row["srpms"][path.name] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
    return row, collected, srpms


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sunuefi", required=True, type=Path,
                        help="checked-out SunUEFI tree holding patches/")
    parser.add_argument("--output", required=True, type=Path,
                        help="fresh output directory under build/")
    parser.add_argument("--releasever", default=None)
    args = parser.parse_args()

    if platform.machine() not in ("aarch64", "arm64") or os.geteuid() != 0:
        raise SystemExit("run as root on the native aarch64 Fedora builder")
    releasever = args.releasever or json.loads(
        (ROOT / "product.json").read_text())["target"]["releasever"]
    output = args.output.resolve()
    if output.exists() or not output.is_relative_to(ROOT / "build"):
        raise SystemExit("choose a fresh build-owned output directory")
    sun = args.sunuefi.resolve()
    if not (sun / "patches").is_dir():
        raise SystemExit(f"missing patches directory: {sun / 'patches'}")

    output.mkdir(parents=True)
    rpm_dir = output / "rpms"
    srpm_dir = output / "srpms"
    rpm_dir.mkdir()
    srpm_dir.mkdir()

    packages = {}
    files = {}
    srpms = {}
    for entry in PACKAGES:
        row, collected, built_srpms = build_one(entry, sun, output)
        packages[entry["binary"]] = row
        for name, path in collected.items():
            shutil.copy2(path, rpm_dir / path.name)
            files[path.name] = {"bytes": path.stat().st_size, "sha256": sha256(path)}
        for path in built_srpms:
            shutil.copy2(path, srpm_dir / path.name)
            srpms[path.name] = {"bytes": path.stat().st_size, "sha256": sha256(path)}

    manifest = {
        "status": STATUS,
        "releasever": str(releasever),
        "arch": "aarch64",
        "device_tested": False,
        "packages": packages,
        "files": files,
        "srpms": srpms,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"status": STATUS, "packages": sorted(packages),
                      "rpms": len(files), "srpms": len(srpms)}, indent=2))


if __name__ == "__main__":
    main()
