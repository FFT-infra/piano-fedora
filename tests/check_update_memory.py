#!/usr/bin/env python3
"""用真实上游 FDT 编解码器验证安装预检记录的设备内存地图。

payload DTB 的 /memory 会在启动时被固件换成设备自己的映射，所以安装侧不再
比对两份地图，只解析设备当前的 FDT 供计划与审计使用。
"""

import importlib.util
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
if "PIANO_TEST_SUNUEFI" in os.environ:
    SUNUEFI = Path(os.environ["PIANO_TEST_SUNUEFI"])
    assert (SUNUEFI / "tools/fdt.py").is_file(), \
        "explicit upstream test source is missing"
else:
    SUNUEFI = next((path for path in (ROOT / "build/test-sources/sunuefi",
                                      ROOT / "build/test-sunuefi")
                    if (path / "tools/fdt.py").is_file()), None)
    if SUNUEFI is None or not shutil.which("dtc"):
        print("SKIP: memory contract needs the SunUEFI FDT reader (PIANO_TEST_SUNUEFI) and dtc")
        sys.exit(0)

sys.path.insert(0, str(SUNUEFI / "tools"))
from fdt import read_fdt

spec = importlib.util.spec_from_file_location("piano_memory", ROOT / "scripts/piano_memory.py")
memory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(memory)


def dtb(banks, fixed=(), memreserve=()):
    lines = ["/dts-v1/;"]
    for addr, size in memreserve:
        lines.append(f"/memreserve/ 0x{addr:x} 0x{size:x};")
    lines += [
        "/ {",
        "    #address-cells = <2>;",
        "    #size-cells = <2>;",
        "    memory@80000000 {",
        '        device_type = "memory";',
    ]
    if banks:
        cells = " ".join(f"0x{s >> 32:x} 0x{s & 0xffffffff:x} 0x{l >> 32:x} 0x{l & 0xffffffff:x}"
                         for s, l in banks)
        lines.append(f"        reg = <{cells}>;")
    lines += ["    };", "    reserved-memory {", "        #address-cells = <2>;", "        #size-cells = <2>;"]
    for index, (start, size) in enumerate(fixed):
        lines += [
            f"        region{index} {{",
            f"            reg = <0x{start >> 32:x} 0x{start & 0xffffffff:x} 0x{size >> 32:x} 0x{size & 0xffffffff:x}>;",
            "            no-map;",
            "        };",
        ]
    lines += ["    };", "};"]
    dts = "\n".join(lines) + "\n"
    return subprocess.check_output(["dtc", "-I", "dts", "-O", "dtb", "-o", "-"],
                                   input=dts.encode(), stderr=subprocess.DEVNULL)


def refused(factory):
    try:
        memory.memory_contract(factory, read_fdt)
    except ValueError:
        return
    raise AssertionError("unsafe device memory description was accepted")


def main():
    factory = dtb([(0x80000000, 0x10000000), (0xA0000000, 0x4000000)],
                  [(0x82000000, 0x100000), (0x8F000000, 0x100000)],
                  memreserve=[(0x83000000, 0x100000)])
    proof = memory.memory_contract(factory, read_fdt)
    assert proof["factory_ram_bytes"] == 0x14000000
    assert proof["fixed_reservations"] == 3
    assert proof["runtime_memory_source"] == "inherited-fdt"
    assert proof["payload_map_is_fallback"] is True
    assert not proof["physical_memory_ownership_verified"] and not proof["full_device_ram_available"]
    # 相邻区间合并成一段，表示方式不同不影响记录。
    adjacent = dtb([(0x80000000, 0x8000000)], [(0x82000000, 0x80000), (0x82080000, 0x80000)])
    assert memory.memory_contract(adjacent, read_fdt)["fixed_reservations"] == 1
    refused(dtb([]))
    refused(factory[:30])
    refused(b"\0" * 64)


if __name__ == "__main__":
    main()
    print("OK: device memory map is recorded, merged and refuses malformed FDTs")
