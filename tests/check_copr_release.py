#!/usr/bin/env python3
"""COPR 发布链的离线测试。

覆盖：错误 run、过期/缺失 artifact、manifest 哈希不符、缺 RPM、缺 SRPM、
错误的 kernel run 绑定、token 不泄露、仓库文件契约。所有外部调用都被替换，
不会访问网络。
"""

import importlib.util
import io
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "scripts" / "publish-copr.py"
WORKFLOW = ROOT / ".github" / "workflows" / "publish-copr.yml"
REPO_FILE = (ROOT / "packages" / "piano-fedora-configs" / "etc" / "yum.repos.d"
             / "piano-fedora-copr.repo")
SPEC = ROOT / "packages" / "piano-fedora-configs" / "piano-fedora-configs.spec"
CONFIGS = ROOT / "packages" / "piano-fedora-configs"
DEVICE_VERIFIER = ROOT / "scripts" / "verify-copr-device.py"

PACKAGES = ("piano-fedora-configs", "alsa-xiaomi-piano", "xiaomi-piano-firmware",
            "piano-camera", "piano-fingerprint", "piano-libfprint",
            "piano-libwacom", "piano-bluez",
            "piano-pipewire-gstreamer", "xiaomi-piano-thp", "sm8750-video-accel",
            "piano-usb-sleep-inhibit", "piano-keyboard-auth",
            "libssc", "iio-sensor-proxy-ssc", "kernel-piano")
RUNTIME = ("piano-runtime", "piano-crosvm", "librevm", "piano-phonewave")
KERNEL_RELEASE = "7.3.0-piano-gnome-g8c0e589d8829"


