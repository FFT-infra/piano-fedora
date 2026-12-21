#!/usr/bin/env python3
"""kernel-piano 随包带的 Kbuild 板级 DTB 校验与 bundle 契约测试。

SunUEFI 7472073 起，板级 DTB 由内核 Kbuild 直接编译产出在 kernel/board.dtb。
这里锁住：compose-board-dtb.py 严格校验 kernel manifest 摘要、compatible、
无内置 bootargs 及 SoC 温区绑定；build-bundle 使用同一份 board.dtb 且不重走旧
overlay 合成路径。
"""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SUN = Path(os.environ.get("PIANO_TEST_SUNUEFI", ROOT / "build/test-sources/sunuefi"))

GOOD_DTS = """/dts-v1/;
/ {
    compatible = "xiaomi,piano", "qcom,sm8750";
    #address-cells = <2>;
    #size-cells = <2>;
    cpus {
        cpu0: cpu@0 {
            #cooling-cells = <2>;
        };
    };
    soc {
        tsens0: thermal-sensor@c263000 {
            #thermal-sensor-cells = <1>;
        };
    };
    thermal-zones {
        cpu0-thermal {
            thermal-sensors = <&tsens0 0>;
            trips {
                cpu0_passive: passive {
                    temperature = <95000>;
                    hysteresis = <2000>;
                    type = "passive";
                };
            };
            cooling-maps {
                map0 {
                    trip = <&cpu0_passive>;
                    cooling-device = <&cpu0 0 10>;
                };
            };
        };
    };
};
"""


def load_composer():
    spec = importlib.util.spec_from_file_location("compose_board_dtb",
                                                  ROOT / "scripts/compose-board-dtb.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rejected(action, *args):
    try:
        action(*args)
    except ValueError:
        return True
    return False


def compile_dts(dts_text, dtb_path):
    subprocess.run(["dtc", "-I", "dts", "-O", "dtb", "-o", str(dtb_path)],
                   input=dts_text.encode(), check=True, stderr=subprocess.DEVNULL)
    return dtb_path.read_bytes()


def check_bundle_uses_the_packaged_dtb():
    workflow = (ROOT / ".github/workflows/build-bundle.yml").read_text()
    assert "--dtb-overlay" not in workflow and "--cpu-model-overlay" not in workflow, (
        "build-bundle still passes legacy overlay flags")
    assert "compose-board-dtb.py --verify build/board-dtb" in workflow, (
        "build-bundle does not verify the packaged board DTB")
    assert "cmp build/board-dtb/board.dtb build/kernel/board.dtb" in workflow, (
        "build-bundle does not assert packaged board DTB equals kernel board DTB")
    assert "cmp build/esp-board.dtb build/device-root/rootfs/usr/lib/piano/board.dtb" in workflow, (
        "build-bundle does not assert ESP board DTB equals kernel-piano board DTB")


def make_kernel_dir(directory, dtb_bytes, commit="a" * 40):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "board.dtb").write_bytes(dtb_bytes)
    (directory / "manifest.json").write_text(json.dumps({
        "source_commit": commit,
        "kernel_release": "7.3.10-piano-sunuefi-cachy-optimize",
        "dtb": {
            "sha256": hashlib.sha256(dtb_bytes).hexdigest(),
            "bytes": len(dtb_bytes),
        },
    }))
    return directory


def main():
    composer = load_composer()
    check_bundle_uses_the_packaged_dtb()
    if not (SUN / "tools/fdt.py").is_file() or not shutil.which("dtc"):
        assert "PIANO_TEST_SUNUEFI" not in os.environ or shutil.which("dtc"), "dtc missing"
        print("SKIP: validating Kbuild board DTB needs PIANO_TEST_SUNUEFI (tools/fdt.py) and dtc")
        return

    with tempfile.TemporaryDirectory(prefix="board-dtb-") as directory:
        directory = Path(directory)
        good_bytes = compile_dts(GOOD_DTS, directory / "good.dtb")
        kernel = make_kernel_dir(directory / "kernel", good_bytes)
        output = directory / "out"
        manifest = composer.compose(SUN, kernel, output)
        assert sorted(p.name for p in output.iterdir()) == ["board-dtb.json", "board.dtb"]
        assert composer.verify(output) == manifest
        assert manifest["source"] == "kbuild"
        assert manifest["thermal"] == {"zones": 1, "cooling_maps": 1}

        # bootargs 内置在 DTB 中必须拒绝。
        bootargs_dts = GOOD_DTS.replace("    cpus {", '    chosen { bootargs = "foo=bar"; };\n    cpus {')
        bad_bootargs = make_kernel_dir(directory / "k-bootargs", compile_dts(bootargs_dts, directory / "bootargs.dtb"))
        assert rejected(composer.compose, SUN, bad_bootargs, directory / "out-bootargs")

        # 缺少 cooling-maps 的 DTB 必须拒绝。
        no_cooling_dts = GOOD_DTS.split("            cooling-maps {")[0] + "        };\n    };\n};\n"
        bad_cooling = make_kernel_dir(directory / "k-nocool", compile_dts(no_cooling_dts, directory / "nocool.dtb"))
        assert rejected(composer.compose, SUN, bad_cooling, directory / "out-nocool")

        # kernel manifest 摘要不符必须拒绝。
        tampered = make_kernel_dir(directory / "k-tampered", good_bytes)
        m = json.loads((tampered / "manifest.json").read_text())
        m["dtb"]["sha256"] = "0" * 64
        (tampered / "manifest.json").write_text(json.dumps(m))
        assert rejected(composer.compose, SUN, tampered, directory / "out-tampered")

        # 截断与无来源 manifest 必须被 verify 拒绝。
        truncated = directory / "truncated"
        shutil.copytree(output, truncated)
        data = (output / "board.dtb").read_bytes()[:-8]
        (truncated / "board.dtb").write_bytes(data)
        (truncated / "board-dtb.json").write_text(json.dumps(
            {**manifest, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}))
        assert rejected(composer.verify, truncated)

        no_src = directory / "no-src"
        shutil.copytree(output, no_src)
        (no_src / "board-dtb.json").write_text(json.dumps(
            {k: v for k, v in manifest.items() if k != "kernel_source"}))
        assert rejected(composer.verify, no_src)

    print("OK: Kbuild board DTB validator enforces manifest digest, compatible, "
          "no bootargs, thermal cooling maps and bundle parity")


if __name__ == "__main__":
    main()
