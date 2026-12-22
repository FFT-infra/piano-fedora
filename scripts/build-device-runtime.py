#!/usr/bin/env python3
"""在 Actions 的原生 Fedora 构建器内编译 piano 程序并打包 RPM。"""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

from piano_artifacts import inspect_kernel, sha256

ROOT = Path(__file__).resolve().parents[1]

# iio-sensor-proxy 3.9 的 meson_options.txt 把 ssc-support 声明为 feature/auto，
# 而 src/meson.build 用 get_option('ssc-support').enabled() 决定是否编入
# drv-ssc-*。auto 在 libssc 存在时仍是 not enabled（auto≠enabled），SSC 后端
# 会被静默跳过：ELF 不链接 libssc，设备上 service 因拿不到 sensor 而秒退。
# Debian 的 debian/rules 在 arm64 显式传 -Dssc-support=enabled，Fedora 侧必须同样显式。
SSC_DRIVER_MARKERS = ("ssc-accel", "ssc-proximity", "ssc-light", "ssc-compass")
# 构建机已装 binutils；用它的 readelf 读 DT_NEEDED，不自己解析 ELF。
SSC_NEEDED = re.compile(r"\(NEEDED\)\s+Shared library: \[(libssc\.so\.[0-9]+)\]")

# 运行时 RPM 的版本号。载荷每变一次就要换 NEVRA，已装设备才看得见这次替换；
# 增量路径（scripts/package-device-integration.py）也从这里取，两处不各写一份。
RUNTIME_VERSION = "0.2.0"
RUNTIME_RELEASE = "13"


def run(command, **kw):
    subprocess.run([str(x) for x in command], check=True, **kw)


def put(source, destination, executable=False):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        if destination.is_symlink() and os.readlink(destination) == os.readlink(source):
            return
        destination.symlink_to(os.readlink(source))
    else:
        shutil.copyfile(source, destination)
        destination.chmod(0o755 if executable else 0o644)


def rpm_package(name, payload, output, requires=(), provides=(), version="0.1.0", release="1", license_expression="MIT AND Apache-2.0 AND BSD-2-Clause-Patent AND BSD-3-Clause AND GPL-2.0-only"):
    """自有 RPM 只拥有实际载荷文件，不声明拥有整个 /usr 或系统目录。"""
    top = output / (name + "-rpmbuild")
    for folder in ("BUILD", "BUILDROOT", "SPECS", "SOURCES", "RPMS", "SRPMS"):
        (top / folder).mkdir(parents=True)
    archive = top / "SOURCES" / f"{name}-{version}.tar.gz"
    with tarfile.open(archive, "w:gz") as stream:
        stream.add(payload, arcname=f"{name}-{version}")
    paths = [p.relative_to(payload).as_posix() for p in sorted(payload.rglob("*"))
             if p.is_file() or p.is_symlink()]
    spec = top / "SPECS" / (name + ".spec")
    spec.write_text(
        "%global __os_install_post %{nil}\n"
        "%global debug_package %{nil}\n%global _build_id_links none\n"
        f"Name: {name}\nVersion: {version}\nRelease: {release}%{{?dist}}\n"
        "Summary: Piano native runtime built from locked sources\n"
        f"License: {license_expression}\n"
        f"Source0: {name}-{version}.tar.gz\n"
        + "".join("Requires: " + r + "\n" for r in requires)
        + "".join("Provides: " + r + "\n" for r in provides)
        + "\n%description\nNative Piano payload; device boot is independently verified.\n"
        "\n%prep\n%setup -q\n\n%build\n\n%install\n"
        "mkdir -p %{buildroot}\ncp -a . %{buildroot}/\n\n%files\n"
        + "".join('"/' + p.replace('%', '%%').replace('"', '\\"') + '"\n' for p in paths)
        + "\n%changelog\n", encoding="utf-8")
    run(["rpmbuild", "--define", "_topdir " + str(top), "-ba", spec])
    rpms = list((top / "RPMS").rglob("*.rpm"))
    srpms = list((top / "SRPMS").rglob("*.src.rpm"))
    if not rpms or not srpms:
        raise ValueError("rpmbuild produced no binary or source packages")
    (output / "srpms").mkdir(exist_ok=True)
    for p in rpms:
        shutil.copyfile(p, output / "rpms" / p.name)
    for p in srpms:
        shutil.copyfile(p, output / "srpms" / p.name)
    return rpms