def load_module():
    spec = importlib.util.spec_from_file_location("publish_copr", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_matrix(directory, *, status="PIANO_RPMS_BUILT", kernel_run="38777633742",
                drop_rpm=None, drop_srpm=None, corrupt=None):
    directory = Path(directory)
    (directory / "srpms").mkdir(parents=True, exist_ok=True)
    files, srpms = {}, {}
    for name in PACKAGES:
        payload = f"{name} binary".encode()
        row = {"bytes": len(payload), "sha256": __import__("hashlib").sha256(payload).hexdigest()}
        files[f"{name}-0.1.0-1.fc44.aarch64.rpm"] = row
        if name != drop_rpm:
            (directory / f"{name}-0.1.0-1.fc44.aarch64.rpm").write_bytes(payload)
    for name in PACKAGES:
        payload = f"{name} source".encode()
        row = {"bytes": len(payload), "sha256": __import__("hashlib").sha256(payload).hexdigest()}
        srpms[f"{name}-0.1.0-1.fc44.src.rpm"] = row
        if name != drop_srpm:
            (directory / "srpms" / f"{name}-0.1.0-1.fc44.src.rpm").write_bytes(payload)
    manifest = {
        "status": status,
        "releasever": "44",
        "kernel_run": kernel_run,
        "kernel_release": "7.3.0-piano-gnome-g8c0e589d8829",
        "sunuefi_commit": "065b192b863b6f99e12ba65d3cab27c0ddd6dca4",
        "files": files,
        "srpms": srpms,
    }
    (directory / "piano-rpms-manifest.json").write_text(json.dumps(manifest))
    if corrupt:
        (directory / corrupt).write_bytes(b"tampered")
    return directory


def expect_error(module, call, needle):
    try:
        call()
    except module.PublishError as error:
        if needle not in str(error):
            raise AssertionError(f"wrong error: {error!r}, expected {needle!r}")
        return
    raise AssertionError(f"expected PublishError containing {needle!r}")


def test_valid_matrix(module, tmp):
    directory = make_matrix(tmp / "good")
    manifest = module.load_manifest(directory)
    names, kernel_run = module.verify_artifacts(directory, manifest, {"id": 1})
    assert set(PACKAGES) <= names, names
    assert kernel_run == "38777633742"


def test_wrong_status(module, tmp):
    directory = make_matrix(tmp / "status", status="PIANO_RPMS_FAILED")
    expect_error(module, lambda: module.load_manifest(directory), "status")


def test_tampered_rpm(module, tmp):
    directory = make_matrix(tmp / "tamper", corrupt="libssc-0.1.0-1.fc44.aarch64.rpm")
    manifest = module.load_manifest(directory)
    expect_error(module, lambda: module.verify_artifacts(directory, manifest, {"id": 1}), "changed")


def test_missing_rpm(module, tmp):
    directory = make_matrix(tmp / "missing", drop_rpm="sm8750-video-accel")
    manifest = module.load_manifest(directory)
    # The manifest still lists it, so the missing file is caught by name before
    # the package-set check reports it.
    expect_error(module, lambda: module.verify_artifacts(directory, manifest, {"id": 1}), "sm8750-video-accel")


def test_missing_srpm(module, tmp):
    directory = make_matrix(tmp / "nosrpm", drop_srpm="libssc")
    manifest = module.load_manifest(directory)
    expect_error(module, lambda: module.verify_artifacts(directory, manifest, {"id": 1}), "libssc")


def test_bad_kernel_run(module, tmp):
    directory = make_matrix(tmp / "kernel", kernel_run="")
    manifest = module.load_manifest(directory)
    expect_error(module, lambda: module.verify_artifacts(directory, manifest, {"id": 1}), "kernel run")


def test_run_id_validation(module, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "FFT-infra/piano-fedora")
    expect_error(module, lambda: module.verify_run("not-a-run"), "invalid run id")

    def fake_check_output(args, text=True, **kwargs):
        if args[-1].endswith("host-check.yml"):
            return json.dumps({"id": 42})
        return json.dumps({"workflow_id": 7, "status": "completed", "conclusion": "success"})

    monkeypatch.setattr(module.subprocess, "check_output", fake_check_output)
    expect_error(module, lambda: module.verify_run("123"), "not a host-check run")


def test_failed_run_rejected(module, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "FFT-infra/piano-fedora")

    def fake_check_output(args, text=True, **kwargs):
        if args[-1].endswith("host-check.yml"):
            return json.dumps({"id": 42})
        return json.dumps({"workflow_id": 42, "status": "completed", "conclusion": "failure"})

    monkeypatch.setattr(module.subprocess, "check_output", fake_check_output)
    expect_error(module, lambda: module.verify_run("123"), "completed/failure")


def test_copr_config_is_private_and_removed(module, tmp, monkeypatch):
    monkeypatch.setenv("COPR_LOGIN", "api-login-hash")
    monkeypatch.setenv("COPR_TOKEN", "secret-token-value")
    path = tmp / "copr.conf"
    module.write_copr_config(path, "xinyang26")
    assert path.stat().st_mode & 0o777 == 0o600
    text = path.read_text()
    assert "login = api-login-hash" in text
    assert "username = xinyang26" in text
    assert "secret-token-value" in text
    path.unlink()
    assert not path.exists()


def test_missing_credentials(module, monkeypatch):
    monkeypatch.delenv("COPR_LOGIN", raising=False)
    monkeypatch.delenv("COPR_TOKEN", raising=False)
    expect_error(module, lambda: module.write_copr_config("/tmp/never-written.conf", "xinyang26"),
                 "COPR_LOGIN and COPR_TOKEN")


def test_project_create_is_idempotent(module, tmp):
    calls = []

    class Result:
        def __init__(self, code=0, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    # copr-cli 2.4 prints each project through print_project_info(), so the
    # name lives on a `Name: <project>` line. A bare-name match never hits.
    def run_cli(binary, config, args, check=True):
        calls.append(list(args))
        if args[0] == "list":
            return Result(0, "Name: piano-fedora\n  Description: Fedora 44 aarch64\n\n")
        return Result(0, "")

    original = module.run_cli
    module.run_cli = run_cli
    try:
        state = module.ensure_project("copr-cli", tmp / "conf", "xinyang26/piano-fedora")
    finally:
        module.run_cli = original
    assert state == "exists+present"
    assert not any(c[0] == "create" for c in calls), calls
    assert not any(c[0] == "modify" for c in calls), calls


def test_existing_project_gains_the_new_chroot(module, tmp):
    """releasever 升上去之后，旧项目的 chroot 不会自己出现。"""
    calls = []

    class Result:
        def __init__(self, code=0, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    def run_cli(binary, config, args, check=True):
        calls.append(list(args))
        if args[0] == "list":
            return Result(0, "Name: piano-fedora\n")
        if args[0] == "get-chroot":
            return Result(1)
        return Result(0)

    original = module.run_cli
    module.run_cli = run_cli
    try:
        state = module.ensure_project("copr-cli", tmp / "conf", "xinyang26/piano-fedora")
    finally:
        module.run_cli = original
    assert state == "exists+added"
    assert not any(c[0] == "create" for c in calls), calls
    added = [c for c in calls if c[0] == "modify"]
    assert added and added[0][2:] == ["xinyang26/piano-fedora", "--chroot", module.CHROOT], calls


def test_project_listing_formats(module):
    listed = "Name: piano-fedora\n  Description: demo\n"
    assert module.project_listed(listed, "piano-fedora")
    # A different project must not count as present.
    assert not module.project_listed(listed, "piano-extras")
    assert not module.project_listed("", "piano-fedora")


def cli_result(stdout="", code=0, stderr=""):
    class Result:
        pass

    result = Result()
    result.returncode, result.stdout, result.stderr = code, stdout, stderr
    return result


def test_submit_parses_every_created_build(module, tmp):
    srpm_dir = Path(tmp) / "srpms"
    srpm_dir.mkdir(parents=True, exist_ok=True)
    (srpm_dir / "libssc-0.1.0-1.fc44.src.rpm").write_bytes(b"srpm")
    # copr-cli 2.4 always prints `Created builds: <id>`; the old code only
    # captured the `Build was created:` alternative and ended up with no ids.
    created = ("Build was added to piano-fedora:\n"
               "  https://copr.fedorainfracloud.org/coprs/build/1234/\n"
               "Created builds: 1234\n")
    assert module.parse_build_ids(created) == ["1234"]
    # A batch-shaped line must keep every id.
    assert module.parse_build_ids("Created builds: 11 22\n") == ["11", "22"]

    original = module.run_cli
    module.run_cli = lambda *a, **k: cli_result(stdout=created)
    try:
        _, build_id = module.submit("copr-cli", "conf", "xinyang26/piano-fedora",
                                    srpm_dir, "libssc")
    finally:
        module.run_cli = original
    assert build_id == "1234"

    # Unparseable output must fail loudly instead of yielding an empty id set
    # that later reads as "nothing pending, publish succeeded".
    module.run_cli = lambda *a, **k: cli_result(stdout="something else\n")
    try:
        expect_error(module,
                     lambda: module.submit("copr-cli", "conf", "p", srpm_dir, "libssc"),
                     "expected one build id")
    finally:
        module.run_cli = original


def test_build_failure_is_not_success(module):
    class Result:
        returncode, stdout, stderr = 0, "succeeded\n", ""

    original = module.run_cli
    module.run_cli = lambda *a, **k: Result()
    try:
        module.wait_for_builds("copr-cli", "conf", "p", ["1"], timeout=1, interval=0)
    finally:
        module.run_cli = original

    class Failed(Result):
        stdout = "failed\n"

    module.run_cli = lambda *a, **k: Failed()
    try:
        expect_error(module,
                     lambda: module.wait_for_builds("copr-cli", "conf", "p", ["1"], timeout=1, interval=0),
                     "ended failed")
    finally:
        module.run_cli = original


def test_submit_requests_nowait(module, tmp):
    srpm_dir = Path(tmp) / "srpm-nowait"
    srpm_dir.mkdir(parents=True, exist_ok=True)
    (srpm_dir / "libssc-0.1.0-1.fc44.src.rpm").write_bytes(b"srpm")
    seen = {}

    def fake(binary, config, args, **kwargs):
        seen["args"] = args
        return cli_result(stdout="Created builds: 99\n")

    original = module.run_cli
    module.run_cli = fake
    try:
        module.submit("copr-cli", "conf", "p", srpm_dir, "libssc")
    finally:
        module.run_cli = original
    # 不带 --nowait 时 copr-cli 会等构建结束才返回，一批包只能串行。
    assert "--nowait" in seen["args"], seen["args"]


def test_build_waves_follow_dependencies(module):
    names = ["libssc", "iio-sensor-proxy-ssc", "piano-crosvm", "librevm",
             "piano-runtime", "kernel-piano"]
    waves = module.build_waves(names, module.DEPENDS)
    assert waves[0] == ["libssc", "piano-crosvm", "kernel-piano"], waves
    assert waves[1] == ["iio-sensor-proxy-ssc", "librevm"], waves
    assert waves[2] == ["piano-runtime"], waves
    # 跳过的包算已完成，否则依赖它的包永远排不出来。
    assert module.build_waves(["piano-runtime"], module.DEPENDS,
                              done={"piano-crosvm", "librevm"}) == [["piano-runtime"]]
    expect_error(module,
                 lambda: module.build_waves(["a", "b"], {"a": ("b",), "b": ("a",)}),
                 "dependency cycle")


def test_depends_covers_the_real_build_requires(module):
    known = set(module.BUILD_ORDER) | set(module.RUNTIME_ORDER) | set(module.GRAPHICS_ORDER)
    for package, needs in module.DEPENDS.items():
        assert package in known, package
        assert set(needs) <= known, (package, needs)
    # 这四条对应 spec 里的真实 BuildRequires/Requires，不是排序偏好。
    assert module.DEPENDS == {
        "iio-sensor-proxy-ssc": ("libssc",),
        "piano-libfprint": ("piano-fingerprint",),
        "librevm": ("piano-crosvm",),
        "piano-runtime": ("librevm",),
    }


def test_published_sources_prefers_newest_success(module):
    payload = {"items": [
        {"state": "succeeded", "chroots": [module.CHROOT],
         "source_package": {"name": "libssc", "url": "u-new"}},
        {"state": "failed", "chroots": [module.CHROOT],
         "source_package": {"name": "libssc", "url": "u-failed"}},
        {"state": "succeeded", "chroots": ["fedora-44-aarch64"],
         "source_package": {"name": "libssc", "url": "u-other-chroot"}},
        {"state": "succeeded", "chroots": [module.CHROOT],
         "source_package": {"name": "kernel-piano", "url": "u-kernel"}},
    ]}
    original = module.copr_api
    module.copr_api = lambda path: payload
    try:
        builds = module.published_sources("xinyang26", "piano-fedora")
    finally:
        module.copr_api = original
    assert builds == {"libssc": "u-new", "kernel-piano": "u-kernel"}, builds


def test_plan_publication_compares_srpm_bytes(module, tmp):
    first = Path(tmp) / "libssc-0.1.0-1.fc44.src.rpm"
    second = Path(tmp) / "piano-camera-0.1.0-1.fc44.src.rpm"
    first.write_bytes(b"same")
    second.write_bytes(b"changed")
    entries = [{"package": "libssc", "source": "libssc", "srpm": first},
               {"package": "piano-camera", "source": "piano-camera", "srpm": second}]
    builds = {"libssc": "url-same", "piano-camera": "url-old"}
    original = module.remote_sha256
    module.remote_sha256 = lambda url: (module.sha256(first) if url == "url-same"
                                        else "0" * 64)
    try:
        todo, skipped = module.plan_publication(entries, builds)
    finally:
        module.remote_sha256 = original
    # 内容一致才跳过；同一版本号但字节不同必须重编。
    assert [entry["package"] for entry in todo] == ["piano-camera"], todo
    assert set(skipped) == {"libssc"}, skipped
    assert skipped["libssc"]["srpm_sha256"] == module.sha256(first)

    # 远程旧构建的 SRPM 已被 COPR 清理（404 -> None）或文件名 NVRA 已变化时，
    # 不报错中断，直接归入待重建队列。
    pruned = Path(tmp) / "mesa-piano-26.3.2-2.piano1.fc45.src.rpm"
    pruned.write_bytes(b"new-mesa")
    same_nvra = Path(tmp) / "gtk3-3.24.52-7.piano1.fc45.src.rpm"
    same_nvra.write_bytes(b"gtk3")
    seen_urls = []

    def fake_remote(url):
        seen_urls.append(url)
        return None

    module.remote_sha256 = fake_remote
    try:
        todo2, skipped2 = module.plan_publication(
            [{"package": "mesa", "source": "mesa-piano", "srpm": pruned},
             {"package": "gtk3", "source": "gtk3", "srpm": same_nvra}],
            {"mesa-piano": "https://example.invalid/srpm-builds/1/mesa-piano-26.2.7-1.piano2.fc45.src.rpm",
             "gtk3": "https://example.invalid/srpm-builds/2/gtk3-3.24.52-7.piano1.fc45.src.rpm"},
        )
    finally:
        module.remote_sha256 = original
    assert [entry["package"] for entry in todo2] == ["mesa", "gtk3"], todo2
    assert skipped2 == {}, skipped2
    # 文件名已不同时不必去拉旧 SRPM。
    assert seen_urls == ["https://example.invalid/srpm-builds/2/gtk3-3.24.52-7.piano1.fc45.src.rpm"], seen_urls


def test_transient_copr_503_is_retried(module):
    """COPR 下载站/API 偶发 503 不能打断整批发布：读操作退避重试，404 仍返回 None。"""
    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    original_open = module.urllib.request.urlopen
    original_sleep = module.time.sleep

    api_calls, sleeps = [], []

    def fake_api(url, timeout=None):
        api_calls.append(url)
        if len(api_calls) == 1:
            raise module.urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
        return Response(b'{"items": []}')

    module.urllib.request.urlopen = fake_api
    module.time.sleep = sleeps.append
    try:
        assert module.copr_api("build/list?x=1") == {"items": []}
    finally:
        module.urllib.request.urlopen = original_open
        module.time.sleep = original_sleep
    assert len(api_calls) == 2, api_calls
    assert sleeps == [module.HTTP_RETRY_BASE_DELAY], sleeps

    payload = b"srpm-bytes"
    srpm_calls = []

    def fake_srpm(url, timeout=None):
        srpm_calls.append(url)
        if len(srpm_calls) == 1:
            raise module.urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
        return Response(payload)

    module.urllib.request.urlopen = fake_srpm
    module.time.sleep = lambda seconds: None
    try:
        digest = module.remote_sha256("https://example.invalid/a.src.rpm")
    finally:
        module.urllib.request.urlopen = original_open
        module.time.sleep = original_sleep
    assert len(srpm_calls) == 2, srpm_calls
    assert digest == __import__("hashlib").sha256(payload).hexdigest()

    gone_calls = []

    def fake_404(url, timeout=None):
        gone_calls.append(url)
        raise module.urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    module.urllib.request.urlopen = fake_404
    module.time.sleep = lambda seconds: None
    try:
        assert module.remote_sha256("https://example.invalid/gone.src.rpm") is None
    finally:
        module.urllib.request.urlopen = original_open
        module.time.sleep = original_sleep
    assert len(gone_calls) == 1, gone_calls


def make_graphics(directory, name, *, source=None, variant=None, status=None,
                  drop_srpm=False, corrupt=None):
    """造一个图形栈 artifact：manifest + rpms/ + srpms/。

    这两个包的发布前提是改名：二进制包必须是 -piano 名字，否则设备上会被
    Fedora 官方版盖掉。源包名只有 mesa 改了；ffmpeg 的变体由 pkg_suffix
    决定，源包仍叫 ffmpeg，所以源包名与二进制包名分开可篡改。
    """
    import hashlib

    directory = Path(directory)
    (directory / "rpms").mkdir(parents=True, exist_ok=True)
    (directory / "srpms").mkdir(parents=True, exist_ok=True)
    status = status or {"mesa": "FEDORA_MESA_BUILT_NOT_DEVICE_VERIFIED",
                        "ffmpeg": "FEDORA_FFMPEG_BUILT_NOT_DEVICE_VERIFIED"}[name]
    source = source or {"mesa": "mesa-piano", "ffmpeg": "ffmpeg"}[name]
    variant = variant or {"mesa": "mesa-piano", "ffmpeg": "ffmpeg-piano"}[name]
    rpm_payload = f"{name} binary".encode()
    rpm_name = f"{variant}-1.0-1.piano1.fc44.aarch64.rpm"
    (directory / "rpms" / rpm_name).write_bytes(rpm_payload)
    srpm_payload = f"{name} source".encode()
    srpm_name = f"{source}-1.0-1.piano1.fc44.src.rpm"
    if not drop_srpm:
        (directory / "srpms" / srpm_name).write_bytes(srpm_payload)
    digest = lambda data: hashlib.sha256(data).hexdigest()
    manifest = {
        "status": status,
        "source_package": source,
        "rpms": {rpm_name: {"bytes": len(rpm_payload), "sha256": digest(rpm_payload)}},
        "srpms": {srpm_name: {"bytes": len(srpm_payload), "sha256": digest(srpm_payload)}},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest))
    if corrupt:
        (directory / corrupt).write_bytes(b"tampered")
    return directory


def test_graphics_require_rename(module, tmp):
    good = make_graphics(tmp / "graphics-ok", "mesa")
    info = module.verify_graphics(good, "mesa")
    assert info["source_package"] == "mesa-piano" and info["srpm"].endswith(".src.rpm"), info
    assert info["rpm_count"] == 1

    # 还是 Fedora 原包名的产物不许发布：它没有 Provides/Conflicts 的原名声明，
    # 设备上会被官方版直接盖掉。
    original = make_graphics(tmp / "graphics-original", "mesa", source="mesa")
    expect_error(module, lambda: module.verify_graphics(original, "mesa"),
                 "source package")

    # ffmpeg 的源包名就是 ffmpeg，合法；二进制包不叫 ffmpeg-piano 才拦。
    ffmpeg = make_graphics(tmp / "graphics-ffmpeg", "ffmpeg")
    info = module.verify_graphics(ffmpeg, "ffmpeg")
    assert info["source_package"] == "ffmpeg", info
    stock_ffmpeg = make_graphics(tmp / "graphics-ffmpeg-stock", "ffmpeg",
                                 variant="ffmpeg-free")
    expect_error(module, lambda: module.verify_graphics(stock_ffmpeg, "ffmpeg"),
                 "not a renamed")

    # 源包名对了、二进制还是 Fedora 原名，同样不许发布。
    unrenamed = make_graphics(tmp / "graphics-rpmname", "mesa")
    manifest = json.loads((unrenamed / "manifest.json").read_text())
    old, new = ("mesa-piano-1.0-1.piano1.fc44.aarch64.rpm",
                "mesa-dri-drivers-1.0-1.piano1.fc44.aarch64.rpm")
    (unrenamed / "rpms" / old).rename(unrenamed / "rpms" / new)
    manifest["rpms"][new] = manifest["rpms"].pop(old)
    (unrenamed / "manifest.json").write_text(json.dumps(manifest))
    expect_error(module, lambda: module.verify_graphics(unrenamed, "mesa"),
                 "not a renamed")


def test_graphics_reject_tampered_and_incomplete(module, tmp):
    corrupt = make_graphics(tmp / "graphics-tamper", "ffmpeg",
                            corrupt="rpms/ffmpeg-piano-1.0-1.piano1.fc44.aarch64.rpm")
    expect_error(module, lambda: module.verify_graphics(corrupt, "ffmpeg"), "changed")
    missing = make_graphics(tmp / "graphics-nosrpm", "ffmpeg", drop_srpm=True)
    expect_error(module, lambda: module.verify_graphics(missing, "ffmpeg"), "SRPM")
    wrong = make_graphics(tmp / "graphics-wrongstatus", "ffmpeg", status="BUILT")
    expect_error(module, lambda: module.verify_graphics(wrong, "ffmpeg"), "status")


def test_graphics_are_in_the_publish_order(module):
    """图形栈必须在发布顺序里，且排在矩阵包之前。

    mesa 与 ffmpeg 的包名不在 REQUIRED 里（它们来自各自的 artifact），
    但漏掉就会回到"设备拿不到补丁版"的原点。
    """
    assert set(module.GRAPHICS_ORDER) == set(module.GRAPHICS), module.GRAPHICS_ORDER
    assert module.GRAPHICS_ORDER == ("mesa", "ffmpeg"), module.GRAPHICS_ORDER
    for name in module.GRAPHICS:
        assert name not in module.REQUIRED, f"{name} 不该出现在 piano-rpms 的必需清单里"


def make_runtime(directory, *, status="FEDORA_RUNTIME_BUILT_NOT_DEVICE_VERIFIED",
                 device_tested=False, kernel_release=KERNEL_RELEASE,
                 drop_srpm=None, corrupt=None, extra_srpm=None):
    """造一个 runtime artifact：manifest + srpms/。

    runtime 与矩阵来自同一次 kernel run，但走独立 artifact，所以
    kernel_release 必须和矩阵 manifest 对得上，防止两次 run 混装。
    """
    import hashlib

    directory = Path(directory)
    (directory / "srpms").mkdir(parents=True, exist_ok=True)
    rows = {}
    for name in RUNTIME:
        payload = f"{name} source".encode()
        srpm = f"{name}-0.2.0-6.fc45.src.rpm"
        rows[srpm] = {"bytes": len(payload),
                      "sha256": hashlib.sha256(payload).hexdigest()}
        if name != drop_srpm:
            (directory / "srpms" / srpm).write_bytes(payload)
    if extra_srpm:
        payload = b"extra source"
        rows[extra_srpm] = {"bytes": len(payload),
                            "sha256": hashlib.sha256(payload).hexdigest()}
        (directory / "srpms" / extra_srpm).write_bytes(payload)
    manifest = {
        "status": status,
        "device_tested": device_tested,
        "kernel_release": kernel_release,
        "srpms": rows,
    }
    (directory / "manifest.json").write_text(json.dumps(manifest))
    if corrupt:
        (directory / corrupt).write_bytes(b"tampered")
    return directory


def test_runtime_contract(module, tmp):
    good = make_runtime(tmp / "runtime-good")
    info = module.verify_runtime(good, KERNEL_RELEASE)
    assert info["kernel_release"] == KERNEL_RELEASE, info
    assert set(info["srpms"]) == {f"{name}-0.2.0-6.fc45.src.rpm" for name in RUNTIME}, info

    def rejected(label, **changes):
        candidate = make_runtime(tmp / ("runtime-bad-" + label), **changes)
        expect_error(module, lambda: module.verify_runtime(candidate, KERNEL_RELEASE), "")

    rejected("status", status="PIANO_RPMS_BUILT")
    rejected("device", device_tested=True)
    rejected("kernel", kernel_release="7.2.0-other")
    rejected("missing", drop_srpm="librevm")
    rejected("corrupt", corrupt="srpms/librevm-0.2.0-6.fc45.src.rpm")
    rejected("extra", extra_srpm="piano-runtime-extra-0.2.0-6.fc45.src.rpm")


def test_runtime_order(module):
    """crosvm 必须先于 librevm；四个包都来自 --runtime，不在矩阵里。"""
    assert module.RUNTIME_ORDER == ("piano-crosvm", "librevm", "piano-phonewave", "piano-runtime")
    assert set(module.RUNTIME_ORDER) == set(module.RUNTIME_PACKAGES)
    assert module.RUNTIME_STATUS == "FEDORA_RUNTIME_BUILT_NOT_DEVICE_VERIFIED"
    for name in module.RUNTIME_PACKAGES:
        assert name not in module.REQUIRED, f"{name} 来自 runtime artifact，不该在矩阵清单里"


def make_extras(directory, *, status="PIANO_EXTRAS_BUILT_NOT_DEVICE_VERIFIED",
                release="4.piano1", source="gnome-settings-daemon",
                device_tested=False, drop_file=None):
    directory = Path(directory)
    (directory / "rpms").mkdir(parents=True)
    (directory / "srpms").mkdir()
    rows = {
        "gnome-settings-daemon-piano": ("gnome-settings-daemon", "51.1", "4.piano1",
                                        ["gnome"]),
        "gtk3": ("gtk3", "3.24.52", release, ["gnome", "kde"]),
        "mutter": ("mutter", "51.2", "1.piano1", ["gnome"]),
        "gdm": ("gdm", "51.2", "1.piano1", ["gnome"]),
        "gnome-control-center": ("gnome-control-center", "51.2.1", "2.piano1",
                                 ["gnome"]),
        "piano-gnome-extras": ("piano-gnome-extras", "0.1.0", "4.fc45", ["gnome"]),
        "piano-kde-extras": ("piano-kde-extras", "0.1.0", "2.fc45", ["kde"]),
    }
    files, srpms, packages = {}, {}, {}
    for name, (source_name, version, rel, desktops) in rows.items():
        if name == "gnome-settings-daemon-piano":
            source_name = source
        rpm = f"{name}-{version}-{rel}.fc45.aarch64.rpm"
        srpm = f"{name}-{version}-{rel}.fc45.src.rpm"
        rpm_payload = f"{name} binary".encode()
        srpm_payload = f"{name} source".encode()
        files[rpm] = {"bytes": len(rpm_payload),
                      "sha256": __import__("hashlib").sha256(rpm_payload).hexdigest()}
        srpms[srpm] = {"bytes": len(srpm_payload),
                       "sha256": __import__("hashlib").sha256(srpm_payload).hexdigest()}
        if rpm != drop_file:
            (directory / "rpms" / rpm).write_bytes(rpm_payload)
        (directory / "srpms" / srpm).write_bytes(srpm_payload)
        packages[name] = {
            "binary_package": name,
            "source_package": source_name,
            "release": rel,
            "desktops": desktops,
            "nevra": f"{name}-{version}-{rel}.fc45.aarch64",
        }
    manifest = {
        "status": status,
        "device_tested": device_tested,
        "packages": packages,
        "files": files,
        "srpms": srpms,
    }
    (directory / "manifest.json").write_text(json.dumps(manifest))
    return directory


def test_extras_contract(module, tmp):
    good = make_extras(tmp / "extras-good")
    info = module.verify_extras(good)
    assert set(info["packages"]) == set(module.EXTRAS_ORDER), info
    assert info["source_packages"]["gnome-settings-daemon-piano"] == \
        "gnome-settings-daemon", info
    assert len(info["srpms"]) == len(module.EXTRAS_ORDER), info

    def rejected(**changes):
        candidate = make_extras(tmp / ("extras-bad-" + str(len(list(tmp.iterdir())))), **changes)
        expect_error(module, lambda: module.verify_extras(candidate), "")

    rejected(status="PIANO_RPMS_BUILT")
    rejected(device_tested=True)
    rejected(release="3.fc45")
    rejected(source="gnome-settings-daemon-piano")
    rejected(drop_file="gtk3-3.24.52-4.piano1.fc45.aarch64.rpm")


def test_extras_order(module):
    assert module.EXTRAS_ORDER == ("gtk3", "mutter", "gdm",
                                   "gnome-settings-daemon-piano",
                                   "gnome-control-center",
                                   "piano-gnome-extras", "piano-kde-extras")
    for name in ("gtk3", "mutter", "gdm", "gnome-settings-daemon-piano",
                 "gnome-control-center"):
        assert name not in module.REQUIRED
    assert module.EXTRAS_PROJECT == "xinyang26/piano-fedora-extras"


def test_build_scripts_ship_srpms():
    """两个构建脚本必须打 -ba 并产出 srpms/，否则 COPR 无从重建。"""
    for path in (ROOT / "scripts/build-fedora-mesa.py",
                 ROOT / "scripts/build-fedora-ffmpeg.py"):
        text = path.read_text()
        assert '"-ba"' in text, f"{path.name} must build the SRPM as well"
        assert '"-bb"' not in text, f"{path.name} still builds binaries only"
        assert "srpms.mkdir()" in text, f"{path.name} must stage srpms/"
        assert 'srpms":' in text, f"{path.name} must record the SRPM in its manifest"
        # 改名必须是模块级常量，而且真的写进 spec 的 Name / pkg_suffix。
        # mesa 改 Name，ffmpeg 只改 pkg_suffix，主二进制包名两者都带 -piano。
        renamed = {"build-fedora-mesa.py": ["SOURCE_PACKAGE"],
                   "build-fedora-ffmpeg.py": ["VARIANT_PACKAGE"]}[path.name]
        for constant in renamed:
            assert re.search(rf'^{constant} = "\w+-piano"$', text, re.M), \
                f"{path.name} has no renamed package constant {constant}"
        assert "Conflicts:" in text, f"{path.name} never conflicts with the Fedora package"
        assert "Epoch:" not in text, f"{path.name} should not fall back to an epoch"
    # workflow 必须把 srpms 打进 artifact，否则上传的压缩包里没有源包。
    for path in (ROOT / ".github/workflows/build-mesa.yml",
                 ROOT / ".github/workflows/build-ffmpeg.yml"):
        text = path.read_text()
        assert "rpms srpms" in text, f"{path.name} does not package srpms"


def test_repo_file_contract():
    text = REPO_FILE.read_text()
    assert "gpgcheck=1" in text
    assert "repo_gpgcheck=0" in text
    # 内核在线升级已放开：仓库不能再排除 kernel-piano，否则设备永远拿不到内核。
    assert "exclude=kernel-piano" not in text, "the COPR repo must not exclude kernel-piano"
    assert "download.copr.fedorainfracloud.org/results/xinyang26/piano-fedora/" in text
    assert "gpgkey=" in text and "pubkey.gpg" in text
    # The file must actually be packaged, otherwise the repo never reaches a
    # system built from these RPMs. It must not be %config(noreplace): an
    # installed device keeps the old file with the exclude rule, and the
    # upgrade never sees kernel-piano.
    spec = SPEC.read_text()
    entry = next(line for line in spec.splitlines()
                 if "piano-fedora-copr.repo" in line and "%{_sysconfdir}" in line)
    assert "%config(noreplace)" not in entry, (
        "the shipped .repo must not be noreplace; an old copy keeps exclude=kernel-piano")
    assert "%config " in entry
    assert (CONFIGS / "etc" / "yum.repos.d" / "piano-fedora-copr.repo").is_file()


def test_workflow_contract():
    text = WORKFLOW.read_text()
    assert "piano-rpms" in text
    assert "scripts/publish-copr.py" in text
    assert "--execute" in text
    # The dry-run path must not receive credentials, and the real path must
    # fail when they are absent.
    assert "COPR_LOGIN is not configured" in text
    # runtime 是独立 artifact，input、解析、下载与 --runtime 四步缺一不可。
    for token in ("runtime_run_id", "piano-fedora-runtime",
                  "--runtime build/in/runtime"):
        assert token in text, f"publish-copr.yml is missing {token}"
    assert "COPR_TOKEN is not configured" in text
    # No device writes anywhere.
    for forbidden in ("fastboot flash", "fastboot erase", "adb push", "adb shell"):
        assert forbidden not in text, forbidden


def test_script_has_no_hardcoded_token():
    text = MODULE.read_text()
    for marker in ("COPR_TOKEN = ", "token = '", 'token = "'):
        if marker in text:
            raise AssertionError(f"credential-looking literal in script: {marker}")


def test_device_verifier_contract():
    text = DEVICE_VERIFIER.read_text()
    # The device check must not install or upgrade anything unless asked.
    assert "--install-test" in text
    assert "--assumeno" in text, "upgrade dry-run must never accept the transaction"
    assert "kernel-piano" in text
    # It reads the same repo id the shipped .repo defines.
    repo = REPO_FILE.read_text()
    assert "xinyang26/piano-fedora" in text and "xinyang26/piano-fedora" in repo
    # signature policy must be asserted, not assumed.
    for token in ("gpgcheck=1", "repo_gpgcheck=0"):
        assert token in repo
    # The verifier now asserts the opposite of the old contract: kernel-piano
    # must be visible and the upgrade plan must carry it.
    assert "kernel_visibility" in text
    assert "does not carry kernel-piano" in text
    assert "still excludes kernel-piano" in text
    # 图形栈也在仓库里，且断言它们是改名后的包（否则仍会被官方 updates 覆盖）。
    assert "mesa-piano-dri-drivers" in text and "ffmpeg-piano" in text
    assert "graphics_renames" in text
    assert "a fresh install would pick the official build" in text


def test_device_verifier_fetches_compressed_repodata():
    """repodata 的 primary 是 .xml.gz，按文本解码会在 0x8b 上抛异常。

    2026-10-21 首次在设备上跑时才发现：脚本一直只做过文本断言，没人真跑过。
    """
    text = DEVICE_VERIFIER.read_text()
    assert "import gzip" in text, "fetch() 必须能解 gzip 的 repodata"
    assert "gzip.decompress" in text
    # subprocess 必须以二进制取回 curl 输出，否则解码发生在解压之前。
    assert "binary=True" in text, "run() 需要二进制模式，text=True 会在解压前解码"
    assert "text=not binary" in text


def test_device_verifier_repoquery_is_bounded():
    """临时仓库必须自带 baseurl，且不能被设备上其它仓库拖住。

    2026-10-22 在设备上跑时，`dnf repoquery --repofrompath=coprcheck,<url>`
    只给了 repo id 和 URL 的一半，dnf5 报 "Empty mirrorlist and no basepath
    specified"，却仍然先把所有 enabled 仓库解析一遍；rpmfusion 一超时，整条
    验收就挂十分钟没有输出。两个修法缺一不可：显式 baseurl 让这个临时仓库
    可用，--disablerepo=* 让它不依赖别的仓库，超时兜住任何仍然卡住的镜像。
    """
    text = DEVICE_VERIFIER.read_text()
    assert "--setopt=coprcheck.baseurl=" in text, (
        "repoquery 必须给临时仓库显式 baseurl，否则 dnf5 认为仓库是坏的")
    assert '"--disablerepo=*"' in text, (
        "repoquery 不该解析设备上其它 enabled 仓库")
    assert "timeout=180" in text, "repoquery 必须有超时上限"
    assert "TimeoutExpired" in text, "run() 必须把超时转成可报告的错误"


def test_device_verifier_pubkey_is_at_repo_root():
    """公钥在 results/<owner>/<project>/pubkey.gpg，不在 fedora-<rel>-<arch>/ 下。

    baseurl 以 `fedora-<rel>-<arch>/` 结尾，直接拼 `pubkey.gpg` 会 404。
    """
    text = DEVICE_VERIFIER.read_text()
    assert 'baseurl + "../pubkey.gpg"' in text, (
        "公钥必须从仓库根目录取；baseurl 已经带 arch 子目录")
    # 随包的 .repo 里 gpgkey 指向根目录，两处必须一致。
    repo = REPO_FILE.read_text()
    assert "/results/xinyang26/piano-fedora/pubkey.gpg" in repo
    assert "fedora-$releasever-$basearch/pubkey.gpg" not in repo


def test_device_verifier_passes_setopt_as_separate_argv():
    """每个 --setopt 必须是独立 argv 项，拼成一个字符串 dnf 只看到第一个。"""
    text = DEVICE_VERIFIER.read_text()
    body = text.split("def repoquery_kernel")[1].split("\ndef ")[0]
    assert '" ".join([' not in body, "repoquery 的选项不能拼成单个字符串再传给 dnf"
    assert "--setopt=coprcheck.gpgcheck=1" in body
    assert "--setopt=coprcheck.repo_gpgcheck=0" in body


def main():
    module = load_module()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        test_valid_matrix(module, tmp)
        test_wrong_status(module, tmp)
        test_tampered_rpm(module, tmp)
        test_missing_rpm(module, tmp)
        test_missing_srpm(module, tmp)
        test_bad_kernel_run(module, tmp)
        test_graphics_require_rename(module, tmp)
        test_graphics_reject_tampered_and_incomplete(module, tmp)
        test_copr_config_is_private_and_removed(module, tmp, _MonkeyPatch())
        test_project_create_is_idempotent(module, tmp)
        test_submit_parses_every_created_build(module, tmp)
        test_runtime_contract(module, tmp)
        test_extras_contract(module, tmp)
    test_project_listing_formats(module)
    test_run_id_validation(module, _MonkeyPatch())
    test_failed_run_rejected(module, _MonkeyPatch())
    test_missing_credentials(module, _MonkeyPatch())
    test_build_failure_is_not_success(module)
    test_submit_requests_nowait(module, tmp)
    test_build_waves_follow_dependencies(module)
    test_depends_covers_the_real_build_requires(module)
    test_published_sources_prefers_newest_success(module)
    test_plan_publication_compares_srpm_bytes(module, tmp)
    test_transient_copr_503_is_retried(module)
    test_graphics_are_in_the_publish_order(module)
    test_runtime_order(module)
    test_extras_order(module)
    test_build_scripts_ship_srpms()
    test_repo_file_contract()
    test_workflow_contract()
    test_device_verifier_contract()
    test_device_verifier_fetches_compressed_repodata()
    test_device_verifier_pubkey_is_at_repo_root()
    test_device_verifier_passes_setopt_as_separate_argv()
    test_script_has_no_hardcoded_token()
    print("OK: COPR publish validates the exact matrix and refuses unsafe publishes")


class _MonkeyPatch:
    """Minimal pytest-style monkeypatch for a stdlib-only test."""

    def __init__(self):
        self._saved = []

    def setenv(self, name, value):
        import os
        self._saved.append((name, os.environ.get(name)))
        os.environ[name] = value

    def delenv(self, name, raising=False):
        import os
        self._saved.append((name, os.environ.get(name)))
        os.environ.pop(name, None)

    def setattr(self, target, name, value):
        self._saved.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    def undo(self):
        import os
        for entry in reversed(self._saved):
            if len(entry) == 2 and isinstance(entry[0], str):
                name, value = entry
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            else:
                target, name, value = entry
                setattr(target, name, value)
        self._saved.clear()


if __name__ == "__main__":
    main()
