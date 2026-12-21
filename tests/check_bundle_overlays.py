#!/usr/bin/env python3
"""核对 Kbuild 编译出来的 Piano 板级 DTB 保留了关键硬件节点与温区绑定。

    check_bundle_overlays.py                   # 离线校验工具与 DTS 源码特征
    check_bundle_overlays.py --dtb board.dtb   # 检查真实 Kbuild 产出的 board.dtb（RPM 矩阵 job 用）
"""

import argparse
import os
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
SUN = Path(os.environ.get("PIANO_TEST_SUNUEFI", ROOT / "build/test-sources/sunuefi"))


def check_dtb(board_path, sun):
    sys.path.insert(0, str(sun / "tools"))
    from fdt import fdt_info, read_fdt

    info = fdt_info(board_path)
    assert info["compatible"] == ["xiaomi,piano", "qcom,sm8750"], info
    assert not info["chosen_bootargs"], info
    parsed = read_fdt(board_path.read_bytes())
    tree, handles = parsed["tree"], parsed["phandles"]
    cells = lambda value: struct.unpack(">" + "I" * (len(value) // 4), value)

    # 256 MiB 连续内存池：缺它会导致显示与多媒体分配失败。
    cma = tree.get("/reserved-memory/linux,cma", {})
    assert cma.get("size") == struct.pack(">II", 0, 0x10000000), cma
    # 电池与双电芯电量计、键盘、NFC、DIO4485、LLCC、UFS。
    assert tree.get("/battery", {}).get("compatible") == b"xiaomi,piano-battery\0"
    assert any(p.get("compatible") == b"nanosic,wn8030-piano\0" for p in tree.values())
    assert any(p.get("compatible") == b"fmsh,fm19511\0" for p in tree.values())
    assert any(p.get("compatible") == b"dioo,dio4485\0" for p in tree.values())
    assert any(p.get("compatible") == b"qcom,sm8750-llcc-frequency-vote\0" for p in tree.values())
    assert "/soc@0/ufs@1d84000" in tree, "Kbuild board DTB missing /soc@0/ufs@1d84000"

    # SoC 温区与降频映射：必须有被动触发点并指向有效冷却设备。
    maps = [path for path in tree if path.startswith("/thermal-zones/") and "/cooling-maps/" in path]
    assert len(maps) >= 8, f"expected >= 8 SoC cooling maps, found {len(maps)}"
    for entry in maps:
        dev = handles.get(cells(tree[entry]["cooling-device"])[0])
        assert dev and "#cooling-cells" in tree[dev], (entry, dev)
    print(f"OK: Kbuild board DTB carries CMA, battery, keyboard, NFC, DIO4485, LLCC, UFS and {len(maps)} thermal cooling maps")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dtb", type=Path, help="已编译的 Kbuild board.dtb")
    args = parser.parse_args()
    if not (SUN / "tools/fdt.py").is_file():
        assert "PIANO_TEST_SUNUEFI" not in os.environ, "explicit upstream test source lacks tools/fdt.py"
        print("SKIP: board DTB inspection needs PIANO_TEST_SUNUEFI")
        return
    if args.dtb is not None:
        check_dtb(args.dtb, SUN)
        return
    # 离线模式：确认上游 build_piano_full_kernel.py 已启用 Kbuild qcom/sm8750-xiaomi-piano.dtb。
    builder = (SUN / "tools/build_piano_full_kernel.py").read_text()
    assert "BOARD_DTB='qcom/sm8750-xiaomi-piano.dtb'" in builder, (
        "SunUEFI build_piano_full_kernel.py no longer declares Kbuild Piano BOARD_DTB")
    print("OK: SunUEFI Kbuild Piano DTB contract verified")


if __name__ == "__main__":
    main()
