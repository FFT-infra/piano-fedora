#!/usr/bin/env python3
"""用没有 Python 的模拟 Fedora 容器执行镜像 workflow 的 RPM 安装入口。"""

import hashlib
import base64
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import piano_sparse
from piano_artifacts import uefi_patch_identities

# artifact 名由 product.json 的 releasever 派生，测试跟着产品走而不是抄一份。
RELEASEVER = json.loads((ROOT / "product.json").read_text())["target"]["releasever"]
ROOTFS_GNOME = f"rootfs-{RELEASEVER}-gnome"
ROOTFS_KDE = f"rootfs-{RELEASEVER}-kde"
ROOT_IMAGE_GNOME = f"root-image-{RELEASEVER}-gnome"
ROOT_IMAGE_KDE = f"root-image-{RELEASEVER}-kde"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def check_mesa(root):
    mesa = module("mesa_builder", ROOT / "scripts/build-fedora-mesa.py")
    spec, srpm, top = root / "mesa.spec", root / "mesa.src.rpm", root / "rpmbuild"
    with patch.object(mesa, "run") as dnf:
        mesa.install_build_dependencies(spec, srpm, top)
        args = tuple(map(str, dnf.call_args.args))
        # spec 提供本机条件依赖；SRPM 继续提供冻结的动态 Rust crate 依赖。
        assert "--spec" in args, "native spec build requirements were omitted"
        assert args[args.index("--spec") + 1] == str(spec), args
        assert args[args.index("--srpm") + 1] == str(srpm), args
        assert "_topdir " + str(top) in args, args
    # 补丁版靠改名压过官方版：改 Name、给六个运行时子包补
    # Provides/Obsoletes/Conflicts，并把 %autosetup 的 -n 指回 tarball
    # 解出来的目录名。不用 epoch。
    subpackages = "".join(f"%package {sub}\nSummary:        {sub}\n" for sub in mesa.REPLACES)
    synthetic = ("Name:           mesa\nVersion:        26.2.3\nRelease:        %autorelease\n"
                 "%autosetup -n %{name}-%{ver} -p1\n" + subpackages
                 + "\n%description\nmesa\n")
    with patch.object(mesa, "SPEC_SHA256", hashlib.sha256(synthetic.encode()).hexdigest()):
        adapted = mesa.adapt_spec(synthetic.encode())
    assert "Name:           mesa-piano\n" in adapted, adapted
    assert "%autosetup -n mesa-%{ver} -p1\n" in adapted, adapted
    assert "Epoch:" not in adapted
    for sub, fedora in mesa.REPLACES.items():
        assert f"Provides:       {fedora} = %{{version}}-%{{release}}\n" in adapted, adapted
        # 桌面 environment 按名字提 mesa-dri-drivers 这类成员时，只有 Obsoletes
        # 能把请求引到这里；少了这一行，rootfs 事务直接 conflicting requests。
        assert f"Obsoletes:      {fedora} < %{{version}}-%{{release}}\n" in adapted, adapted
        assert f"Conflicts:      {fedora}%{{?_isa}}\n" in adapted, adapted
    assert set(mesa.PACKAGES) == {f"mesa-piano-{sub}" for sub in mesa.REPLACES}
    # 少一个子包锚点就必须停：没有替代声明的包既压不住官方版，也会装出两份。
    broken = synthetic.replace("%package vulkan-drivers\n", "")
    try:
        with patch.object(mesa, "SPEC_SHA256", hashlib.sha256(broken.encode()).hexdigest()):
            mesa.adapt_spec(broken.encode())
    except ValueError as error:
        assert "layout" in str(error), error
    else:
        raise AssertionError("a spec without a runtime subpackage was accepted")
    header = bytearray(64)
    header[:5] = b"\x7fELF\x02"
    struct.pack_into("<H", header, 18, 183)
    data = bytes(header) + struct.pack("<Q", 0xffff44050001) + b"Adreno (TM) 830v1\0"
    library = root / "usr/lib64"
    library.mkdir(parents=True)
    for name in (mesa.GALLIUM, "libvulkan_freedreno.so"):
        (library / name).write_bytes(data)
    assert len(mesa.driver_proof(root)) == 2
    (library / mesa.GALLIUM).write_bytes(data.replace(
        struct.pack("<Q", 0xffff44050001), struct.pack("<Q", 0xffff44050000)))
    try:
        mesa.driver_proof(root)
    except ValueError as error:
        assert "lacks" in str(error)
    else:
        raise AssertionError("a generic A830 device table was accepted for piano")


