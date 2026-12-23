#!/usr/bin/env python3
"""按 build-inputs.py 摘要自动解析并按顺序调度整条发布构建链。

以前发一次版需要人工按 8 个阶段依次 dispatch 20+ 个 workflow 并手工传递
run ID。本脚本只读 GitHub Actions API 与本地 `scripts/build-inputs.py`：
对每条链先按输入摘要查可复用的成功 run，命中即复用，缺失才通过
`gh workflow run` 派发并等待完成；全部阶段结束后打印一份完整的 run ID 表。

默认只打印执行计划（dry-run），真正派发必须显式传 `--execute`。

用法：
    python3 scripts/ship-pipeline.py --ref main --desktop all
    python3 scripts/ship-pipeline.py --ref main --desktop denial --execute
    python3 scripts/ship-pipeline.py --ref main --desktop all --publish-copr --execute
"""

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import piano_desktop  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_inputs = _load("build_inputs", "build-inputs.py")
resolver = _load("resolve_artifact_run", "resolve-artifact-run.py")


# 共享链定义：(workflow 文件, 必须携带的产物名元组, 需要校对的 input-digest 链名)。
BASE_CHAINS = {
    "kernel": ("build-kernel.yml", ("kernel-release-7.3.0", "kernel-sdk-7.3.0"), "kernel"),
    "uefi": ("build-uefi.yml", ("uefi-product", "uefi-module"), "uefi"),
    "mesa": ("build-mesa.yml", ("piano-fedora-mesa",), "mesa"),
    "ffmpeg": ("host-check.yml", ("piano-fedora-ffmpeg",), "ffmpeg"),
    "rpms": ("host-check.yml", ("piano-rpms",), "rpms"),
    "runtime": ("build-device-runtime.yml", ("piano-fedora-runtime",), "runtime"),
    "rootfs": ("build-rootfs.yml", (), "rootfs"),
}


class ShipError(Exception):
    """流水线编排或外部调用失败。"""


def repo_name(explicit=None):
    if explicit:
        return explicit
    if os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    return subprocess.check_output(
        ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
        cwd=ROOT, text=True).strip()


def try_resolve(repo, workflow, artifacts, *, digest_chain=None, commit=None):
    """快速查找带有指定输入摘要的最近一次未过期成功 run。

    使用 `/actions/artifacts?name=<digest>` 直接按摘要名反查，避免在无命中时
    逐个扫描 100 条历史 run 的 artifacts 导致上百次串行 API 请求。
    """
    names = list(artifacts)
    if digest_chain:
        digest_name = build_inputs.artifact_name(
            digest_chain, build_inputs.digest(digest_chain, ROOT))
        names.append(digest_name)
        encoded = subprocess.check_output(
            [sys.executable, "-c",
             "import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1]))",
             digest_name],
            text=True).strip()
        hits = resolver.api(
            f"repos/{repo}/actions/artifacts?name={encoded}&per_page=20"
        ).get("artifacts", [])
        seen = []
        for art in hits:
            if art.get("expired"):
                continue
            rid = str((art.get("workflow_run") or {}).get("id") or "")
            if rid and rid not in seen:
                seen.append(rid)
        for rid in seen:
            try:
                return resolver.resolve(repo, workflow, names, run_id=rid, commit=commit)
            except ValueError:
                continue
        return None
    try:
        return resolver.resolve(repo, workflow, names, commit=commit)
    except ValueError:
        return None


def dispatch_workflow(repo, workflow, ref, fields=None):
    cmd = ["gh", "workflow", "run", workflow, "-R", repo, "--ref", ref]
    for key, value in (fields or {}).items():
        cmd.extend(["-f", f"{key}={value}"])
    before = {
        str(r["id"]) for r in resolver.api(
            f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=20"
        ).get("workflow_runs", [])
    }
    out = subprocess.check_output(cmd, cwd=ROOT, text=True, stderr=subprocess.STDOUT)
    for token in out.split():
        if "/actions/runs/" in token:
            run_id = token.rstrip("/").rsplit("/", 1)[-1]
            if run_id.isdigit():
                return run_id
    deadline = time.time() + 60
    while time.time() < deadline:
        runs = resolver.api(
            f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=20"
        ).get("workflow_runs", [])
        for run in runs:
            rid = str(run["id"])
            if rid not in before:
                return rid
        time.sleep(3)
    raise ShipError(f"dispatched {workflow} on {ref} but could not find created run id")


