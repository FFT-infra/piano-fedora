#!/usr/bin/env python3
"""离线测试：ship-pipeline.py 编排复用与 piano-firmware-check 只读自检。"""

import importlib.machinery
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_ship_pipeline_reuses_matching_chains():
    ship = load_module("ship_pipeline", ROOT / "scripts/ship-pipeline.py")
    original_try = ship.try_resolve

    def fake_resolve(repo, workflow, artifacts, *, digest_chain=None, commit=None):
        if digest_chain in ("kernel", "uefi", "mesa"):
            return f"900{digest_chain}"
        return None

    ship.try_resolve = fake_resolve
    try:
        plan = ship.build_plan("FFT-infra/piano-fedora", ["gnome", "denial"], "45")
    finally:
        ship.try_resolve = original_try

    assert plan["chains"]["kernel"]["action"] == "reuse"
    assert plan["chains"]["uefi"]["action"] == "reuse"
    assert plan["chains"]["mesa"]["action"] == "reuse"
    assert plan["chains"]["ffmpeg"]["action"] == "build"
    assert plan["chains"]["rpms"]["action"] == "build"
    assert plan["chains"]["runtime"]["action"] == "build"
    assert plan["chains"]["rootfs"]["action"] == "build"

    # ship.yml 必须默认 dry_run=true，且调用 scripts/ship-pipeline.py；
    # 桌面矩阵必须排除 server（只发五档桌面）。
    wf = (ROOT / ".github/workflows/ship.yml").read_text(encoding="utf-8")
    assert "scripts/ship-pipeline.py" in wf
    assert "dry_run:" in wf and "default: true" in wf
    assert "server" not in ship.piano_desktop.matrix(desktops_only=True)


def test_firmware_check_detects_missing_and_present_nvmem():
    fw = load_module(
        "piano_firmware_check",
        ROOT / "packages/piano-fedora-configs/usr/bin/piano-firmware-check",
    )
    with tempfile.TemporaryDirectory() as tmp:
        dt = Path(tmp)
        scx_state = dt / "scx-state"
        scx_ops = dt / "scx-ops"
        scx_state.write_text("enabled\n")
        scx_ops.write_text("aleph2\n")

        # 空设备树（旧 UEFI）：两项都缺，必须给出升级提示。
        report_old = fw.inspect(
            dt_base=dt, boot_request={"target": 2},
            sched_state=scx_state, sched_ops=scx_ops,
        )
        assert not report_old["uefi_handoff_complete"], report_old
        assert set(report_old["missing_handoffs"]) == {
            "foursemi_speaker_nvmem", "rtc_offset_nvmem"
        }
        assert "upgrade_hint" in report_old

        # 新版 UEFI（216a9635+）：补齐两个只读 NVMEM 节点后全部通过。
        (dt / "reserved-memory/nvram@cf7b9000/nvmem-layout/foursemi-re25@0").mkdir(parents=True)
        (dt / "reserved-memory/nvram@cf7be000/nvmem-layout/offset@0").mkdir(parents=True)
        report_new = fw.inspect(
            dt_base=dt, boot_request={"target": 2},
            sched_state=scx_state, sched_ops=scx_ops,
        )
        assert report_new["uefi_handoff_complete"], report_new
        assert report_new["missing_handoffs"] == []
        assert report_new["sched_ext"] == {"state": "enabled", "ops": "aleph2"}
        assert "upgrade_hint" not in report_new


def main():
    test_ship_pipeline_reuses_matching_chains()
    test_firmware_check_detects_missing_and_present_nvmem()
    print("OK: ship-pipeline reuse planning and piano-firmware-check verified")


if __name__ == "__main__":
    main()