def check_bundle(root, verifier=ROOT / "scripts/verify-bundle.py"):
    bundle = module("bundle_verifier", verifier)
    root.mkdir()
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    write = lambda name, value: (root / name).write_text(json.dumps(value))
    # 4096 的整数倍：bundle 自带的 sparse 必须能编码回同一份封存镜像。
    raw = b"verified fixture raw bytes".ljust(4096, b"\0")
    for name in ("sunuefi_esp.img", "SunUEFI-piano.img", "pianoroot.f2fs.img.zst"):
        (root / name).write_bytes(b"fixture")
    # 各档共用的 initramfs 归档；它是平台资产，bundle 缺了就不完整。
    (root / "initramfs.tar.zst").write_bytes(b"fixture")
    write("kernel-manifest.json", {"kernel_release": "fixture"})
    kernel = digest(root / "kernel-manifest.json")
    identity = {"kernel_release": "fixture", "kernel_manifest_sha256": kernel}
    for name in ("runtime", "initramfs"):
        write(name + "-manifest.json", identity)
    write("mesa-manifest.json", {"status": "FEDORA_MESA_BUILT_NOT_DEVICE_VERIFIED",
                                   "releasever": "45", "chip_id": "0xffff44050001"})
    write("ffmpeg-manifest.json", {"status": "FEDORA_FFMPEG_BUILT_NOT_DEVICE_VERIFIED",
                                   "releasever": "45", "arch": "aarch64",
                                   "decoders": {"h264_v4l2m2m": " V..... h264_v4l2m2m",
                                                "hevc_v4l2m2m": " V..... hevc_v4l2m2m"}})
    write("rootfs-manifest.json", {**identity, "releasever": "45", **{name + "_manifest_sha256": digest(root / (name + "-manifest.json"))
                                                for name in ("runtime", "mesa", "ffmpeg")}})
    # esp-manifest.json 由上游 package_release.py 产出；默认 BLS 布局，内核、
    # initramfs 与板级 DTB 分放在 /linux/<release>/，入口是 systemd-boot。
    write("esp-manifest.json", {"kernel_manifest_sha256": kernel, "boot_layout": "bls",
          "esp_files": ["/linux/fixture/linux", "/linux/fixture/initrd",
                        "/linux/fixture/board.dtb", "/loader/entries/linux-fixture.conf",
                        "/EFI/systemd/systemd-bootaa64.efi", "/EFI/BOOT/BOOTAA64.EFI",
                        "/loader/loader.conf"],
          "files": {
              "esp.img": {"sha256": digest(root / "sunuefi_esp.img"),
                           "bytes": (root / "sunuefi_esp.img").stat().st_size},
              "SunUEFI-piano.img": {"sha256": digest(root / "SunUEFI-piano.img"),
                                         "bytes": (root / "SunUEFI-piano.img").stat().st_size},
          }})
    proof = {key: True for key in ("file_content_checked", "numeric_owner_checked", "mode_checked", "symlink_targets_checked",
                                   "hardlink_groups_checked", "mtime_checked", "xattr_checked", "fsck_read_only", "fsck_ran_unmounted")}
    proof.update(fsck_exit=0, fsck_changed_image=False, xattr_read_errors_ignored=False, selinux_labels=1)
    image = {"status": "IMAGE_VERIFIED", "format": "raw-f2fs", "label": "PIANOROOT", "verify": proof,
             "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
             **{name + "_manifest_sha256": digest(root / (name + "-manifest.json"))
                for name in ("rootfs", "kernel", "runtime", "mesa", "ffmpeg", "initramfs")}}
    write("root-image-manifest.json", image)
    # bundle 自带一份与封存镜像相同的 sparse；verify-bundle 会把它解码比对。
    (root / "pianoroot.raw").write_bytes(raw)
    piano_sparse.encode(root / "pianoroot.raw", root / "pianoroot.f2fs.sparse.img")
    (root / "pianoroot.raw").unlink()
    write("source-runs.json", {"kernel_run": "fixture", "uefi_run": "12345"})
    # Android 侧引导助手模块。ZIP 要带 fd/app/shim，清单要绑定同一份产品。
    module_names = ("module.prop", "payload/selector.bin", "payload/fd.bin",
                    "payload/app.bin", "payload/shim.bin")
    with zipfile.ZipFile(root / "sunuefi-module.zip", "w") as archive:
        for name in module_names:
            archive.writestr(name, "fixture " + name)
    write("module-manifest.json", {
        "artifact_kind": "android-product-module",
        "zip_sha256": digest(root / "sunuefi-module.zip"),
        "same_product": {"product_sha256": digest(root / "SunUEFI-piano.img")}})
    source = json.loads((ROOT / "sources.lock.json").read_text())["sources"]["sunuefi"]["commit"]
    uefi = {"schema_version": 1, "run_id": "12345", "workflow": ".github/workflows/build-uefi.yml",
            "producer_commit": "1" * 40, "sunuefi_commit": source,
            "project_source_sha256": uefi_patch_identities(ROOT),
            "product": {"sha256": digest(root / "SunUEFI-piano.img"),
                        "bytes": (root / "SunUEFI-piano.img").stat().st_size},
            "evidence": {"kind": "successful-actions-build-log", "log_sha256": "2" * 64}}
    # 交付包绑定的 UEFI 项目补丁要能在 uefi-source.json 里查到，否则 bundle
    # 可以拿一个新的 product 配旧的来源清单。
    uefi_sources = {"patches/uefi-ufs/series.json",
                    "patches/uefi-ufs/0001-ufs-power-resume-retry.patch"}
    assert uefi_sources <= set(uefi["project_source_sha256"]), "UEFI handoff patches are not bound to the product"
    write("uefi-source.json", uefi)

    def verify(data=raw):
        with patch.object(bundle.subprocess, "Popen") as spawn:
            process = spawn.return_value.__enter__.return_value
            process.stdout, process.wait.return_value = io.BytesIO(data), 0
            value = bundle.verify(root)
            spawn.assert_called_once()
            return value

    assert verify()["device_tested"] is False
    for changed in ({"sunuefi_commit": "0" * 40}, {"run_id": "12346"},
                    {"product": {"sha256": "0" * 64, "bytes": 7}},
                    {"project_source_sha256": {}},
                    {"project_source_sha256": {key: value for key, value in uefi["project_source_sha256"].items()
                                                if key not in uefi_sources}},
                    {"project_source_sha256": {**uefi["project_source_sha256"],
                                               "patches/uefi-ufs/series.json": "0" * 64}},
                    {"project_source_sha256": {**uefi["project_source_sha256"],
                                               "patches/uefi-ufs/0001-ufs-power-resume-retry.patch": "0" * 64}}):
        write("uefi-source.json", {**uefi, **changed})
        try:
            verify()
        except ValueError:
            pass
        else:
            raise AssertionError("bundle accepted a foreign UEFI source, run, patch set or image")
    write("uefi-source.json", uefi)
    for name, data in (("mesa", raw), ("ffmpeg", raw), (None, b"wrong raw image payload")):
        write("root-image-manifest.json", {**image, **({name + "_manifest_sha256": "0" * 64} if name else {})})
        try:
            verify(data)
        except ValueError:
            pass
        else:
            raise AssertionError("bundle accepted mixed component metadata or corrupted raw bytes")
    write("root-image-manifest.json", image)
    # 缺 FFmpeg 身份或解码器证明的 bundle 必须拒绝：来源闭包不能只靠 manifest 名字。
    for changed in ({"status": "FEDORA_FFMPEG_BUILT_NOT_DEVICE_VERIFIED", "arch": "x86_64"},
                    {"decoders": {"h264_v4l2m2m": " V..... h264_v4l2m2m"}}):
        write("ffmpeg-manifest.json", {"status": "FEDORA_FFMPEG_BUILT_NOT_DEVICE_VERIFIED",
                                       "releasever": "45", "arch": "aarch64",
                                       "decoders": {"h264_v4l2m2m": " V..... h264_v4l2m2m",
                                                    "hevc_v4l2m2m": " V..... hevc_v4l2m2m"},
                                       **changed})
        write("root-image-manifest.json", {**image, "ffmpeg_manifest_sha256": digest(root / "ffmpeg-manifest.json")})
        write("rootfs-manifest.json", {**identity, "releasever": "45", **{name + "_manifest_sha256": digest(root / (name + "-manifest.json"))
                                                    for name in ("runtime", "mesa", "ffmpeg")}})
        try:
            verify()
        except ValueError:
            pass
        else:
            raise AssertionError("bundle accepted an unverified FFmpeg manifest: " + str(changed))
    # FFmpeg manifest 缺失时 bundle 必须判为不完整（REQUIRED 必须含它）。
    write("ffmpeg-manifest.json", {"status": "FEDORA_FFMPEG_BUILT_NOT_DEVICE_VERIFIED",
                                   "releasever": "45", "arch": "aarch64",
                                   "decoders": {"h264_v4l2m2m": " V..... h264_v4l2m2m",
                                                "hevc_v4l2m2m": " V..... hevc_v4l2m2m"}})
    write("root-image-manifest.json", {**image, "ffmpeg_manifest_sha256": digest(root / "ffmpeg-manifest.json")})
    write("rootfs-manifest.json", {**identity, "releasever": "45", **{name + "_manifest_sha256": digest(root / (name + "-manifest.json"))
                                                for name in ("runtime", "mesa", "ffmpeg")}})
    saved = (root / "ffmpeg-manifest.json").read_bytes()
    (root / "ffmpeg-manifest.json").unlink()
    try:
        verify()
    except ValueError as error:
        assert "incomplete" in str(error), error
    else:
        raise AssertionError("bundle missing the FFmpeg manifest was accepted")
    (root / "ffmpeg-manifest.json").write_bytes(saved)

    # 模块 ZIP 必须与 bundle 里的产品同源：拿别的产品构建的模块，装到
    # Android 侧之后固件就和 ESP 不一致了。
    record = json.loads((root / "module-manifest.json").read_text())
    for changed in ({"same_product": {"product_sha256": "0" * 64}},
                    {"zip_sha256": "0" * 64},
                    {"artifact_kind": "installable-module"}):
        write("module-manifest.json", {**record, **changed})
        try:
            verify()
        except ValueError:
            pass
        else:
            raise AssertionError("bundle accepted a foreign module: " + str(changed))
    write("module-manifest.json", record)
    saved_zip = (root / "sunuefi-module.zip").read_bytes()
    with zipfile.ZipFile(root / "sunuefi-module.zip", "w") as archive:
        archive.writestr("module.prop", "fixture module.prop")
    write("module-manifest.json", {**record, "zip_sha256": digest(root / "sunuefi-module.zip")})
    try:
        verify()
    except ValueError as error:
        assert "lacks" in str(error), error
    else:
        raise AssertionError("a module ZIP without the fd/app/shim payload was accepted")
    (root / "sunuefi-module.zip").write_bytes(saved_zip)
    write("module-manifest.json", record)


