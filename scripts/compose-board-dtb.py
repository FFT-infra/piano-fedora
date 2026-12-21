#!/usr/bin/env python3
"""校验并导出随 kernel-piano 发布的 Kbuild 板级 DTB，或核对已导出的产物。

    compose-board-dtb.py --sunuefi build/sources/sunuefi --kernel build/kernel \\
        --output build/board-dtb
    compose-board-dtb.py --verify build/board-dtb

SunUEFI 7472073 起，启动镜像与内核包统一使用 Kbuild 编译的静态 Piano 设备树
（qcom/sm8750-xiaomi-piano.dtb，随 build-kernel 产出在 kernel/board.dtb），不再由
外部 overlay 合成。本脚本核对 kernel/board.dtb 与 kernel/manifest.json 的一致性、
完整 FDT 结构、compatible 与无内置 bootargs、以及 SoC 温区与降频设备绑定，再将
board.dtb 与 board-dtb.json 导出给 kernel-piano RPM 与 build-bundle。
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

DTB_NAME = "board.dtb"
MANIFEST_NAME = "board-dtb.json"
STATUS = "BOARD_DTB_COMPOSED_NOT_DEVICE_VERIFIED"
FDT_MAGIC = b"\xd0\x0d\xfe\xed"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def is_complete_fdt(data):
    return len(data) >= 40 and data[:4] == FDT_MAGIC and int.from_bytes(data[4:8], "big") == len(data)


def thermal_bindings(tree, handles):
    """每个温区都要接上传感器，每条降频映射都要指向能降频的设备。"""
    def target(value):
        if len(value) < 4:
            return None
        return handles.get(int.from_bytes(value[:4], "big"))

    zones = [path for path in tree if path.startswith("/thermal-zones/") and path.count("/") == 2]
    maps = [path for path in tree if path.startswith("/thermal-zones/") and "/cooling-maps/" in path]
    for zone in zones:
        sensor = target(tree[zone].get("thermal-sensors", b""))
        if sensor is None or "#thermal-sensor-cells" not in tree[sensor]:
            raise ValueError(f"thermal zone {zone} has no sensor provider")
    for entry in maps:
        device = target(tree[entry].get("cooling-device", b""))
        if device is None or "#cooling-cells" not in tree[device]:
            raise ValueError(f"cooling map {entry} does not reach a cooling device")
    if not maps:
        raise ValueError("board DTB binds no cooling device to a thermal zone")
    return {"zones": len(zones), "cooling_maps": len(maps)}


def compose(sunuefi, kernel, output, kernel_source=None):
    kernel_manifest_path = kernel / "manifest.json"
    kernel_manifest = json.loads(kernel_manifest_path.read_text())
    commit = kernel_manifest.get("source_commit")
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("kernel manifest lacks a valid source_commit")
    board = kernel / DTB_NAME
    if not board.is_file():
        raise ValueError(f"kernel artifact lacks Kbuild board DTB: {board}")
    data = board.read_bytes()
    if not is_complete_fdt(data):
        raise ValueError("kernel board DTB is not a complete flattened device tree")
    actual_sha = hashlib.sha256(data).hexdigest()
    dtb_meta = kernel_manifest.get("dtb")
    if not isinstance(dtb_meta, dict) or dtb_meta.get("sha256") != actual_sha:
        raise ValueError("kernel board DTB differs from kernel manifest dtb.sha256")
    if dtb_meta.get("bytes") is not None and dtb_meta.get("bytes") != len(data):
        raise ValueError("kernel board DTB length differs from kernel manifest")

    sys.path.insert(0, str(sunuefi / "tools"))
    from fdt import fdt_info, read_fdt

    info = fdt_info(board)
    if info["compatible"] != ["xiaomi,piano", "qcom,sm8750"] or info["chosen_bootargs"]:
        raise ValueError("expected a Piano Kbuild DTB without embedded boot arguments")
    parsed = read_fdt(data)
    thermal = thermal_bindings(parsed["tree"], parsed["phandles"])

    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(board, output / DTB_NAME)
    manifest = {
        "status": STATUS,
        "source": "kbuild",
        "sha256": actual_sha,
        "bytes": len(data),
        "compatible": info["compatible"],
        "kernel_source": {
            "kernel_commit": commit,
            "kernel_release": kernel_manifest.get("kernel_release"),
        },
        "thermal": thermal,
    }
    (output / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def verify(directory):
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    data = (directory / DTB_NAME).read_bytes()
    if manifest.get("status") != STATUS:
        raise ValueError(f"{directory / MANIFEST_NAME} is not a board DTB manifest")
    if manifest.get("sha256") != hashlib.sha256(data).hexdigest() or manifest.get("bytes") != len(data):
        raise ValueError(f"{directory / DTB_NAME} differs from its manifest")
    if not is_complete_fdt(data):
        raise ValueError(f"{directory / DTB_NAME} is not a complete flattened device tree")
    source = manifest.get("kernel_source")
    if not isinstance(source, dict) or not re.fullmatch("[0-9a-f]{40}", str(source.get("kernel_commit"))):
        raise ValueError(f"{directory / MANIFEST_NAME} records no kernel source; "
                         "the tree was exported without kernel provenance")
    thermal = manifest.get("thermal")
    if not isinstance(thermal, dict) or int(thermal.get("cooling_maps", 0)) < 1:
        raise ValueError(f"{directory / MANIFEST_NAME} records no thermal cooling maps")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sunuefi", type=Path, help="锁定的 SunUEFI checkout")
    mode.add_argument("--verify", type=Path, metavar="DIR", help="只核对 DIR 里已导出的产物")
    parser.add_argument("--kernel", type=Path, help="内核产物目录，带 manifest.json 与 board.dtb")
    parser.add_argument("--kernel-source", type=Path, help="兼容旧参数（Kbuild DTB 不再需要源码合成）")
    parser.add_argument("--output", type=Path, help="输出目录")
    args = parser.parse_args(argv)
    try:
        if args.verify:
            manifest = verify(args.verify)
        else:
            if None in (args.kernel, args.output):
                parser.error("--sunuefi needs --kernel and --output")
            manifest = compose(args.sunuefi.resolve(), args.kernel.resolve(),
                               args.output, args.kernel_source)
    except (OSError, ValueError, KeyError) as exc:
        print(f"compose-board-dtb: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
