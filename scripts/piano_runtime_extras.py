"""编译锁定的 Gunyah 用户态（crosvm、librevm），并保留源码/载荷证据。

Iris VA-API 后端由 packages/sm8750-video-accel 构建（同一 radxa-pkg/libva-v4l2
锁定 commit）。这里再编一份会产生同名不同字节的驱动，clean rootfs 的 DNF
事务会因此整单回滚。
"""

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def checked_copy(sources, name, output):
    lock = json.loads((ROOT / "sources.lock.json").read_text())["sources"][name]
    source = sources / name
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()
    if git("rev-parse", "HEAD") != lock["commit"] or git("status", "--porcelain"):
        raise ValueError("extra runtime source is dirty or not pinned: " + name)
    target = output / (name + "-source")
    # phonewave tracks device rootfs symlinks pointing to target-only paths.
    shutil.copytree(source, target, symlinks=True,
                    ignore=shutil.ignore_patterns(".git", "target", "build"))
    return source, target, lock


def build(sources, output, package, put, sha256, run):
    if platform.machine() != "aarch64":
        raise ValueError("runtime extras must be built natively on aarch64 Fedora")
    output.mkdir(parents=True, exist_ok=True)
    (output / "rpms").mkdir(exist_ok=True)
    proofs = {}

    cache_root = Path(os.environ["PIANO_RUST_CACHE"]).resolve() if os.environ.get("PIANO_RUST_CACHE") else None
    def target_dir(name):
        if cache_root is not None:
            path = cache_root / name
            path.mkdir(parents=True, exist_ok=True)
            return path
        return output / name

    _, source, pin = checked_copy(sources, "crosvm", output)
    build = target_dir("crosvm-target")
    env = dict(os.environ, CARGO_TARGET_DIR=str(build), CARGO_BUILD_JOBS=os.environ.get("PIANO_BUILD_JOBS", "2"))
    run(["cargo", "build", "--locked", "--release", "--no-default-features",
         "--features", "gunyah,net,balloon", "-p", "crosvm"], cwd=source, env=env)
    payload = output / "crosvm-payload"
    put(build / "release/crosvm", payload / "usr/bin/crosvm", True)
    put(source / "LICENSE", payload / "usr/share/licenses/piano-crosvm/LICENSE")
    put(ROOT / "runtime/crosvm/piano-crosvm.conf", payload / "usr/lib/tmpfiles.d/piano-crosvm.conf")
    run([build / "release/crosvm", "run", "--help"], timeout=15)
    # Release 3：跟到 crosvm faa77b68，载荷里的二进制字节变了。不换 NEVRA
    # 的话，设备上 dnf upgrade 会把旧 release 当成已是最新，新 crosvm 装不上去。
    package("piano-crosvm", payload, output, release="3", license_expression="BSD-3-Clause")
    proofs["crosvm"] = {"commit": pin["commit"], "features": ["gunyah", "net", "balloon"],
                         "binary_sha256": sha256(build / "release/crosvm")}

    _, source, pin = checked_copy(sources, "librevm", output)
    patch = ROOT / "runtime/librevm/fedora.patch"
    run(["git", "apply", "--check", patch], cwd=source)
    run(["git", "apply", patch], cwd=source)
    # Upstream's lock omits the daemon/GUI; the reviewed complete lock is ours.
    shutil.copyfile(ROOT / "runtime/librevm/Cargo.lock", source / "Cargo.lock")
    build = target_dir("librevm-target")
    env = dict(os.environ, CARGO_TARGET_DIR=str(build), CARGO_BUILD_JOBS=os.environ.get("PIANO_BUILD_JOBS", "2"))
    run(["cargo", "test", "--locked", "-p", "librevm-core", "-p", "librevm-ctl"], cwd=source, env=env)
    run(["cargo", "build", "--locked", "--release", "--workspace"], cwd=source, env=env)
    proofs["librevm"] = package_librevm(source, build, output, pin, patch, package, put, sha256)

    _, source, pin = checked_copy(sources, "phonewave", output)
    pw_build = target_dir("phonewave-target")
    pw_env = dict(os.environ, CARGO_TARGET_DIR=str(pw_build),
                  CARGO_BUILD_JOBS=os.environ.get("PIANO_BUILD_JOBS", "2"))
    rust_services = (
        ("services/screen/screen-record", ("screen-record",)),
        ("services/power/battery-stats", ("battery-statsd", "battery-stats")),
        ("services/weather/weatherd", ("weatherd",)),
        ("services/wallpaper/video-wallpaper", ("video-wallpaper",)),
        ("services/push/pushd", ("phonewave-pushd",)),
        ("services/wallpaper/wallpaper-depth", ("wallpaper-depth",)),
    )
    for rel_dir, _bins in rust_services:
        run(["cargo", "build", "--locked", "--release"], cwd=source / rel_dir, env=pw_env)

    # aleph2: CO-RE sched_ext BPF frame-aware CPU scheduler (native aarch64 build).
    aleph_src = source / "services/cpu/aleph2"
    aleph_build = pw_build / "aleph2"
    aleph_build.mkdir(parents=True, exist_ok=True)
    with (aleph_build / "vmlinux.h").open("wb") as out:
        subprocess.run(
            ["xz", "-dc", str(aleph_src / "include/vmlinux/arm64/vmlinux.h.xz")],
            stdout=out, check=True)
    run([
        "clang", "-g", "-O2",
        f"-ffile-prefix-map={aleph_src}=.",
        "-mcpu=v3", "-target", "bpf", "-D__TARGET_ARCH_arm64", "-mlittle-endian",
        "-I", aleph_build, "-I", aleph_src / "include",
        "-I", aleph_src / "include/bpf-compat", "-I", "/usr/include",
        "-Wall", "-Wno-compare-distinct-pointer-types", "-Wno-microsoft-anon-tag",
        "-fms-extensions",
        "-c", aleph_src / "src/aleph2.bpf.c",
        "-o", aleph_build / "aleph2.bpf.o",
    ])
    run(["bpftool", "gen", "object", aleph_build / "aleph2.linked.o", aleph_build / "aleph2.bpf.o"])
    with (aleph_build / "aleph2.bpf.skel.h").open("wb") as out:
        subprocess.run(
            ["bpftool", "gen", "skeleton", str(aleph_build / "aleph2.linked.o"), "name", "aleph2"],
            stdout=out, check=True)
    run([
        "clang", "-fuse-ld=lld", "-O2", "-g",
        f"-ffile-prefix-map={aleph_src}=.",
        "-Wall",
        "-I", aleph_build, "-I", aleph_src / "include", "-I", aleph_src / "src",
        "-o", aleph_build / "aleph2",
        aleph_src / "src/aleph2.c",
        "-lbpf", "-lelf", "-lz", "-lpthread", "-lm",
    ])

    def symlink(target, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink() or destination.exists():
            destination.unlink()
        destination.symlink_to(target)

    pw_payload = output / "phonewave-payload"
    for _rel_dir, bins in rust_services:
        for name in bins:
            put(pw_build / "release" / name, pw_payload / "usr/bin" / name, True)
    put(aleph_build / "aleph2", pw_payload / "usr/bin/aleph2", True)
    ufs_src = source / "services/boot/ufs-boot-lpm"
    put(ufs_src / "ufs-boot-lpm", pw_payload / "usr/bin/ufs-boot-lpm", True)
    fetch_helper = ROOT / "runtime/phonewave/piano-wallpaper-depth-fetch"
    put(fetch_helper, pw_payload / "usr/bin/piano-wallpaper-depth-fetch", True)

    # System units (+ vendor wants symlinks for safe auto-start services).
    bat_src = source / "services/power/battery-stats"
    put(bat_src / "packaging/battery-statsd.service",
        pw_payload / "usr/lib/systemd/system/battery-statsd.service")
    put(ROOT / "runtime/phonewave/battery-statsd-wait-battery.conf",
        pw_payload / "usr/lib/systemd/system/battery-statsd.service.d/10-wait-battery.conf")
    put(ROOT / "runtime/phonewave/80-piano-battery-stats.rules",
        pw_payload / "usr/lib/udev/rules.d/80-piano-battery-stats.rules")
    symlink("../battery-statsd.service",
            pw_payload / "usr/lib/systemd/system/multi-user.target.wants/battery-statsd.service")
    put(ufs_src / "packaging/ufs-boot-lpm.service",
        pw_payload / "usr/lib/systemd/system/ufs-boot-lpm.service")
    put(ufs_src / "packaging/ufs-boot-lpm-release.service",
        pw_payload / "usr/lib/systemd/system/ufs-boot-lpm-release.service")
    symlink("../ufs-boot-lpm.service",
            pw_payload / "usr/lib/systemd/system/sysinit.target.wants/ufs-boot-lpm.service")
    put(aleph_src / "packaging/aleph2.service",
        pw_payload / "usr/lib/systemd/system/aleph2.service")

    # User units & D-Bus session activation (zero overhead unless configured/requested).
    weather_src = source / "services/weather/weatherd"
    put(weather_src / "packaging/weatherd.service",
        pw_payload / "usr/lib/systemd/user/weatherd.service")
    put(weather_src / "packaging/org.denialwm.Weather.service",
        pw_payload / "usr/share/dbus-1/services/org.denialwm.Weather.service")
    vwall_src = source / "services/wallpaper/video-wallpaper"
    put(vwall_src / "systemd/video-wallpaper.service",
        pw_payload / "usr/lib/systemd/user/video-wallpaper.service")
    symlink("../video-wallpaper.service",
            pw_payload / "usr/lib/systemd/user/graphical-session.target.wants/video-wallpaper.service")
    push_src = source / "services/push/pushd"
    put(push_src / "packaging/phonewave-pushd.service",
        pw_payload / "usr/lib/systemd/user/phonewave-pushd.service")
    put(push_src / "packaging/org.denialwm.Push.service",
        pw_payload / "usr/share/dbus-1/services/org.denialwm.Push.service")
    put(push_src / "packaging/org.unifiedpush.Distributor.phonewave.service",
        pw_payload / "usr/share/dbus-1/services/org.unifiedpush.Distributor.phonewave.service")

    # wallpaper-depth pinned model table & licenses (weights fetched on demand).
    wdepth_src = source / "services/wallpaper/wallpaper-depth"
    put(wdepth_src / "models.txt", pw_payload / "usr/share/wallpaper-depth/models.txt")
    for lic in sorted((wdepth_src / "licenses").glob("*.txt")):
        put(lic, pw_payload / "usr/share/licenses/piano-phonewave" / lic.name)
    put(bat_src / "LICENSE", pw_payload / "usr/share/licenses/piano-phonewave/LICENSE")

    package("piano-phonewave", pw_payload, output, version="0.1.0", release="4",
            requires=("ffmpeg-piano", "mesa-libEGL", "mesa-libgbm",
                      "libbpf", "elfutils-libelf", "zlib-ng-compat", "curl"),
            license_expression="MIT AND Apache-2.0 AND GPL-2.0-only")
    pw_binaries = (
        "screen-record", "battery-statsd", "battery-stats",
        "ufs-boot-lpm", "aleph2", "weatherd", "video-wallpaper",
        "phonewave-pushd", "wallpaper-depth", "piano-wallpaper-depth-fetch",
    )
    proofs["phonewave"] = {
        "commit": pin["commit"],
        "binaries": {name: sha256(pw_payload / "usr/bin" / name) for name in pw_binaries},
    }
    for name, proof in proofs.items():
        proof["device_tested"] = False
    (output / "extras-manifest.json").write_text(json.dumps(proofs, indent=2) + "\n")
    return proofs


def package_librevm(source, build, output, pin, patch, package, put, sha256):
    """打包已构建载荷；单独调用也用于失败修复后的原生复核。"""
    payload = output / "librevm-payload"
    for name in ("librevm", "librevm-daemon", "librevm-gui"):
        put(build / "release" / name, payload / "usr/bin" / name, True)
    put(source / "scripts/librevm-gui-session", payload / "usr/bin/librevm-gui-session", True)
    for name, destination in (
        ("librevm-daemon.service", "usr/lib/systemd/system/librevm-daemon.service"),
        ("org.librevm.Daemon1.conf", "usr/share/dbus-1/system.d/org.librevm.Daemon1.conf"),
        ("60-gunyah.rules", "usr/lib/udev/rules.d/60-gunyah.rules"),
        ("librevm.desktop", "usr/share/applications/librevm.desktop"),
        ("librevm.svg", "usr/share/icons/hicolor/scalable/apps/librevm.svg"),
    ):
        put(source / "packaging" / name, payload / destination)
    put(source / "LICENSE", payload / "usr/share/licenses/librevm/LICENSE")
    sysusers = payload / "usr/lib/sysusers.d/librevm.conf"
    sysusers.parent.mkdir(parents=True, exist_ok=True)
    sysusers.write_text("g librevm -\n")
    # Rust 二进制不是可复现构建：同 commit、同 Cargo.lock 在不同机器上编出的
    # 字节不同。Release 停在 1 时，设备上从 piano-local 装的那份与 COPR 的
    # 那份同 NEVRA，dnf upgrade 认为已是最新，永远换不到 COPR 版本。
    package("librevm", payload, output, version="0.2.0", release="2",
            requires=("piano-crosvm", "iproute", "util-linux", "e2fsprogs"),
            license_expression="GPL-3.0-or-later")
    return {"commit": pin["commit"], "adapter_sha256": sha256(patch),
                          "cargo_lock_sha256": sha256(source / "Cargo.lock"),
            "binaries": {name: sha256(build / "release" / name)
                         for name in ("librevm", "librevm-daemon", "librevm-gui")}}