def step_body(workflow, name):
    """取出某个 step 的 run 脚本体，缩进去掉一层。env 块在 run 之前，不混入。"""
    lines = (ROOT / workflow).read_text().splitlines()
    start = lines.index("      - name: " + name)
    run = lines.index("        run: |", start) + 1
    body = []
    for line in lines[run:]:
        if line.strip() and not line.startswith("          "):
            break
        body.append(line[10:])
    assert body, f"{name} step is empty"
    return "\n".join(body)


def executable(path, text):
    path.write_text("#!/bin/bash\nset -euo pipefail\n" + text)
    path.chmod(0o755)


GH_STUB = r'''
import json, os, re, sys
path = sys.argv[2]
workflows = json.load(open(os.environ['PIANO_GH_WORKFLOWS']))
artifacts = json.load(open(os.environ['PIANO_GH_ARTIFACTS']))
runs = json.load(open(os.environ['PIANO_GH_RUNS']))
ids = {name: 1000 + index for index, name in enumerate(sorted(workflows))}
m = re.search(r'/actions/runs/(\d+)/artifacts', path)
if m:
    rid = m.group(1)
    names = artifacts.get(rid, []) if isinstance(artifacts, dict) else artifacts
    print(json.dumps({'artifacts': [{'name': name, 'expired': False} for name in names]})); sys.exit(0)
m = re.match(r'.*/actions/runs/(\d+)$', path)
if m:
    rid = m.group(1)
    shas = json.loads(os.environ.get('PIANO_GH_SHAS', '{}'))
    print(json.dumps({'id': int(rid), 'workflow_id': ids[runs[rid]], 'status': 'completed',
                      'conclusion': 'success', 'head_sha': shas.get(rid, '')})); sys.exit(0)
m = re.match(r'.*/actions/workflows/([^/]+)/runs', path)
if m:
    wf = m.group(1)
    print(json.dumps({'workflow_runs': [{'id': 5000 + ids[wf], 'workflow_id': ids[wf],
                                         'status': 'completed', 'conclusion': 'success'}]})); sys.exit(0)
m = re.match(r'.*/actions/workflows/([^/]+)$', path)
if m:
    print(json.dumps({'id': ids[m.group(1)]})); sys.exit(0)
raise SystemExit('unexpected gh path: ' + path)
'''


def resolve_step_env(root, workflows, artifacts, runs):
    """构造跑 resolve step 所需的环境：PATH 带 gh 桩，fixture 指向临时文件。"""
    binary = root / "bin"
    binary.mkdir(parents=True, exist_ok=True)
    executable(binary / "gh", 'exec python3 "$PIANO_GH_STUB" "$@"\n')
    (root / "gh_stub.py").write_text(GH_STUB)
    (root / "workflows.json").write_text(json.dumps(workflows))
    (root / "artifacts.json").write_text(json.dumps(artifacts))
    (root / "runs.json").write_text(json.dumps(runs))
    output = root / "github-output"
    output.write_text("")
    env = {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"],
           "PIANO_GH_STUB": str(root / "gh_stub.py"),
           "PIANO_GH_WORKFLOWS": str(root / "workflows.json"),
           "PIANO_GH_ARTIFACTS": str(root / "artifacts.json"),
           "PIANO_GH_RUNS": str(root / "runs.json"),
           "GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(output)}
    return env, output


def run_resolve(root, kernel_artifact, runtime_artifact, kernel_run="", runtime_run="",
                rootfs_run="", mesa_run="", ffmpeg_run="", release_mode="false",
                desktop="gnome", rootfs_artifact=None, size_mib="", sha="", runs=None,
                artifacts=None):
    workflows = ["build-rootfs.yml", "build-kernel.yml", "build-device-runtime.yml",
                 "build-mesa.yml", "host-check.yml"]
    if artifacts is None:
        artifacts = [ROOTFS_GNOME, ROOTFS_KDE, "kernel-release-7.3.0", "kernel-sdk-7.3.0",
                     "kernel-experimental-gunyah", "piano-fedora-runtime",
                     "piano-fedora-runtime-gunyah", "piano-fedora-mesa", "piano-fedora-ffmpeg"]
    if runs is None:
        runs = {"7001": "build-kernel.yml", "7002": "build-device-runtime.yml"}
    env, output = resolve_step_env(root, workflows, artifacts, runs)
    env.update(DESKTOP=desktop,
               ROOTFS_ARTIFACT="" if rootfs_artifact is None else rootfs_artifact,
               SIZE_MIB=size_mib, KERNEL_ARTIFACT=kernel_artifact,
               RUNTIME_ARTIFACT=runtime_artifact,
               KERNEL_RUN=kernel_run, RUNTIME_RUN=runtime_run,
               ROOTFS_RUN=rootfs_run, MESA_RUN=mesa_run,
               FFMPEG_RUN=ffmpeg_run, RELEASE_MODE=release_mode,
               GITHUB_SHA=sha, PIANO_GH_SHAS=json.dumps(
                   {rid: sha for rid in runs} if sha else {}))
    result = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c",
                             step_body(".github/workflows/build-image.yml", "Resolve successful input runs")],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    return result, output.read_text()