def build_fastrpc_daemon(source, payload, build):
    """Fedora 的 fastrpc RPM 只有库；从同版上游构建 dlopen listener 的守护进程。"""
    lock = json.loads((Path(__file__).resolve().parents[1] / "sources.lock.json").read_text())["sources"]["fastrpc"]
    head = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain"], text=True).strip()
    if head != lock["commit"] or dirty:
        raise ValueError("FastRPC daemon source identity/cleanliness mismatch")
    executable = build / "adsprpcd"
    # 与上游 src/Makefile.am 的 adsprpcd_CFLAGS/LDADD 一致。共享库由 Fedora
    # 拥有，不再编译或覆盖另一套 libadsprpc/libadsp_default_listener。
    run(["gcc", "-O2", "-Wall", "-Wextra", "-I", source / "inc",
         "-DDEFAULT_DOMAIN_ID=0", "-DUSE_SYSLOG", "-DUSE_ADSP",
         source / "src/dsprpcd.c", "-ldl", "-o", executable])
    run([executable, "--help"], timeout=10)
    put(executable, payload / "usr/bin/adsprpcd", True)
    put(source / "LICENSE.txt", payload / "usr/share/licenses/piano-runtime/fastrpc-LICENSE.txt")
    return {"commit": head, "source_sha256": sha256(source / "src/dsprpcd.c"),
            "binary_sha256": sha256(executable), "listener": "libadsp_default_listener.so.1"}


def prune_matrix_owned(payload):
    """删除 RPM 矩阵已经拥有的路径，保证一个路径只有一个所有者。

    `runtime/matrix-owned-paths.txt` 与 `packages/*` 的 %files 是同一份契约；
    tests/check_package_ownership.py 会核对两边。
    """
    listing = ROOT / "runtime/matrix-owned-paths.txt"
    pruned = []
    for line in listing.read_text().splitlines():
        name = line.strip()
        if not name or name.startswith("#"):
            continue
        target = payload / name.lstrip("/")
        if target.is_symlink() or target.is_file():
            target.unlink()
            pruned.append(name)
    return sorted(pruned)


def stage_sensor_integration(sun, output):
    """准备传感器集成载荷，但不重复构建 libssc / iio-sensor-proxy。

    这两个库由 RPM 矩阵（packages/libssc、packages/iio-sensor-proxy-ssc）构建，
    补丁集与这里原先用的完全一致。再编一份会产生同名不同字节的 RPM，两个
    producer 合并进同一仓库时 DNF 直接冲突。这里只保留矩阵不负责的部分：
    piano-sensors 的 udev 规则、import/wait 辅助程序和 unit。
    """
    sensor = output / "sensor-source"
    shutil.copytree(sun / "upstream/piano-sensors-current", sensor,
                    ignore=shutil.ignore_patterns(".git"))
    applied = []
    # 上游自己的补丁在前，本仓库的在后：后者按补丁后的 importer 文本生成。
    for folder in (sun / "patches/piano-sensors", ROOT / "patches/piano-sensors"):
        for p in sorted(folder.glob("*.patch")):
            run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", p], cwd=sensor)
            applied.append({"file": p.name, "sha256": sha256(p)})
    return {
        "source": "piano-sensors",
        "packages": {
            "libssc": "built by packages/libssc at the same NEVRA",
            "iio-sensor-proxy": "built by packages/iio-sensor-proxy-ssc at the same NEVRA",
        },
        "patches": applied,
    }