def wait_runs(repo, run_map, *, interval=25, timeout=10800):
    pending = dict(run_map)
    deadline = time.time() + timeout
    while pending and time.time() < deadline:
        for label in list(pending):
            rid = pending[label]
            data = resolver.api(f"repos/{repo}/actions/runs/{rid}")
            if data.get("status") == "completed":
                conclusion = data.get("conclusion")
                if conclusion != "success":
                    raise ShipError(f"{label} (run {rid}) ended with conclusion={conclusion}")
                print(f"OK {label}: run {rid} succeeded", flush=True)
                pending.pop(label)
        if pending:
            summary = ", ".join(f"{k}={v}" for k, v in sorted(pending.items()))
            print(f"... waiting ({len(pending)}): {summary}", flush=True)
            time.sleep(interval)
    if pending:
        raise ShipError("timed out waiting for runs: " + ", ".join(sorted(pending)))


def build_plan(repo, desktops, releasever, *, skip_reuse=False, commit=None):
    """检查当前仓库下每条共享链的可复用状态。"""
    plan = {"releasever": releasever, "desktops": desktops, "chains": {}}
    rootfs_artifacts = tuple(f"rootfs-{releasever}-{d}" for d in desktops)
    for name, (workflow, artifacts, digest_chain) in BASE_CHAINS.items():
        wanted = rootfs_artifacts if name == "rootfs" else artifacts
        digest = build_inputs.digest(digest_chain, ROOT)
        reused = None if skip_reuse else try_resolve(
            repo, workflow, wanted, digest_chain=digest_chain, commit=commit)
        plan["chains"][name] = {
            "workflow": workflow,
            "digest": digest,
            "reused_run_id": reused,
            "action": "reuse" if reused else "build",
        }
    return plan