def input_digest_artifacts():
    """当前仓库状态下五条长链的 input-digest artifact 名。"""
    return {chain: subprocess.check_output(
                [sys.executable, "scripts/build-inputs.py", "--chain", chain, "--artifact-name"],
                cwd=ROOT, text=True).strip()
            for chain in ("rootfs", "kernel", "runtime", "mesa", "ffmpeg")}


def check_release_mode_binds_every_input_run(root):
    """release_mode 按输入摘要绑定每个输入 run，而不是按 commit。

    改一行文档也会换 commit，但 kernel/rootfs/runtime/mesa/ffmpeg 的输入没变，
    这时按 commit 绑定等于让五条长链白跑。这里跑真实的 resolve step：
    摘要一致即使 run 在别的 commit 上也必须接受；摘要缺失或不一致必须失败。
    """
    artifacts = [ROOTFS_GNOME, "kernel-release-7.3.0", "kernel-sdk-7.3.0",
                 "piano-fedora-runtime", "piano-fedora-mesa", "piano-fedora-ffmpeg"]
    digests = input_digest_artifacts()
    runs = {"7001": "build-kernel.yml", "7002": "build-device-runtime.yml",
            "7003": "build-rootfs.yml", "7004": "build-mesa.yml",
            "7005": "host-check.yml"}
    pin = dict(kernel_run="7001", runtime_run="7002", rootfs_run="7003",
               mesa_run="7004", ffmpeg_run="7005", release_mode="true", runs=runs)

    # 每个 run 都在别的 commit 上：摘要一致,必须接受。
    result, output = run_resolve(
        root / "other-commit", "kernel-release-7.3.0", "piano-fedora-runtime",
        sha="b" * 40, artifacts=artifacts + list(digests.values()), **pin)
    assert result.returncode == 0, result.stderr
    for key in ("rootfs_run=7003", "kernel_run=7001", "runtime_run=7002",
                "mesa_run=7004", "ffmpeg_run=7005", "input_digest_kernel=" + digests["kernel"].rsplit("-", 1)[1]):
        assert key in output, (key, output)

    # 只把 ffmpeg 的摘要换成一个旧值：必须失败,且失败点是 ffmpeg 那次解析。
    stale = dict(digests, ffmpeg="input-digest-ffmpeg-" + "0" * 64)
    per_run = {rid: artifacts + list(stale.values()) for rid in runs}
    per_run["7005"] = artifacts + [stale[c] for c in ("rootfs", "kernel", "runtime", "mesa")]
    result, _ = run_resolve(
        root / "stale-digest", "kernel-release-7.3.0", "piano-fedora-runtime",
        sha="b" * 40, artifacts=per_run, **pin)
    assert result.returncode != 0, "a run with a stale ffmpeg digest was accepted in release_mode"
    assert digests["ffmpeg"] in result.stderr, result.stderr

    # 旧 run 没有摘要 artifact(改动前产出的产物)：同样必须失败。
    per_run = {rid: artifacts + list(digests.values()) for rid in runs}
    per_run["7001"] = artifacts
    result, _ = run_resolve(
        root / "no-digest", "kernel-release-7.3.0", "piano-fedora-runtime",
        sha="b" * 40, artifacts=per_run, **pin)
    assert result.returncode != 0, "a kernel run without an input digest was accepted in release_mode"
    assert digests["kernel"] in result.stderr, result.stderr