def resolve_speaker_acdb(args, sun, build):
    """取得原厂 Mi_acdb_cal.acdb，核对 config/release.json 记录的两个摘要之一。

    构建机不一定有厂商 blob 树：`--speaker-acdb` 给本地文件，否则按
    `audio_topology.speaker_dap.acdb_url` 下载。.acdb 是厂商数据，不入库，
    派生出的 95 项参数随 piano-runtime 走 COPR。
    """
    import hashlib
    policy = json.loads((sun / "config/release.json").read_text())["audio_topology"]["speaker_dap"]
    allowed = set(policy["acdb_sha256"])
    if args.speaker_acdb is not None:
        path = args.speaker_acdb.resolve()
        if not path.is_file():
            raise ValueError("speaker ACDB not found: " + str(path))
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(policy["acdb_url"], timeout=300) as response:
            data = response.read()
        path = build / "Mi_acdb_cal.acdb"
        path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    if digest not in allowed:
        raise ValueError("speaker ACDB digest not in the supported set: " + digest)
    return path


def resolve_speaker_dax(args, sun, build):
    """取得原厂 dax-default.xml，核对 config/release.json 记录的摘要。

    SunUEFI 216a9635 起 build_topology() 要求 --speaker-acdb 与 --speaker-dax
    成对提供，从原厂横屏 profile 叠加 Dolby 均衡/压缩参数到 speaker-dap-config.bin。
    """
    import hashlib
    policy = json.loads((sun / "config/release.json").read_text())["audio_topology"]["speaker_dap"]
    expected = policy["dax_sha256"]
    if args.speaker_dax is not None:
        path = args.speaker_dax.resolve()
        if not path.is_file():
            raise ValueError("speaker DAX XML not found: " + str(path))
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(policy["dax_url"], timeout=300) as response:
            data = response.read()
        path = build / "dax-default.xml"
        path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected:
        raise ValueError("speaker DAX XML digest mismatch: " + digest)
    return path