def execute_pipeline(repo, ref, desktops, releasever, *, skip_reuse=False,
                     publish_copr=False, android_slot="_a"):
    plan = build_plan(repo, desktops, releasever, skip_reuse=skip_reuse)
    runs = {name: row["reused_run_id"] for name, row in plan["chains"].items() if row["reused_run_id"]}

    # 第 1 波：kernel / uefi / mesa / ffmpeg 互相独立，可并行。
    wave1 = {}
    for name, fields in (
        ("kernel", {}),
        ("uefi", {}),
        ("mesa", {}),
        ("ffmpeg", {"build_ffmpeg": "true"}),
    ):
        if name not in runs:
            workflow = BASE_CHAINS[name][0]
            rid = dispatch_workflow(repo, workflow, ref, fields)
            runs[name] = rid
            wave1[name] = rid
            print(f"DISPATCH {name}: {workflow} -> {rid}", flush=True)
        else:
            print(f"REUSE {name}: run {runs[name]}", flush=True)
    if wave1:
        wait_runs(repo, wave1)

    # 第 2 波：rpms 与 runtime 依赖 kernel，可并行。
    wave2 = {}
    if "rpms" not in runs:
        rid = dispatch_workflow(repo, "host-check.yml", ref, {
            "build_piano_rpms": "true", "kernel_run_id": runs["kernel"],
        })
        runs["rpms"] = rid
        wave2["rpms"] = rid
        print(f"DISPATCH rpms: host-check.yml -> {rid}", flush=True)
    else:
        print(f"REUSE rpms: run {runs['rpms']}", flush=True)
    if "runtime" not in runs:
        rid = dispatch_workflow(repo, "build-device-runtime.yml", ref, {
            "kernel_run_id": runs["kernel"],
        })
        runs["runtime"] = rid
        wave2["runtime"] = rid
        print(f"DISPATCH runtime: build-device-runtime.yml -> {rid}", flush=True)
    else:
        print(f"REUSE runtime: run {runs['runtime']}", flush=True)
    if wave2:
        wait_runs(repo, wave2)

    # 第 3 波：build-rootfs（可选同步跑 publish-copr）。
    wave3 = {}
    if "rootfs" not in runs:
        desktop_arg = "all" if desktops == list(piano_desktop.matrix(desktops_only=True)) else desktops[0]
        rid = dispatch_workflow(repo, "build-rootfs.yml", ref, {
            "releasever": releasever,
            "desktop": desktop_arg,
            "piano_rpms_run_id": runs["rpms"],
            "runtime_run_id": runs["runtime"],
            "mesa_run_id": runs["mesa"],
            "ffmpeg_run_id": runs["ffmpeg"],
        })
        runs["rootfs"] = rid
        wave3["rootfs"] = rid
        print(f"DISPATCH rootfs: build-rootfs.yml -> {rid}", flush=True)
    else:
        print(f"REUSE rootfs: run {runs['rootfs']}", flush=True)

    if publish_copr:
        rid = dispatch_workflow(repo, "publish-copr.yml", ref, {
            "rpms_run_id": runs["rpms"],
            "kernel_run_id": runs["kernel"],
            "mesa_run_id": runs["mesa"],
            "ffmpeg_run_id": runs["ffmpeg"],
            "runtime_run_id": runs["runtime"],
            "project": "xinyang26/piano-fedora",
            "execute": "true",
        })
        runs["copr"] = rid
        wave3["copr"] = rid
        print(f"DISPATCH copr: publish-copr.yml -> {rid}", flush=True)
    if wave3:
        wait_runs(repo, wave3)

    # 第 4 波：各桌面档 build-image（release_mode=true）。
    images = {}
    for desktop in desktops:
        rid = dispatch_workflow(repo, "build-image.yml", ref, {
            "desktop": desktop,
            "kernel_artifact": "kernel-release-7.3.0",
            "runtime_artifact": "piano-fedora-runtime",
            "kernel_run_id": runs["kernel"],
            "runtime_run_id": runs["runtime"],
            "rootfs_run_id": runs["rootfs"],
            "mesa_run_id": runs["mesa"],
            "ffmpeg_run_id": runs["ffmpeg"],
            "release_mode": "true",
        })
        images[desktop] = rid
        print(f"DISPATCH image/{desktop}: {rid}", flush=True)
        time.sleep(2)
    wait_runs(repo, {f"image/{d}": r for d, r in images.items()})

    # 第 5 波：各桌面档 build-bundle。
    bundles = {}
    for desktop in desktops:
        rid = dispatch_workflow(repo, "build-bundle.yml", ref, {
            "desktop": desktop,
            "uefi_artifact": "uefi-product",
            "root_image_run_id": images[desktop],
            "uefi_run_id": runs["uefi"],
        })
        bundles[desktop] = rid
        print(f"DISPATCH bundle/{desktop}: {rid}", flush=True)
        time.sleep(2)
    wait_runs(repo, {f"bundle/{d}": r for d, r in bundles.items()})

    # 第 6 波：各桌面档 prepare-install。
    prepares = {}
    for desktop in desktops:
        rid = dispatch_workflow(repo, "prepare-install.yml", ref, {
            "desktop": desktop,
            "bundle_run": bundles[desktop],
            "android_slot": android_slot,
        })
        prepares[desktop] = rid
        print(f"DISPATCH prepare/{desktop}: {rid}", flush=True)
        time.sleep(2)
    wait_runs(repo, {f"prepare/{d}": r for d, r in prepares.items()})

    return {
        "ref": ref,
        "releasever": releasever,
        "shared": runs,
        "desktops": {
            d: {"image": images[d], "bundle": bundles[d], "prepare": prepares[d]}
            for d in desktops
        },
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default="", help="GitHub 仓库 owner/name（默认读当前仓库）")
    ap.add_argument("--ref", default="main", help="派发 workflow 使用的分支或 tag")
    ap.add_argument("--desktop", default="all",
                    help="all（五档矩阵）或单个桌面档（gnome/kde/niri/hyprland/denial）")
    ap.add_argument("--skip-reuse", action="store_true", help="忽略已有输入摘要，强制重编所有共享链")
    ap.add_argument("--publish-copr", action="store_true", help="同时执行 publish-copr (execute=true)")
    ap.add_argument("--android-slot", choices=("_a", "_b"), default="_a")
    ap.add_argument("--execute", action="store_true", help="真正派发并等待；默认只打印复用计划")
    args = ap.parse_args(argv)

    releasever = json.loads((ROOT / "product.json").read_text(encoding="utf-8"))["target"]["releasever"]
    matrix = list(piano_desktop.matrix(desktops_only=True))
    if args.desktop == "all":
        desktops = matrix
    elif args.desktop in matrix:
        desktops = [args.desktop]
    else:
        raise ShipError(f"unknown desktop {args.desktop!r}; expected 'all' or one of {matrix}")

    repo = repo_name(args.repo)
    if not args.execute:
        plan = build_plan(repo, desktops, releasever, skip_reuse=args.skip_reuse)
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return 0

    result = execute_pipeline(
        repo, args.ref, desktops, releasever,
        skip_reuse=args.skip_reuse,
        publish_copr=args.publish_copr,
        android_slot=args.android_slot,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ShipError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