def check_image_kernel_tiers(root):
    """实际跑 resolve step：正式档配对，旧实验选择必须拒绝。"""
    root.mkdir()
    # 正式档：不钉 run，动态解析；必须落 standard。
    result, output = run_resolve(root / "std", "kernel-release-7.3.0", "piano-fedora-runtime")
    assert result.returncode == 0, result.stderr
    assert "kernel_tier=standard" in output, output
    # 即使提供旧实验产物的完整 run，也不能混入正式构建。
    result, output = run_resolve(root / "exp", "kernel-experimental-gunyah",
                                 "piano-fedora-runtime-gunyah", "7001", "7002")
    assert result.returncode != 0, "obsolete experimental selection accepted"
    # 只放标准 artifact、却选实验档：必须失败，证明真的请求实验 artifact 而非静默回退。
    workflows = ["build-rootfs.yml", "build-kernel.yml", "build-device-runtime.yml",
                 "build-mesa.yml", "host-check.yml"]
    env, _ = resolve_step_env(root / "onlystd",
                              workflows,
                              [ROOTFS_GNOME, "kernel-release-7.3.0", "kernel-sdk-7.3.0",
                               "piano-fedora-runtime", "piano-fedora-mesa", "piano-fedora-ffmpeg"],
                              {"7001": "build-kernel.yml", "7002": "build-device-runtime.yml"})
    env.update(DESKTOP="gnome", SIZE_MIB="",
               KERNEL_ARTIFACT="kernel-experimental-gunyah",
               ROOTFS_ARTIFACT=ROOTFS_GNOME,
               RUNTIME_ARTIFACT="piano-fedora-runtime-gunyah", KERNEL_RUN="7001", RUNTIME_RUN="7002")
    result = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c",
                             step_body(".github/workflows/build-image.yml", "Resolve successful input runs")],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode != 0, "an experimental selection fell back to the standard kernel"
    # 拒绝：未知 kernel_artifact、runtime 与档位不配对、实验缺 run id。
    for kernel, runtime, krun, rrun, why in (
            ("kernel-foo", "piano-fedora-runtime", "", "", "unknown kernel artifact"),
            ("kernel-release-7.3.0", "piano-fedora-runtime-gunyah", "", "", "runtime/kernel tier mismatch"),
            ("kernel-experimental-gunyah", "piano-fedora-runtime-gunyah", "", "7002", "missing kernel run"),
            ("kernel-experimental-gunyah", "piano-fedora-runtime-gunyah", "7001", "", "missing runtime run")):
        result, _ = run_resolve(root / ("reject-" + why.replace(" ", "-")), kernel, runtime, krun, rrun)
        assert result.returncode != 0, "accepted a bad selection: " + why
    # `all` 只属于 build-rootfs 的矩阵；单档 workflow 必须拒绝，不能取第一行。
    result, _ = run_resolve(root / "reject-all", "kernel-release-7.3.0",
                            "piano-fedora-runtime", desktop="all")
    assert result.returncode != 0, "build-image expanded a whole desktop matrix"
    assert "name a single desktop" in result.stderr, result.stderr
    # 显式给别的桌面的 rootfs artifact 也必须拒绝。
    result, _ = run_resolve(root / "reject-foreign", "kernel-release-7.3.0",
                            "piano-fedora-runtime", desktop="kde",
                            rootfs_artifact=ROOTFS_GNOME)
    assert result.returncode != 0, "build-image accepted another desktop's rootfs"
    assert ROOTFS_KDE in result.stderr, result.stderr
    # 非 GNOME 档派生出自己的 artifact 与容量。
    result, output = run_resolve(root / "kde", "kernel-release-7.3.0",
                                 "piano-fedora-runtime", desktop="kde")
    assert result.returncode == 0, result.stderr
    assert f"rootfs_artifact={ROOTFS_KDE}" in output, output
    assert "desktop=kde" in output, output
    assert "size_mib=" in output, output


def make_tar(path, member, content):
    src = path.parent / (path.name + ".src")
    src.mkdir(parents=True, exist_ok=True)
    (src / member).write_text(content)
    subprocess.run(["tar", "-I", "zstd -6 -T0", "-cf", str(path), "-C", str(src), "."], check=True)


def run_bundle_resolve(root, record):
    """实际跑 bundle 的解析 step：从记录读 kernel_artifact，旧记录默认正式档。"""
    root.mkdir(parents=True)
    image = root / "build/in/image"
    image.mkdir(parents=True)
    (image / "source-runs.json").write_text(json.dumps(record))
    (root / "scripts").symlink_to(ROOT / "scripts")
    binary = root / "bin"
    binary.mkdir()
    executable(binary / "gh", 'exec python3 "$PIANO_GH_STUB" "$@"\n')
    (root / "gh_stub.py").write_text(GH_STUB)
    (root / "workflows.json").write_text(json.dumps(["build-kernel.yml"]))
    (root / "artifacts.json").write_text(json.dumps(
        ["kernel-release-7.3.0", "kernel-experimental-gunyah"]))
    (root / "runs.json").write_text(json.dumps({"7001": "build-kernel.yml"}))
    output = root / "github-output"
    output.write_text("")
    env = {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"],
           "PIANO_GH_STUB": str(root / "gh_stub.py"),
           "PIANO_GH_WORKFLOWS": str(root / "workflows.json"),
           "PIANO_GH_ARTIFACTS": str(root / "artifacts.json"),
           "PIANO_GH_RUNS": str(root / "runs.json"),
           "GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c",
                             step_body(".github/workflows/build-bundle.yml", "Resolve the exact integrated kernel")],
                            cwd=root, env=env, capture_output=True, text=True)
    return result, output.read_text()


def check_bundle_kernel_resolution(root):
    root.mkdir()
    # 显式实验记录：新 bundle 必须拒绝。
    result, output = run_bundle_resolve(root / "exp",
                                        {"kernel_run": "7001", "kernel_artifact": "kernel-experimental-gunyah"})
    assert result.returncode != 0, "obsolete experimental bundle accepted"
    # 旧记录没有 kernel_artifact：默认正式档，保持向后兼容。
    result, output = run_bundle_resolve(root / "legacy", {"kernel_run": "7001"})
    assert result.returncode == 0, result.stderr
    assert "kernel_artifact=kernel-release-7.3.0" in output, output
    # 记录被改写成无关 artifact：必须拒绝，不能下载任意名字。
    result, _ = run_bundle_resolve(root / "bad", {"kernel_run": "7001", "kernel_artifact": "kernel-foo"})
    assert result.returncode != 0, "bundle accepted an out-of-allowlist kernel_artifact"


def check_bundle_image_binding(root):
    """The image manifest must identify the exact build-image run and desktop."""
    root.mkdir(parents=True)
    image = root / "build/in/image"
    image.mkdir(parents=True)
    record = {
        "kernel_run": "7001",
        "rootfs_run": "7002",
        "runtime_run": "7003",
        "mesa_run": "7004",
        "ffmpeg_run": "7005",
        "image_run": "7100",
        "image_source_commit": "1" * 40,
        "desktop": "gnome",
    }
    (image / "source-runs.json").write_text(json.dumps(record))
    output = root / "github-output"
    output.write_text("")
    env = {**os.environ, "ROOT_RUN": "7100", "DESKTOP": "gnome", "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c",
         step_body(".github/workflows/build-bundle.yml",
                   "Require one integrated image source record")],
        cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    env["ROOT_RUN"] = "7199"
    result = subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c",
         step_body(".github/workflows/build-bundle.yml",
                   "Require one integrated image source record")],
        cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode != 0, "bundle accepted an image record from another run"
    # 桌面档必须一致：KDE 的镜像不能配 GNOME 的 bundle 输入。
    env["ROOT_RUN"] = "7100"
    env["DESKTOP"] = "kde"
    result = subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c",
         step_body(".github/workflows/build-bundle.yml",
                   "Require one integrated image source record")],
        cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode != 0, "bundle accepted an image built for another desktop"
    assert "desktop" in result.stderr, result.stderr