def build(args):
    if platform.machine() not in ("aarch64", "arm64"):
        raise ValueError("native Fedora aarch64 builder required")
    sun, kernel, output = args.sunuefi.resolve(), args.kernel.resolve(), args.output.resolve()
    if output.exists():
        raise ValueError("choose a fresh runtime output")
    record, kernel_hash = inspect_kernel(kernel)
    output.mkdir(parents=True)
    (output / "rpms").mkdir()
    (output / "srpms").mkdir()
    sys.path.insert(0, str(sun / "tools"))
    import build_piano_runtime_helpers as runtime
    import stage_piano_ram_hardware as hardware
    import build_boot_request
    from piano_device_integration import integration_source, build_touch, stage_payload
    device_source, device_pin = integration_source(sun.parent, output, run)
    public = sun / "upstream/debian-piano-current"
    runtime.repository(public, runtime.PUBLIC_COMMIT)
    payload = output / "piano-payload"
    payload.mkdir()
    build = output / "helpers"
    build.mkdir()
    compiler = shutil.which("gcc")
    flags = [compiler, "-O2", "-Wall", "-Wextra", "-Werror"]
    touch, touch_proof = runtime.derive_touch_source(public, build)
    # piano-camerad 只由 packages/piano-camera 产出：这里再编一份同名二进制
    # 会得到同路径不同字节的 RPM，DNF 拒绝该事务。源码在构建期从 SunUEFI pin
    # 取，本地增量只有 spec 与静态拍摄补丁，证明就记这两份。
    camera_proof = {"built_by": "packages/piano-camera",
                    "sources": {name: sha256(ROOT / "packages/piano-camera" / name)
                                for name in ("piano-camera.spec",
                                             "patches/0001-still-capture-and-ancillary-lens.patch")}}
    # 笔工具只接受「能解码笔的内核」：源码里的 pen 驱动、模块配置、导出符号
    # 与固件校准都要对得上，否则内核和用户态会各报一份笔事件。源码树与 ABI
    # 的一致性由 prepare-runtime-kernel.py 在宿主侧用上游 kernel_identity 验过
    # （那一步要读生成的 Makefile，里面是宿主绝对路径，容器里不成立）。清单
    # 只记相对 SunUEFI 根的两条路径，这里拼回容器内路径再交给上游查文件级
    # 前置条件。
    sealed = json.loads((args.uapi.parent / "manifest.json").read_text())["kernel_identity"]
    if (sealed["release"], sealed["commit"]) != (record["kernel_release"], record["source_commit"]):
        raise ValueError("kernel identity belongs to a different sealed kernel")
    identity = {"commit": sealed["commit"], "release": sealed["release"],
                "source": str(sun / sealed["source"]), "build": str(sun / sealed["build"])}
    pen_files, pen_proof = runtime.build_pen_core(
        build, flags, kernel=identity, firmware_root=sun / "linux/bsp/common")
    helpers = dict(pen_files)
    bsp_sources = getattr(runtime, "BSP_SOURCES", {})
    for name, (relative, pin, destination) in (runtime.PUBLIC_SOURCES | bsp_sources).items():
        if name == "piano-camerad":
            continue
        source = (sun if name in bsp_sources else public) / relative
        if pin and sha256(source) != pin:
            raise ValueError("locked helper changed: " + name)
        entry = build / (name + "-entry.c")
        entry.write_text(runtime.entry_source(name))
        obj, exe = build / (name + ".o"), build / name
        effective = touch if name == "piano-touch-view" else source
        if name == "piano-touch-view":
            item = build_touch(runtime, build, flags, args.uapi, effective, pen_proof,
                               device_source, run, sha256)
            touch_proof.update(item)
        else:
            run([*flags, "-isystem", args.uapi / "include", "-Dmain=PianoOriginalMain", "-c", effective, "-o", obj])
            run([*flags, "-static", entry, obj, "-lm", "-o", exe])
            item = runtime.verify_elf(exe)
        run([exe, "--help"], timeout=10)
        helpers[destination] = {**item, "file": name, "mode": 0o755}
    for destination, row in helpers.items():
        # Fedora 42+ 合并 /usr/sbin；新程序使用 canonical /usr/bin。
        destination = destination.replace("usr/sbin/", "usr/bin/", 1)
        put(build / row["file"], payload / destination, row["mode"] & 0o111)

    # 原始设备服务先装入 staging，再用上游已审阅的 adapter 替换启动脚本。
    for p in (public / "rootfs/overlay/usr/lib/systemd/system").glob("piano-*.service"):
        if p.name not in ("piano-swapfile.service", "piano-hostkeys.service", "piano-usb.service"):
            put(p, payload / "usr/lib/systemd/system" / p.name)
    adapters = sun / "build/fedora-adapters"
    hardware.build(adapters, public)
    common = sun / "linux/bsp/common"
    for p in adapters.rglob("*"):
        if p.is_file() and p.name != "manifest.json":
            # 上游的 adapter 目录现在原样复制 linux/bsp/common，其中还有符号链接
            # （ucm2 的 conf.d 入口就是）。同一条路径装两次会把链接摊平成普通
            # 文件，随后 BSP 遍历写链接时撞上 FileExistsError。这类路径只从
            # BSP 树装一次，链接与权限以它为准；两份内容不一致就在这里失败，
            # 不静默挑一份。
            relative = p.relative_to(adapters)
            if (common / relative).is_file() or (common / relative).is_symlink():
                if p.read_bytes() != (common / relative).read_bytes():
                    raise ValueError("adapter differs from the BSP tree: " + str(relative))
                continue
            put(p, payload / relative, p.stat().st_mode & 0o111)
    for p in common.rglob("*"):
        if p.is_file() or p.is_symlink():
            # piano-usb.service 与 piano-linux-debug.service 抢同一个 UDC。
            # 后者先绑定 a600000.ssusb，usb0 与 NM profile 都归它；前者再建
            # 自己的 gadget 只会拿到 Permission denied，每次开机留一个 failed
            # unit。BSP 的这份和它的 udev 规则一起跳过，不装第二份。
            if p.name in ("piano-usb.service", "79-piano-usb.rules", "usb-network"):
                continue
            put(p, payload / p.relative_to(sun / "linux/bsp/common"), p.stat().st_mode & 0o111)
    integration_proof = stage_payload(device_source, device_pin, payload, touch_proof,
                                      camera_proof, put, sha256, args.finger_config_dir)
    for name in ("cpufreq-start", "pstore-save"):
        put(public / "rootfs/overlay/usr/lib/piano" / name, payload / "usr/lib/piano" / name, True)
    put(Path(shutil.which("busybox")), payload / "usr/lib/piano/busybox", True)

    # Firmware belongs to packages/xiaomi-piano-firmware. Copying the same
    # tree here produced a second owner for 99 paths (three of them with
    # different bytes) and DNF aborted the clean-rootfs transaction. Only the
    # AudioReach topology is built here, because the firmware package does not
    # generate it. The source is SunUEFI's own m4, which includes the shared
    # speaker and microphone graphs and adds the DisplayPort playback path;
    # the helper also checks the product against its recorded sha256.
    speaker_acdb = resolve_speaker_acdb(args, sun, build)
    speaker_dax = resolve_speaker_dax(args, sun, build)
    topology = runtime.build_topology(public, sun / "upstream/audioreach-topology",
                                      build / "firmware", speaker_acdb=speaker_acdb,
                                      speaker_dax=speaker_dax)
    run(["alsatplg", "-d", topology, "-o", build / "topology-decoded.conf"])
    put(topology, payload / "usr/lib/firmware/qcom/sm8750/Xiaomi Pad 8 Pro-tplg.bin")
    # The DAP calibration is embedded in the topology blob; keep the standalone
    # file beside it so the payload can be inspected without decoding the tplg.
    dap_config = build / "firmware" / "speaker-dap-config.bin"
    put(dap_config, payload / "usr/lib/firmware/qcom/sm8750/speaker-dap-config.bin")
    topology_proof = {
        "source": ("linux/bsp/topology/piano-displayport.m4 + piano-dap.m4 + "
                   "piano-foursemi.m4 + piano-capture.m4 + piano-module.m4"),
        "sha256": sha256(topology),
        "speaker_dap": {"acdb_sha256": sha256(speaker_acdb),
                        "dax_sha256": sha256(speaker_dax),
                        "config_sha256": sha256(dap_config)},
    }
    request = build_boot_request.build(build / "boot-request", "aarch64", "gcc")
    put(build / "boot-request/piano-boot-request", payload / "usr/local/sbin/piano-boot-request", True)
    # MiPPS 认证已经在内核的 piano_mca 工作队列里完成（SunUEFI 内核序列的
    # power-piano-mipps-authentication 补丁）。上游明确不安装用户空间服务、
    # 状态文件和通知，这里不再复制第二份认证路径。
    # libssc and iio-sensor-proxy are built once, by the RPM matrix. Building
    # them here too produced a second pair with the same NEVRAs but different
    # bytes (different build host, different patch set), and merging both into
    # one DNF repository is a hard conflict. The matrix packages now carry
    # every patch this producer used, so only the sensor integration payload
    # (units, udev, import/wait helpers) stays here.
    sensor_proof = stage_sensor_integration(sun, output)
    fastrpc_proof = build_fastrpc_daemon(sun.parent / "fastrpc", payload, build)
    sensor = output / "sensor-source"
    integration = output / "piano-sensors"
    shutil.copytree(sensor / "piano-sensors", integration)
    # importer 与 unit 使用同一份已应用包装补丁的仓库副本。
    for name in ("piano-sensors-import", "piano-sensors-lp-table", "piano-sensors-wait"):
        put(integration / name, payload / "usr/libexec/piano-sensors" / name, True)
    for name in ("adsprpcd-sensorspd.service", "piano-sensors-import.service"):
        put(integration / "debian" / ("piano-sensors." + name), payload / "usr/lib/systemd/system" / name)
    # Fedora merged-usr 的 canonical 路径；不要依赖 Debian 的 /usr/sbin 布局。
    # RestartPreventExitStatus=32 是 fastrpc 上游 v1.0.8 之后那两条 EBUSY 修复
    # 的另一半。dsprpcd.c 现在遇到 AEE_EITEMBUSY（AEE_EOFFSET + 0x20，非
    # hexagon 下就是 32）会跳出重试循环退出；unit 这边如果只留 Restart=on-failure，
    # systemd 会每 5 秒把它拉起来再撞一次同样的忙状态，变成无限重启。
    dropin = payload / "usr/lib/systemd/system/adsprpcd-sensorspd.service.d/20-fedora-daemon.conf"
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text("[Service]\nExecStart=\nExecStart=/usr/bin/adsprpcd sensorspd\n"
                      "RestartPreventExitStatus=32\n")
    # 动态传感器库只存在于 vendor 分区，importer 把它们连同校准一起复制到
    # /var/lib/piano-sensors；file service 按 ADSP_LIBRARY_PATH 里的相对名
    # 解析，所以这份清单必须以 store 开头，后面接 daemon 自己的默认路径。
    library_dropin = dropin.parent / "30-adsp-library.conf"
    library_dropin.write_text(
        "[Service]\n"
        "Environment=ADSP_LIBRARY_PATH=/var/lib/piano-sensors/rfsa/adsp;"
        "/usr/share/hexagon-dsp/hexagon/v79;/usr/lib/rfsa/adsp;/usr/lib/dsp\n")
    fastrpc_proof["service_sha256"] = {
        name: sha256(payload / name) for name in (
            "usr/lib/systemd/system/adsprpcd-sensorspd.service",
            "usr/lib/systemd/system/adsprpcd-sensorspd.service.d/20-fedora-daemon.conf",
            "usr/lib/systemd/system/adsprpcd-sensorspd.service.d/30-adsp-library.conf")}
    put(integration / "debian/piano-sensors.udev", payload / "usr/lib/udev/rules.d/70-piano-sensors.rules")
    put(integration / "59-fastrpc-remoteproc.rules", payload / "etc/udev/rules.d/59-fastrpc-remoteproc.rules")
    put(integration / "iio-sensor-proxy-piano.conf", payload / "etc/systemd/system/iio-sensor-proxy.service.d/piano.conf")
    from piano_runtime_extras import build as build_extras
    extras_proof = build_extras(sun.parent, output / "extras", rpm_package, put, sha256, run)
    for p in (output / "extras/rpms").glob("*.rpm"):
        shutil.copyfile(p, output / "rpms" / p.name)
    for p in (output / "extras/srpms").glob("*.src.rpm"):
        shutil.copyfile(p, output / "srpms" / p.name)
    # 上游的现行架构是标准 modalias：stage_piano_ram_hardware 的 removed_paths
    # 删掉按子系统手动拉起驱动的 piano-*-start 与对应 unit（display、radio、
    # audio、video、camera、keyboard、cpufreq），连同 wants 链接。BSP 与
    # debian-piano overlay 里这些 unit 还在，原样装进 RPM 就成了指向不存在脚本
    # 的空壳：真机上 5 个 runtime unit 全部 203/EXEC。这里用上游自己的清单删一遍，
    # 不在 Fedora 侧维护第二套“哪些 unit 过时”的判断。
    removed_upstream = []
    for relative in hardware.removed_paths(payload):
        target = payload / relative
        if target.is_file() or target.is_symlink():
            target.unlink()
            removed_upstream.append(relative)
    # Drop every path the RPM matrix already owns. The matrix is the release
    # artifact for configs, services, calibration data and the xiaomi boot
    # helpers; a second owner here made DNF abort the clean-rootfs transaction.
    pruned = prune_matrix_owned(payload)
    provenance = {"status": "FEDORA_RUNTIME_BUILT_NOT_DEVICE_VERIFIED",
                  "kernel_release": record["kernel_release"], "kernel_manifest_sha256": kernel_hash,
                  "touch": touch_proof, "camera": camera_proof, "boot_request": request,
                  "audio_topology": topology_proof,
                  "sensor_sources": sensor_proof, "fastrpc_daemon": fastrpc_proof,
                  "extras": extras_proof,
                  "integration": integration_proof, "pruned_matrix_owned": pruned,
                  "removed_upstream_paths": removed_upstream, "device_tested": False}
    dest = payload / "usr/share/piano-provenance/fedora-runtime.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(provenance, indent=2) + "\n")
    # Release 2：adsprpcd 跟到 fastrpc `development`（v1.0.8 之后的两条 EBUSY
    # 修复），dropin 加上 RestartPreventExitStatus=32。已装设备的 0.2.0-1 里
    # dropin 没有这一行，同 NEVRA 不同字节会让 dnf 认成「已是最新」装不上。
    # Release 3：importer 每次启动校验 sensors store 并在损坏时重建，动态库
    # 导入 /var/lib/piano-sensors/rfsa/adsp，dropin 只经由 30-adsp-library.conf
    # 暴露路径。同样必须换 NEVRA，否则装过 0.2.0-2 的设备拿不到新 importer。
    # Release 4：按上游 removed_paths 去掉过时的 piano-*-start 与 unit，载荷
    # 字节变了，同样换 NEVRA。
    # Release 5：SunUEFI 换到 4ef8740 之后载荷又变了：piano-touch-view 接到
    # Focus Pen 事实，pen-bluetooth 与 piano-pen-offline 跟着上游改，另有一批
    # unit 与 udev 规则按上游 removed_paths 退场、相机规则改由矩阵提供。已装
    # 设备的 0.2.0-4 与这份载荷同 NEVRA 不同字节，不换 NEVRA 就装不上去。
    # Release 7：删掉 MiPPS 用户态认证服务，认证只由内核的
    # power-piano-mipps-authentication 补丁完成；载荷少了二进制、unit 与 udev
    # 规则，同样换 NEVRA。
    # Release 8：触控 uinput 改成 BUS_SPI + 0603:6532 + BSP 名字，与笔进同一
    # LIBINPUT_DEVICE_GROUP；补 ABS_MT_TOUCH_MINOR；掌托按槽上报 MT_TOOL_PALM。
    # Release 9：跟到 SunUEFI edcf272，扬声器拓扑改由原厂 ACDB 派生的 DAP 配置
    # 生成，tplg 与 speaker-dap-config.bin 的字节都变了，必须换 NEVRA。
    # Release 10：手指矩阵与笔解码改由内核 0399／0432 完成，上游删掉
    # touch-input 与 pen-bluetooth，piano-touch.service 只剩 BlueZ 笔初始化。
    # 载荷里少两个启动器与 piano-pen-offline 以外的笔工具，必须换 NEVRA。
    # Release 11：跟到 SunUEFI v1.0.0，内核 abi_epoch 变化让 provenance 的
    # kernel_release 与 camera spec 摘要都变了，必须换 NEVRA。
    # Release 13：跟到 SunUEFI 216a9635，拓扑合入 FourSemi 保护 + dax-default.xml
    # 原厂横屏 Dolby 均衡压缩 + 双侧边麦立体声原厂降噪，并新增 WirePlumber 的
    # dap-playback-level.lua 预增益联动脚本与新版 50-piano-audio.conf。
    rpm_package("piano-runtime", payload, output,
                version=RUNTIME_VERSION, release=RUNTIME_RELEASE,
                # pen-control.py talks to BlueZ over Gio/GLib; without python3-gobject
                # piano-touch.service exits on import and the pen never initializes.
                requires=("python3", "python3-evdev", "python3-gobject", "busybox", "kmod", "util-linux", "fastrpc >= 1.0.8",
                          "libadsp_default_listener.so.1()(64bit)", "qrtr", "rmtfs", "tqftpserv", "alsa-utils",
                          # piano-sensors-import reads the Android odm/vendor EROFS
                          # images with dump.erofs; without it the import fails and
                          # adsprpcd-sensorspd never starts.
                          "erofs-utils",
                          # The sensor libraries now come from the RPM matrix only.
                          "libssc", "iio-sensor-proxy"))
    provenance["rpms"] = {p.name: {"sha256": sha256(p), "bytes": p.stat().st_size}
                          for p in (output / "rpms").glob("*.rpm")}
    provenance["srpms"] = {p.name: {"sha256": sha256(p), "bytes": p.stat().st_size}
                           for p in (output / "srpms").glob("*.src.rpm")}
    (output / "manifest.json").write_text(json.dumps(provenance, indent=2) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--finger-config-dir", type=Path, required=True,
                    help="私有完整原厂 piano_nova_{csot,boe}_thp_config.ini 目录；精简笔配置不能替代")
    for name in ("sunuefi", "kernel", "uapi", "output"):
        ap.add_argument("--" + name, type=Path, required=True)
    ap.add_argument("--speaker-acdb", type=Path,
                    help="原厂 Mi_acdb_cal.acdb；不给就按 config/release.json 的 acdb_url 下载")
    ap.add_argument("--speaker-dax", type=Path,
                    help="原厂 dax-default.xml；不给就按 config/release.json 的 dax_url 下载")
    build(ap.parse_args())


if __name__ == "__main__":
    main()
