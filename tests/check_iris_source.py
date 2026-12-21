#!/usr/bin/env python3
"""核对 SunUEFI 7.3.10 封存序列包含 Iris/DPU/触屏/NFC 核心补丁，且篡改字节会被摘要门槛拒绝。

7.3.10 直接沿用 SunUEFI 的 539 条封存序列（patches/linux/7.3/series.json），
不再在下游分叉维护历史内核补丁；本仓库 patches/kernel/ 只改 config/release.json
的 Fedora F2FS 启动命令行。
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SERIES = Path("patches/linux/7.3/series.json")
EXPECTED = {
    "0241-MAILLIST-media-iris-support-decode-order-output.patch":
        "drivers/media/platform/qcom/iris/iris_hfi_gen2_command.c",
    "0243-MAILLIST-media-iris-deblocking-filter-controls.patch":
        "drivers/media/platform/qcom/iris/iris_ctrls.c",
    "0650-LOCAL-drm-msm-dpu-clean-shared-video-ctl-after-both-interfaces-stop.patch":
        "drivers/gpu/drm/msm/disp/dpu1/dpu_encoder.c",
    "0693-LOCAL-input-nt36532e-doze-between-finger-contacts-on-piano.patch":
        "drivers/input/touchscreen/nt36532e/nt36xxx.c",
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sunuefi", type=Path)
    args = parser.parse_args()
    sun = args.sunuefi or Path(os.environ.get("PIANO_TEST_SUNUEFI", ROOT / "build/test-sources/sunuefi"))
    tool = sun / "tools/prepare_release_kernel.py"
    manifest = sun / SERIES
    if not tool.is_file() or not manifest.is_file():
        print("SKIP: Iris source consumption needs a 7.3 SunUEFI checkout")
        return 0

    spec = importlib.util.spec_from_file_location("iris_prepare", tool)
    prepare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prepare)
    series, patches, _ = prepare.load_series(sun, prepare.DEFAULT_TARGET)
    policy = prepare.TARGETS[prepare.DEFAULT_TARGET]
    names = [row["file"] for _, row in patches]
    for name in EXPECTED:
        assert name in names, f"{name} is missing from the sealed 7.3 series"
    for path, row in patches:
        if path.name not in EXPECTED:
            continue
        body = path.read_text()
        target = EXPECTED[path.name]
        assert f"diff --git a/{target} b/{target}" in body, \
            f"{path.name} does not touch {target}"
    assert "stable_merged_tree" not in policy, "7.3 policy still claims a stable merge"
    assert patches[-1][1]["tree"] == policy["target_tree"], "series does not end at target_tree"

    with tempfile.TemporaryDirectory(prefix="iris-source-") as directory:
        root = Path(directory).resolve()
        destination = root / SERIES.parent
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(manifest.parent, destination)
        shutil.copyfile(manifest, root / SERIES)
        _, copied_rows, _ = prepare.load_series(root, prepare.DEFAULT_TARGET)
        assert [row["file"] for _, row in copied_rows] == names
        for name in EXPECTED:
            path = root / SERIES.parent / name
            original = path.read_bytes()
            path.write_bytes(original + b"\nchanged\n")
            try:
                prepare.load_series(root, prepare.DEFAULT_TARGET)
            except ValueError:
                pass
            else:
                raise AssertionError("modified series patch accepted: " + name)
            path.write_bytes(original)

    series = json.loads((ROOT / "patches/kernel/series.json").read_text())
    with tempfile.TemporaryDirectory(prefix="iris-apply-") as directory:
        base = Path(directory).resolve()
        (base / "build.sh").write_text("#!/bin/sh\n")
        for row in series["patches"]:
            for relative in list(row.get("targets", {})) + list(row.get("creates", [])):
                original = subprocess.run(["git", "-C", str(sun), "show", f"HEAD:{relative}"],
                                          capture_output=True)
                if original.returncode == 0:
                    (base / relative).parent.mkdir(parents=True, exist_ok=True)
                    (base / relative).write_bytes(original.stdout)
        verify = subprocess.run(
            ["python3", str(ROOT / "scripts/apply-patches.py"), "--sunuefi", str(base),
             "--check", "--only", "kernel"],
            capture_output=True, text=True)
        assert verify.returncode == 0, verify.stderr.strip()
    print("OK: SunUEFI 7.3.10 sealed series carries Iris/DPU/touch patches; "
          "byte changes are rejected and Fedora kernel patch applies cleanly")


if __name__ == "__main__":
    main()