def check_kernel_unpack(root):
    """实际跑 unpack step：相邻 SDK 归档不能被 glob 解进 build/kernel。"""
    root.mkdir()
    work = root / "work"
    (work / "build/in/kernel").mkdir(parents=True)
    (work / "build/in/base").mkdir(parents=True)
    (work / "build/in/runtime").mkdir(parents=True)
    (work / "build/in/mesa").mkdir(parents=True)
    (work / "build/in/ffmpeg").mkdir(parents=True)
    make_tar(work / "build/in/kernel/kernel-release-7.3.0.tar.zst", "KERNEL-MARKER", "kernel")
    make_tar(work / "build/in/kernel/kernel-sdk-7.3.0.tar.zst", "SDK-MARKER", "sdk")
    make_tar(work / "build/in/base/rootfs.tar.zst", "rootfs.txt", "root")
    make_tar(work / "build/in/runtime/runtime.tar.zst", "runtime.txt", "rt")
    make_tar(work / "build/in/mesa/mesa.tar.zst", "mesa.txt", "mesa")
    make_tar(work / "build/in/ffmpeg/ffmpeg.tar.zst", "ffmpeg.txt", "ff")
    binary = root / "bin"
    binary.mkdir()
    executable(binary / "sudo", 'exec "$@"\n')
    # 只有 checkout-sources.py 这一步被桩掉；其余 python 调用走真实解释器。
    executable(binary / "python3",
               'for arg in "$@"; do case "$arg" in *checkout-sources.py) exit 0 ;; esac; done\n'
               'exec "$PIANO_REAL_PYTHON" "$@"\n')
    env = {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"],
           "PIANO_REAL_PYTHON": sys.executable,
           "KERNEL_ARTIFACT": "kernel-release-7.3.0"}
    result = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c",
                             step_body(".github/workflows/build-image.yml", "Unpack into separate component directories")],
                            cwd=work, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (work / "build/kernel/KERNEL-MARKER").is_file(), "the kernel archive was not extracted"
    assert not (work / "build/kernel/SDK-MARKER").exists(), \
        "the SDK tar leaked into build/kernel (glob instead of exact archive)"


def check_clean_rootfs_release_entry():
    """build-rootfs must produce the audited tree, never the old base only."""
    rootfs = (ROOT / ".github/workflows/build-rootfs.yml").read_text()
    assert "scripts/build-clean-rootfs.py" in rootfs, (
        "build-rootfs.yml still invokes the unaudited base-tree generator")
    assert "scripts/build-fedora-rootfs.py" not in rootfs, (
        "the release workflow must not use the legacy base-tree backend")
    assert not (ROOT / "scripts" / "build-fedora-rootfs.py").exists(), (
        "the legacy base-tree backend was deleted; a second Fedora backend must "
        "not come back")
    assert "--rpms-dir build/local-rpms" in rootfs
    assert "piano-rpms" in rootfs
    assert "piano_rpms_run_id" in rootfs
    assert "clean-manifest.json" in rootfs
    assert 'record["status"] == "BUILT_AND_AUDITED"' in rootfs
    assert "missing_session_packages" in rootfs
    assert "usr/bin/dbus-run-session" in rootfs
    assert "usr/lib64/security/pam_systemd.so" in rootfs
    assert 'os.environ["RUNTIME_RUN"]' in rootfs
    assert 'os.environ["MESA_RUN"]' in rootfs
    assert 'os.environ["FFMPEG_RUN"]' in rootfs

    image = (ROOT / ".github/workflows/build-image.yml").read_text()
    assert "Reject a base rootfs without the session bus" in image, (
        "build-image must reject any rootfs that did not pass the clean audit")
    assert 'record["status"] == "BUILT_AND_AUDITED"' in image
    assert 'for package in ("dbus-daemon", "systemd-pam")' in image
    assert 'record["audit"]["selinux_labels"] > 0' in image
    assert 'assert mode == "enforcing"' in image
    assert 'assert not (root / ".autorelabel").exists()' in image
    assert "kernel-piano owns the module tree" in image
    assert "the clean rootfs must carry exactly the kernel-piano module" in image
    assert '"kernel-piano"' in image
    # rpm must run inside the Fedora image: the Ubuntu runner's rpm cannot
    # read the release's sqlite rpmdb and silently returns no packages.
    assert 'def fedora_rpm(' in image
    assert 'registry.fedoraproject.org/fedora:{RELEASEVER}' in image, (
        "the rpm query image must follow product.json instead of a fixed release")
    assert not re.search(r"fedora:\d+", image), "build-image still hardcodes a Fedora release"
    assert 'fedora_rpm("-qf"' in image and 'fedora_rpm("-qa")' in image
    assert 'local.get("kernel_run") == os.environ["KERNEL_RUN"]' in image
    assert 'record["audit"]["kernel_release"] == kernel["kernel_release"]' in image
    assert '"kernel_run": kernel_run' in rootfs


def check_bundle_asset_names():
    """deploy-bundle、安装器与文档必须共用一套发布文件名。"""
    bundle = (ROOT / ".github/workflows/build-bundle.yml").read_text()
    verifier = (ROOT / "scripts/verify-bundle.py").read_text()
    installer = (ROOT / "scripts/install-f2fs.py").read_text()
    updater = (ROOT / "scripts/update-f2fs.py").read_text()
    for name in ("sunuefi_esp.img", "SunUEFI-piano.img"):
        assert f"bundle/{name}" in bundle, f"build-bundle does not emit {name}"
        assert name in verifier, f"verify-bundle does not require {name}"
        assert name in installer, f"first-install installer does not read {name}"
        assert name in (ROOT / "docs/artifacts.md").read_text(), f"artifact docs omit {name}"
        assert name in (ROOT / "docs/installation.md").read_text(), f"install docs omit {name}"
    # 内核在 ESP 的 UKI 里，boot_sunuefi.img 这个名字已经退役。
    assert "test ! -e bundle/esp.img" in bundle
    assert "test ! -e bundle/boot.img" in bundle
    assert "test ! -e bundle/boot_sunuefi.img" in bundle
    # bundle 的文件集合由 scripts/release-assets.py 的成员表定义，发布时多一个
    # 文件就失败。这里核对 build-bundle 与 verify-bundle 真的产出每一份。
    loader = importlib.util.spec_from_file_location(
        "release_assets", ROOT / "scripts/release-assets.py")
    release_assets = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(release_assets)
    for name in release_assets.BUNDLE_MEMBERS + release_assets.EXCLUDED_BUNDLE_FILES:
        if name in ("SHA256SUMS", "bundle-manifest.json"):
            # 这两份由 verify-bundle.py --write-manifest 在最后写出。
            assert "--write-manifest" in bundle, (
                "build-bundle must let verify-bundle write bundle-manifest.json "
                "and SHA256SUMS")
            continue
        assert name in bundle, f"build-bundle never produces {name}"
        if name in release_assets.BUNDLE_MEMBERS:
            assert name in verifier, f"verify-bundle does not require {name}"
    assert "initramfs.tar.zst" in verifier, "verify-bundle does not require initramfs.tar.zst"
    assert 'bundle / "sunuefi_esp.img"' in updater
    assert 'bundle / "esp.img"' not in installer
    assert 'bundle / "boot.img"' not in updater


def check_esp_reproducible(tmp):
    """打包时刻不能漏进 esp.img：同一份载荷隔几秒再打一次，镜像要逐字节相同。

    package_release.py 把载荷文件的 mtime 归一，并在写入后逐个读回比对，但
    mkfs.vfat、mmd、mcopy 建 FAT 目录项时取的是当前时间。mtools 认
    SOURCE_DATE_EPOCH，所以 workflow 必须钉住它，并且带过 sudo。

    这里只管时间戳。目录项的先后跟宿主文件系统的 readdir 顺序走（上游用
    mcopy -s 整目录拷贝），换一版 runner 镜像仍可能打出文件内容相同、布局
    不同的 esp.img；release 不跨档比对 esp.img 的字节。
    """
    bundle = (ROOT / ".github/workflows/build-bundle.yml").read_text()
    step = bundle.split("Create the ESP with the Linux UKI", 1)
    assert len(step) == 2, "build-bundle no longer packages the ESP"
    body = step[1].split("- name:", 1)[0]
    assert "package_release.py" in body
    assert 'SOURCE_DATE_EPOCH: "0"' in body, (
        "the ESP packaging step does not pin SOURCE_DATE_EPOCH; each desktop "
        "would build a FAT image with its own directory timestamps")
    # 打包在 sudo 下跑，而 sudo 会清环境。只设 step 的 env 不够——第一次
    # 修复就栽在这里：step 里写了 SOURCE_DATE_EPOCH，mtools 仍然取当前时间。
    assert re.search(r'sudo env[^\n]*\n?[^\n]*SOURCE_DATE_EPOCH=\$SOURCE_DATE_EPOCH'
                     r'|sudo env[^\\]*"SOURCE_DATE_EPOCH=\$SOURCE_DATE_EPOCH"', body), (
        "the packaging step does not forward SOURCE_DATE_EPOCH through sudo")

    if not all(subprocess.run(["sh", "-c", "command -v " + tool],
                              capture_output=True).returncode == 0
               for tool in ("mkfs.vfat", "mmd", "mcopy")):
        print("SKIP: mtools not provided; ESP reproducibility probe not run")
        return
    tmp.mkdir()
    payload = tmp / "Image"
    payload.write_bytes(b"piano payload\n" * 4096)
    os.utime(payload, (315532800, 315532800))

    def build(name, epoch):
        image = tmp / name
        with image.open("xb") as stream:
            stream.truncate(16 * 1024**2)
        env = dict(os.environ)
        env.pop("SOURCE_DATE_EPOCH", None)
        if epoch is not None:
            env["SOURCE_DATE_EPOCH"] = str(epoch)
        for command in (["mkfs.vfat", "--invariant", "-S", "4096", "-F", "32",
                         "-n", "SUNUEFI_ESP", str(image)],
                        ["mmd", "-i", str(image), "::/EFI", "::/EFI/Piano",
                         "::/EFI/Piano/stable"],
                        ["mcopy", "-m", "-i", str(image), str(payload),
                         "::/EFI/Piano/stable/Image"]):
            subprocess.run(command, check=True, capture_output=True, env=env)
        return image.read_bytes()

    first = build("first.img", 0)
    # FAT 的时间戳分辨率是 2 秒；不隔开就测不出“时间漏进镜像”这种回归。
    time.sleep(2.1)
    second = build("second.img", 0)
    assert first == second, (
        "two ESP builds with the same SOURCE_DATE_EPOCH differ; the FAT "
        "directory timestamps are leaking the build time again")


def check_bundle_dtb_matches_kernel_package():
    """板级 DTB 只合成一次，ESP 镜像里的那份必须与 kernel-piano 带的逐字节相同。

    装机用前一份，内核升级用后一份。build-bundle 把包里的 DTB 交给上游打包
    工具，工具还会再做一遍主线绑定归一；没有这道门，归一一旦不再幂等，设备
    升级一次内核设备树就变了。
    """
    workflow = ".github/workflows/build-bundle.yml"
    body = step_body(workflow, "Require the ESP and kernel-piano to carry the same board DTB")
    assert '"::/linux/$release/board.dtb"' in body, "the gate does not read the DTB the ESP boots"
    assert "cmp build/esp-board.dtb build/device-root/rootfs/usr/lib/piano/board.dtb" in body, (
        "the gate does not compare the ESP DTB with the one kernel-piano ships")
    text = (ROOT / workflow).read_text()
    assert text.index("Create the ESP with the Linux UKI") \
        < text.index("Require the ESP and kernel-piano to carry the same board DTB") \
        < text.index("Assemble and verify the delivery set"), (
        "the DTB gate must run after the ESP exists and before the bundle is assembled")
    # RPM 矩阵那一侧：SunUEFI 7472073 起板级 DTB 由内核 Kbuild 直接编出在
    # build/kernel/board.dtb；这里校验并暂存，build-rpms.sh 拿到的是暂存目录。
    rpms = ".github/workflows/build-piano-rpms.yml"
    compose = step_body(rpms, "Validate and stage the Kbuild board DTB that ships with the kernel")
    assert "compose-board-dtb.py" in compose and "--kernel build/kernel" in compose, (
        "the RPM matrix does not stage the Kbuild board DTB from the kernel artifact")
    assert "compose-board-dtb.py --verify build/board-dtb" in compose, (
        "the staged board DTB is not verified before packaging")
    assert "check_bundle_overlays.py --dtb build/board-dtb/board.dtb" in compose, (
        "the staged board DTB is packaged without checking SoC thermal and board bindings")
    text = (ROOT / rpms).read_text()
    assert text.index("Compile the kernel-matched v4l2loopback") \
        < text.index("Validate and stage the Kbuild board DTB that ships with the kernel") \
        < text.index("Build the local RPM matrix in Fedora"), (
        "the board DTB step must run before building the RPM matrix")
    assert "export BOARD_DTB_DIR=/workspace/build/board-dtb" in text, (
        "build-rpms.sh is not pointed at the staged board DTB")


def check_uefi_sealer(root):
    sealer = module("uefi_sealer", ROOT / "scripts/seal-uefi-source.py")
    image = root / "uefi.img"
    root.mkdir()
    image.write_bytes(b"sealed UEFI product fixture")
    expected = json.loads((ROOT / "sources.lock.json").read_text())["sources"]["sunuefi"]["commit"]
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    good_log = "uefi\tClone\t2026-10-11T12:00:00Z sunuefi at " + expected + '\n{"sha256":"' + digest + '"}\n'

    def api(path, tamper=False):
        if "/actions/runs/" in path:
            return {"head_sha": "1" * 40}
        name = path.split("/contents/", 1)[1].split("?ref=", 1)[0]
        data = b"foreign patches" if tamper else (ROOT / name).read_bytes()
        return {"encoding": "base64", "content": base64.b64encode(data).decode()}

    def invoke(log=good_log, tamper=False):
        with patch.object(sealer.runs, "resolve", return_value="12345"), \
             patch.object(sealer.runs, "api", side_effect=lambda p: api(p, tamper)), \
             patch.object(sealer.subprocess, "check_output", return_value=log):
            return sealer.seal("owner/repo", "12345", image)

    good = invoke()
    assert good["sunuefi_commit"] == expected and good["product"]["sha256"] == digest
    for log, tamper in ((good_log.replace(expected, "0" * 40), False),
                        (good_log.replace(digest, "0" * 64), False), (good_log, True)):
        try:
            invoke(log, tamper)
        except ValueError:
            pass
        else:
            raise AssertionError("UEFI sealer accepted an unrelated checkout, image or patch producer")


def executable(path, text):
    path.write_text("#!/bin/bash\nset -euo pipefail\n" + text)
    path.chmod(0o755)


def run_workflow_step(step_file, step_name, env_extra, workflows, artifacts, runs):
    """在仓库根上实跑某个 resolve step，gh 走桩。"""
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        env, output = resolve_step_env(scratch, workflows, artifacts, runs)
        env.update(env_extra)
        result = subprocess.run(["/bin/bash", "-euo", "pipefail", "-c",
                                 step_body(step_file, step_name)],
                                cwd=ROOT, env=env, capture_output=True, text=True)
        return result, output.read_text()


def check_image_artifact_follows_the_desktop():
    """build-bundle 与 build-initramfs 的镜像 artifact 必须由桌面档派生。"""
    workflows = ["build-image.yml", "build-uefi.yml"]
    uefi_digest = subprocess.check_output(
        [sys.executable, "scripts/build-inputs.py", "--chain", "uefi", "--artifact-name"],
        cwd=ROOT, text=True).strip()
    artifacts = [ROOT_IMAGE_GNOME, ROOT_IMAGE_KDE, "uefi-product", "uefi-module", uefi_digest]
    runs = {}
    for step_file, step_name, env_key in (
            (".github/workflows/build-bundle.yml", "Resolve complete image and UEFI inputs",
             "root_image_artifact"),
            (".github/workflows/build-initramfs.yml", "Resolve the complete device root",
             "rootfs_artifact")):
        common = {"GH_TOKEN": "x", "UEFI_ARTIFACT": "uefi-product"}
        # 留空：按桌面档派生。
        result, output = run_workflow_step(
            step_file, step_name, {**common, "DESKTOP": "kde", "ROOT_IMAGE": "",
                                   "ROOT_ARTIFACT": "", "ROOT_RUN": "", "UEFI_RUN": ""},
            workflows, artifacts, runs)
        assert result.returncode == 0, (step_file, result.stderr)
        assert f"{env_key}={ROOT_IMAGE_KDE}" in output, output
        # 显式给 GNOME 的镜像却选了 KDE：必须拒绝。
        result, _ = run_workflow_step(
            step_file, step_name, {**common, "DESKTOP": "kde",
                                   "ROOT_IMAGE": ROOT_IMAGE_GNOME,
                                   "ROOT_ARTIFACT": ROOT_IMAGE_GNOME,
                                   "ROOT_RUN": "", "UEFI_RUN": ""},
            workflows, artifacts, runs)
        assert result.returncode != 0, f"{step_file} accepted another desktop's image"
        assert ROOT_IMAGE_KDE in result.stderr, result.stderr
        # `all` 只属于 build-rootfs 的矩阵。
        result, _ = run_workflow_step(
            step_file, step_name, {**common, "DESKTOP": "all", "ROOT_IMAGE": "",
                                   "ROOT_ARTIFACT": "", "ROOT_RUN": "", "UEFI_RUN": ""},
            workflows, artifacts, runs)
        assert result.returncode != 0, f"{step_file} expanded a whole desktop matrix"
        assert "name a single desktop" in result.stderr, result.stderr
    # 未指定 UEFI_RUN 时，build-bundle 必须拒绝缺少当前 uefi 输入摘要的旧 UEFI run。
    result, _ = run_workflow_step(
        ".github/workflows/build-bundle.yml", "Resolve complete image and UEFI inputs",
        {"GH_TOKEN": "x", "UEFI_ARTIFACT": "uefi-product", "DESKTOP": "kde",
         "ROOT_IMAGE": "", "ROOT_ARTIFACT": "", "ROOT_RUN": "", "UEFI_RUN": ""},
        workflows, [ROOT_IMAGE_GNOME, ROOT_IMAGE_KDE, "uefi-product", "uefi-module"], runs)
    assert result.returncode != 0, "build-bundle accepted a uefi run without current input digest"
    assert uefi_digest in result.stderr, result.stderr


def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        check_mesa(root / "mesa")
        check_bundle(root / "bundle")
        check_uefi_sealer(root / "uefi-source")
        check_image_kernel_tiers(root / "tiers")
        check_release_mode_binds_every_input_run(root / "release-binding")
        check_bundle_kernel_resolution(root / "bundle-kernel")
        check_bundle_image_binding(root / "bundle-image-binding")
        check_image_artifact_follows_the_desktop()
        check_kernel_unpack(root / "unpack")
        check_clean_rootfs_release_entry()
        check_bundle_asset_names()
        check_bundle_dtb_matches_kernel_package()
        check_esp_reproducible(root / "esp")
    print("OK: audited rootfs entry, A830v1 device tables and sealed bundle identity checks")


if __name__ == "__main__":
    main()
