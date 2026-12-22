#!/usr/bin/env python3
"""省略文档时仅清理缺失的手册链接，保留运行时链接与有效手册。"""

import ast
import ctypes
import ctypes.util
import importlib.util
import json
import os
import shutil
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("finalizer", ROOT / "scripts/finalize-fedora-rootfs.py")
finalizer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(finalizer)

POWER_FILES = {
    "usr/lib/piano/power-button",
    "usr/lib/systemd/user/piano-power-button.service",
    "usr/lib/piano/plasma-power-button",
    "usr/lib/systemd/user/piano-plasma-power-button.service",
    "etc/udev/rules.d/70-piano-power-button.rules",
    "etc/systemd/logind.conf.d/piano.conf",
    "etc/dconf/db/local.d/00-power",
    "etc/xdg/powerdevilrc",
    "etc/environment.d/60-piano-display.conf",
}
POWER_HELPER_UNITS = ("piano-power-button.service", "piano-plasma-power-button.service")

# finalizer 的桌面相关函数都按桌面档分派，GNOME 是默认档。
GNOME = finalizer.piano_desktop.load("gnome", "44")
KDE = finalizer.piano_desktop.load("kde", "44")


def check_power_overlay_owner():
    """电源 overlay 由矩阵包拥有，运行时不再产出第二份同路径文件。

    矩阵里的 00-power 不是上游原样。SunUEFI 的 overlay 空闲后会自动 suspend
    （AC 600 秒、电池 300 秒），这台机器的睡眠/唤醒有已知问题，交付策略把两种
    自动睡眠都改成 nothing、把空闲消隐放宽到 300 秒。finalizer 的
    verify_power_overlay 就是这份策略的判据，所以这里用它判矩阵副本。看到
    SunUEFI checkout 时只报告上游是否已经跟上，不要求它保持"不安全"——上游
    改了策略就该重新评审，这个工作交给定期的上游跟踪。
    """
    package = ROOT / "packages" / "piano-fedora-configs"
    absolute = {"/" + name for name in POWER_FILES}
    for name in POWER_FILES:
        target = package / name
        assert target.is_file(), "piano-fedora-configs must ship the power overlay: " + name
    assert (package / "usr/lib/piano/power-button").stat().st_mode & 0o111

    sys.path.insert(0, str(ROOT / "tests"))
    from check_package_ownership import spec_paths
    declared = spec_paths(package / "piano-fedora-configs.spec")
    missing = sorted(absolute - declared)
    assert not missing, f"piano-fedora-configs.spec does not package {missing}"

    source = (ROOT / "scripts" / "build-device-runtime.py").read_text()
    assert "stage_power_overlay" not in source, (
        "build-device-runtime must not stage a second power overlay; "
        "piano-fedora-configs owns those five paths")
    # BSP 里那份 piano-usb.service 与 piano-linux-debug.service 抢同一个 UDC，
    # 装上去每次开机都会留一个 failed unit。跳过它和它的 udev 规则，别让这
    # 三个路径再回到载荷里。
    assert '"piano-usb.service", "79-piano-usb.rules", "usb-network"' in source, (
        "build-device-runtime must skip the BSP's duplicate USB gadget unit")

    def policy_root(base, files, fallback=None):
        """把一份 overlay 摆成 finalizer 眼里的安装树。

        两条 vendor wants 链接都由包提供，不按桌面档筛选。
        """
        for name in POWER_FILES:
            source = files / name
            if not source.is_file() and fallback is not None:
                source = fallback / name
            target = base / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
        wants = base / "usr/lib/systemd/user/graphical-session.target.wants"
        wants.mkdir(parents=True, exist_ok=True)
        for unit in POWER_HELPER_UNITS:
            link = wants / unit
            if not link.is_symlink():
                link.symlink_to("/usr/lib/systemd/user/" + unit)
        profile = base / "etc/dconf/profile/user"
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text("user-db:user\nsystem-db:local\n")
        return base

    with tempfile.TemporaryDirectory() as temporary:
        finalizer.verify_power_overlay(
            policy_root(Path(temporary) / "matrix", package), GNOME)

    sun = Path(os.environ.get("PIANO_TEST_SUNUEFI", ROOT / "build/test-sources/sunuefi"))
    overlay = sun / "linux/desktops/gnome/power-overlay"
    if overlay.is_dir():
        with tempfile.TemporaryDirectory() as temporary:
            upstream = policy_root(Path(temporary) / "upstream", overlay, fallback=package)
            try:
                finalizer.verify_power_overlay(upstream, GNOME)
            except ValueError:
                print("note: SunUEFI still auto-suspends; the matrix policy is the "
                      "reviewed divergence")
            else:
                print("note: SunUEFI's power policy now matches the delivery contract; "
                      "re-review it against the matrix copy before the next pin bump")
    else:
        print("SKIP: SunUEFI checkout unavailable; only the matrix policy was checked")


def check_kde_power_overlay_requires_its_helper():
    """两条 vendor wants 链接都在，单元条件决定当前会话跑哪一个。

    KDE 的 powerdevilrc 由包安装，合盖与电源键的动作值仍由
    verify_power_overlay 逐段核对。`PowerButtonAction=64` 会让 PowerDevil 在
    按下时抢先关屏，长按的关机对话框就看不见了。
    """
    package = ROOT / "packages" / "piano-fedora-configs"

    def build(base):
        for name in POWER_FILES:
            source = package / name
            if source.is_file():
                target = base / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
        wants = base / "usr/lib/systemd/user/graphical-session.target.wants"
        wants.mkdir(parents=True, exist_ok=True)
        for unit in POWER_HELPER_UNITS:
            (wants / unit).symlink_to("/usr/lib/systemd/user/" + unit)
        return base

    with tempfile.TemporaryDirectory() as temporary:
        root = build(Path(temporary) / "kde")
        finalizer.verify_power_overlay(root, KDE)
        # 少任何一条链接都是缺载荷，不再是"另一档串进来"。
        for unit in POWER_HELPER_UNITS:
            link = root / "usr/lib/systemd/user/graphical-session.target.wants" / unit
            link.unlink()
            try:
                finalizer.verify_power_overlay(root, KDE)
            except ValueError as error:
                assert "is not enabled" in str(error), error
            else:
                raise AssertionError("a missing power helper link was accepted")
            link.symlink_to("/usr/lib/systemd/user/" + unit)
        powerdevil = root / "etc/xdg/powerdevilrc"
        saved = powerdevil.read_text()
        powerdevil.write_text(saved.replace("PowerButtonAction=0", "PowerButtonAction=64"))
        try:
            finalizer.verify_power_overlay(root, KDE)
        except ValueError as error:
            assert "PowerButtonAction" in str(error), error
        else:
            raise AssertionError("a power key action that blanks before the dialog was accepted")
        powerdevil.write_text(saved)


def stage_packaged_static_files(root):
    """把矩阵包里的静态载荷摆进 fixture，模拟 DNF 安装后的树。"""
    # git 只记录可执行位，检出后的普通文件是 0644。两个调试文件靠 spec 的
    # %attr(0600) 收紧，所以 fixture 按 spec 的声明补权限，别让断言随检出
    # 环境的 umask 变化。
    private = {
        "etc/piano/linux-debug.conf": 0o600,
        "etc/NetworkManager/system-connections/piano-debug-ncm.nmconnection": 0o600,
    }
    for package in ("piano-fedora-configs", "piano-camera", "xiaomi-piano-thp"):
        source = ROOT / "packages" / package
        for path in sorted(source.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(source)
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            mode = private.get(str(relative))
            if mode is not None:
                target.chmod(mode)
    # tzdata 由基础系统带入，不属于三个本地矩阵包；finalizer 建 /etc/localtime
    # 前要确认这个 zoneinfo 文件在位，fixture 里补出 DNF 安装后的那一份。
    zoneinfo = root / "usr/share/zoneinfo/UTC"
    zoneinfo.parent.mkdir(parents=True, exist_ok=True)
    zoneinfo.write_bytes(b"TZif2\0UTC\0")


def fixture(root):
    alternatives = root / "etc/alternatives"
    man = root / "usr/share/man/man1"
    alternatives.mkdir(parents=True)
    man.mkdir(parents=True)
    (root / "usr/lib/modules/fixture").mkdir(parents=True)
    (alternatives / "apropos.1.gz").symlink_to("/usr/share/man/man1/apropos.man-db.1.gz")
    (man / "apropos.1.gz").symlink_to("/etc/alternatives/apropos.1.gz")
    (man / "present.1.gz").write_bytes(b"manual")
    (alternatives / "present-man").symlink_to("/usr/share/man/man1/present.1.gz")
    return alternatives, man


def launcher_fixture(root):
    binary = root / "usr/bin"
    target = root / "usr/share/org.gnome.Weather/org.gnome.Weather"
    binary.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"weather launcher")
    (binary / "gnome-weather").symlink_to("../../../../../../../usr/share/org.gnome.Weather/org.gnome.Weather")
    return binary, target


def check_login_power_policy_follows_the_profile():
    """logind-only 档的按键取值写进后置 drop-in，GNOME/KDE 档不写。

    piano.conf 的 ignore 是给桌面助手让路的。drop-in 必须排在它之后才能
    覆盖，否则 denial/niri/hyprland/server 上电源键和合盖依然没人处理。
    """
    package = ROOT / "packages" / "piano-fedora-configs"
    niri = finalizer.piano_desktop.load("niri", "44")
    denial = finalizer.piano_desktop.load("denial", "44")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        for name in POWER_FILES:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((package / name).read_bytes())
        wants = root / "usr/lib/systemd/user/graphical-session.target.wants"
        wants.mkdir(parents=True, exist_ok=True)
        for unit in POWER_HELPER_UNITS:
            (wants / unit).symlink_to("/usr/lib/systemd/user/" + unit)
        written = finalizer.stage_login_power(root, niri)
        assert written == [finalizer.piano_desktop.LOGIND_DROPIN], written
        assert written[0].rsplit("/", 1)[-1] > "piano.conf", written
        text = (root / written[0]).read_text()
        assert "HandlePowerKey=suspend" in text, text
        assert "HandlePowerKeyLongPress=poweroff" in text, text
        finalizer.verify_power_overlay(root, niri)
        (root / written[0]).write_text("[Login]\nHandlePowerKey=ignore\n")
        try:
            finalizer.verify_power_overlay(root, niri)
        except ValueError:
            pass
        else:
            raise AssertionError(
                "a logind drop-in that still ignores the power key was accepted")
        # Denial 由合成器通过 handle-power-key 抑制锁接管电源键，只让 logind 管合盖。
        written_denial = finalizer.stage_login_power(root, denial)
        assert written_denial == [finalizer.piano_desktop.LOGIND_DROPIN], written_denial
        denial_text = (root / written_denial[0]).read_text()
        assert "HandlePowerKey=ignore" in denial_text, denial_text
        assert "HandlePowerKeyLongPress=ignore" in denial_text, denial_text
        assert "HandleLidSwitch=suspend" in denial_text, denial_text
        finalizer.verify_power_overlay(root, denial)
    for desktop in ("gnome", "kde"):
        with tempfile.TemporaryDirectory() as temporary:
            context = finalizer.piano_desktop.load(desktop, "44")
            assert finalizer.stage_login_power(Path(temporary), context) == [], desktop


def check_debug_handoff(root, staged):
    """debug 交接只建两个 enable 链接；配置与 NM profile 由包安装。"""
    # 配置、NM profile 与串口 drop-in 属于 piano-fedora-configs 的 %files，
    # 不在 stage_boot_diagnostics 的返回清单里。
    expected = {
        "etc/systemd/system/multi-user.target.wants/piano-linux-debug.service",
        "etc/systemd/system/getty.target.wants/serial-getty@ttyGS0.service",
    }
    assert expected <= set(staged), sorted(set(staged))
    for name in ("etc/piano/linux-debug.conf",
                 "etc/NetworkManager/system-connections/piano-debug-ncm.nmconnection",
                 "etc/systemd/system/serial-getty@ttyGS0.service.d/20-piano-debug.conf"):
        assert name not in staged, f"finalizer still writes the packaged file: {name}"

    # 串口 getty 实例必须在 piano-linux-debug 之后，且保留账户认证（不启用自动 root shell）。
    dropin = root / "etc/systemd/system/serial-getty@ttyGS0.service.d/20-piano-debug.conf"
    text = dropin.read_text()
    assert "Requires=piano-linux-debug.service" in text
    assert "After=piano-linux-debug.service" in text
    assert not (root / "etc/systemd/system/multi-user.target.wants/piano-linux-serial.service").exists()

    # 两个 enable 链接指向正确的上游 unit。
    debug_link = root / "etc/systemd/system/multi-user.target.wants/piano-linux-debug.service"
    assert debug_link.is_symlink()
    assert str(debug_link.readlink()) == "/usr/lib/systemd/system/piano-linux-debug.service"
    getty_link = root / "etc/systemd/system/getty.target.wants/serial-getty@ttyGS0.service"
    assert getty_link.is_symlink()
    assert str(getty_link.readlink()) == "/usr/lib/systemd/system/serial-getty@.service"

    # 0600 来自 spec 的 %attr，不是检出的文件位；fixture 与 spec 两边都要对。
    # linux-debug.conf 不带 noreplace：usb= 的出厂值必须能在升级时换掉。
    spec_text = (ROOT / "packages/piano-fedora-configs"
                 "/piano-fedora-configs.spec").read_text()
    assert (f"%attr(0600,root,root) %config "
            "%{_sysconfdir}/piano/linux-debug.conf") in spec_text
    assert (f"%attr(0600,root,root) %config(noreplace) "
            "%{_sysconfdir}/NetworkManager/system-connections/"
            "piano-debug-ncm.nmconnection") in spec_text

    # linux-debug.conf：出厂 usb=off，shell=0、固定 ipv4、recovery=0、权限 600。
    # usb=acm-ncm 会把 USB-C 口绑成 device 角色并注销 xHCI，插上的键盘不枚举。
    config = root / "etc/piano/linux-debug.conf"
    body = config.read_text()
    assert "usb=off" in body and "usb=acm-ncm" not in body
    assert "shell=0" in body
    assert "ipv4=192.168.77.1/30" in body and "recovery_seconds=0" in body
    assert config.stat().st_mode & 0o777 == 0o600, oct(config.stat().st_mode & 0o777)

    # NM profile：600，按固定 dev MAC 匹配，静态地址、never-default、ipv6 disabled。
    profile = root / "etc/NetworkManager/system-connections/piano-debug-ncm.nmconnection"
    assert profile.stat().st_mode & 0o777 == 0o600, oct(profile.stat().st_mode & 0o777)
    body = profile.read_text()
    assert "[ethernet]" in body and "[match]" not in body
    assert "mac-address=02:87:50:00:00:01" in body
    assert "interface-name=" not in body, "must not bind a renameable interface name"
    assert "method=manual" in body and "address1=192.168.77.1/30" in body
    assert "never-default=true" in body
    assert "method=disabled" in body
    assert "method=auto" not in body and "method=dhcp" not in body


def check_login_password(root):
    """真实 chpasswd 输入必须非 locked、含真实换行，并能生成匹配默认口令的 shadow。"""
    user = finalizer.DEFAULT_PIANO_LOGIN
    password = finalizer.DEFAULT_PIANO_PASSWORD
    payload = finalizer.login_password_input(user, password)
    # 输入必须以真实换行结尾，且不能把 "\n" 当成两个字面字符送进 chpasswd。
    assert payload.endswith("\n") and not payload.endswith("\\n"), repr(payload)
    assert payload == f"{user}:{password}\n", repr(payload)
    assert "\n" not in payload[:-1], "payload must carry exactly one trailing newline"

    # 真实 shadow 生成需要 root。host-check 容器里 euid=0 但不装 sudo，直接调用
    # chpasswd；非 root 才退回 sudo -n。两者都不可用时只验证输入编码。
    chpasswd = shutil.which("chpasswd") or "/usr/sbin/chpasswd"
    if not Path(chpasswd).exists():
        print("SKIP: system chpasswd unavailable; only the encoded input was checked")
        return
    if os.geteuid() == 0:
        prefix = []
    elif shutil.which("sudo") and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode == 0:
        prefix = ["sudo", "-n"]
    else:
        print("SKIP: real chpasswd fixture requires root or passwordless sudo")
        return

    fx = root / "login-shadow"
    (fx / "etc").mkdir(parents=True)
    (fx / "etc/passwd").write_text(f"{user}:x:1000:1000::{('/home/' + user)}:/bin/bash\n")
    (fx / "etc/shadow").write_text(f"{user}:!:20001:0:99999:7:::\n")
    # 固定 SHA512，避免空 chroot 里没有 PAM/默认加密策略时的差异。
    subprocess.run([*prefix, chpasswd, "-c", "SHA512", "-R", str(fx)],
                   input=payload, text=True, check=True)
    field = None
    for line in (fx / "etc/shadow").read_text().splitlines():
        parts = line.split(":")
        if parts and parts[0] == user:
            field = parts[1]
    assert field and not finalizer.password_locked(field), f"chpasswd left the account locked: {field!r}"
    assert field.startswith("$6$"), f"expected a SHA512 hash, got: {field!r}"
    # python3.13 已移除 crypt 模块，用标准库 ctypes 绑定系统 libcrypt 的 crypt(3)。
    crypt = _libcrypt_crypt()
    if crypt is None:
        print("SKIP: no working libcrypt found; CI provides shadow-utils/libxcrypt")
        return
    assert crypt(password, field) == field, "default password does not reproduce the shadow hash"
    assert crypt(password + "x", field) != field, "a different password must not match"


def _libcrypt_crypt():
    """返回可用的 libcrypt crypt(3) 绑定；找不到返回 None（CI 由 shadow-utils/libxcrypt 提供）。"""
    import glob
    candidates = []
    found = ctypes.util.find_library("crypt")
    if found:
        candidates.append(found)
    candidates += ["libcrypt.so.2", "libcrypt.so.1", "libcrypt.so",
                   "/lib64/libcrypt.so.2", "/usr/lib64/libcrypt.so.2",
                   "/lib64/libcrypt.so.1", "/usr/lib/libcrypt.so.1"]
    # 一些发行版/容器把 libxcrypt 放在非标准前缀，按真实文件补齐候选。
    candidates += glob.glob("/nix/store/*libxcrypt*/lib/libcrypt.so.2")
    candidates += glob.glob(str(Path(sys.prefix) / "lib" / "libcrypt.so*"))
    for name in candidates:
        try:
            lib = ctypes.CDLL(name)
            lib.crypt.restype = ctypes.c_char_p
            lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            # 只有真能算出 crypt 的库才接受，避免选到 ABI 不兼容的 .so。
            if not lib.crypt(b"probe", b"$6$abcdefgh$"):
                continue
        except (OSError, AttributeError):
            continue

        def crypt(password, salt, _lib=lib):
            result = _lib.crypt(password.encode(), salt.encode())
            return result.decode() if result else None

        return crypt
    return None


def check_service_staging_order(root):
    """在 DNF 安装后的树执行 main 的真实服务准备顺序。"""
    root.mkdir()
    # 时钟单元、wait-display 单元与 collector 都由矩阵包安装；main() 的
    # stage_boot_diagnostics 只核对 collector 在位，不再写一份副本。
    stage_packaged_static_files(root)
    tree = ast.parse((ROOT / "scripts/finalize-fedora-rootfs.py").read_text())
    main_node = next(node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == "main")
    selected = []
    for node in main_node.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id in
                {"services", "hardware_files", "diagnostic_files"} for target in node.targets):
            selected.append(node)
        elif (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Name) and node.value.func.id == "chroot"
              and len(node.value.args) > 2
              and isinstance(node.value.args[1], ast.Constant)
              and node.value.args[1].value == "systemctl"
              and any(isinstance(arg, ast.Constant) and arg.value == "enable"
                      for arg in node.value.args[2:])):
            selected.append(node)
        elif (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Name)
              and node.value.func.id == "verify_power_overlay"):
            selected.append(node)
    assert len(selected) == 5, "service setup execution path changed; review this test"
    required = {"piano-clock-restore.service", "piano-clock-save.service",
                "piano-clock-save.timer", "piano-selinux-policy.service"}
    enabled = []

    def enable(guest, *command):
        assert guest == root and command[0:1] == ("systemctl",)
        assert "--global" not in command, "system units are enabled without --global"
        assert command[1:2] == ("enable",)
        assert required <= set(command[2:]), "enable path omitted required custom units"
        for name in required:
            unit = root / "usr/lib/systemd/system" / name
            assert unit.is_file(), "enable called before the unit was staged: " + name
        enabled.extend(command[2:])

    def verify_power(root, context):
        assert context["desktop"] == "gnome", "this fixture is the GNOME power contract"
        for name in finalizer.POWER_OVERLAY_FILES:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("fixture")
        wants = root / "usr/lib/systemd/user/graphical-session.target.wants"
        wants.mkdir(parents=True, exist_ok=True)
        for unit in POWER_HELPER_UNITS:
            link = wants / unit
            if not link.is_symlink():
                link.symlink_to("/usr/lib/systemd/user/" + unit)
        profile = root / "etc/dconf/profile/user"
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text("user-db:user\nsystem-db:local\n")
        dconf = root / "etc/dconf/db/local.d/00-power"
        dconf.parent.mkdir(parents=True, exist_ok=True)
        policy = ("[org/gnome/settings-daemon/plugins/media-keys]\npower-static=['']\n"
                  "[org/gnome/settings-daemon/plugins/power]\npower-button-action='nothing'\n"
                  "sleep-inactive-ac-type='nothing'\nsleep-inactive-battery-type='nothing'\n"
                  "ambient-enabled=false\nidle-dim=false\n"
                  "[org/gnome/desktop/session]\nidle-delay=uint32 300\n"
                  "[org/gnome/desktop/screensaver]\nlock-enabled=true\nlock-delay=uint32 0\n")
        dconf.write_text(policy)
        profile.write_text("user-db:user\n")
        try:
            finalizer.verify_power_overlay(root, GNOME)
        except ValueError as error:
            assert "does not include system-db:local" in str(error), error
        else:
            raise AssertionError("dconf profile without system-db:local was accepted")
        profile.write_text("user-db:user\nsystem-db:local\n")
        finalizer.verify_power_overlay(root, GNOME)
        for unsafe in (
                policy.replace("sleep-inactive-ac-type='nothing'", "sleep-inactive-ac-type='suspend'"),
                policy.replace("sleep-inactive-ac-type='nothing'", "# sleep-inactive-ac-type='nothing'"),
                policy.replace("[org/gnome/desktop/screensaver]", "[wrong/group]"),
                policy.replace("ambient-enabled=false", "ambient-enabled=true"),
                policy + "lock-enabled=false\n"):
            dconf.write_text(unsafe)
            try:
                finalizer.verify_power_overlay(root, GNOME)
            except ValueError:
                pass
            else:
                raise AssertionError("unsafe or inactive GNOME policy was accepted: " + unsafe)
        dconf.write_text(policy)
        # 少任何一条 vendor wants 链接都等于丢了包载荷，必须被判错。
        for unit in POWER_HELPER_UNITS:
            link = wants / unit
            link.unlink()
            try:
                finalizer.verify_power_overlay(root, GNOME)
            except ValueError as error:
                assert "is not enabled" in str(error), error
            else:
                raise AssertionError("GNOME image without a power helper was accepted")
            link.symlink_to("/usr/lib/systemd/user/" + unit)

    namespace = {"root": root, "chroot": enable, "context": GNOME,
                 "piano_desktop": finalizer.piano_desktop,
                 "stage_piano_hardware_fixes": finalizer.stage_piano_hardware_fixes,
                 "stage_boot_diagnostics": finalizer.stage_boot_diagnostics,
                 "verify_power_overlay": verify_power}
    exec(compile(ast.Module(body=selected, type_ignores=[]), "service-setup", "exec"), namespace)
    assert required <= set(enabled), "service enable path was never exercised"


def check_first_boot_ssh_key(root):
    """镜像不带预置 authorized_keys；首启公钥 unit 随包走并被 enable。

    公钥改成安装期注入以后，镜像里出现任何 `~/.ssh/authorized_keys` 都说明
    构建期又把它写了回去，发布物会带上某个人的权限入口。
    """
    package = ROOT / "packages" / "piano-fedora-configs"
    helper = package / "usr/lib/piano/first-boot-ssh-key"
    unit = package / "usr/lib/systemd/system/piano-first-boot-ssh-key.service"
    assert helper.is_file(), "piano-fedora-configs must ship the first-boot SSH key helper"
    assert helper.stat().st_mode & 0o111, "the first-boot SSH key helper must be executable"
    body = helper.read_text()
    for token in ("/boot/efi/piano-ssh-key.pub", "ssh-ed25519", "ssh-rsa",
                  "authorized_keys", "restorecon -RF", "chmod 0700", "chmod 0600"):
        assert token in body, "helper is missing " + token
    text = unit.read_text()
    for token in ("Type=oneshot", "ConditionPathExists=/boot/efi/piano-ssh-key.pub",
                  "After=local-fs.target", "Before=sshd.service",
                  "WantedBy=multi-user.target"):
        assert token in text, "unit is missing " + token

    sys.path.insert(0, str(ROOT / "tests"))
    from check_package_ownership import spec_paths
    declared = spec_paths(package / "piano-fedora-configs.spec")
    for path in ("/usr/lib/piano/first-boot-ssh-key",
                 "/usr/lib/systemd/system/piano-first-boot-ssh-key.service"):
        assert path in declared, f"piano-fedora-configs.spec does not package {path}"

    # The finalizer must enable the unit in the same list as the other staged
    # services; a unit that ships but never runs leaves password-only login.
    tree = ast.parse((ROOT / "scripts/finalize-fedora-rootfs.py").read_text())
    main_node = next(node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == "main")
    services = next(node for node in main_node.body
                    if isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "services" for t in node.targets))
    names = {value.value for value in services.value.elts}
    assert "piano-first-boot-ssh-key.service" in names, \
        "finalizer does not enable piano-first-boot-ssh-key.service"

    # Nothing in the image build writes an authorized_keys.
    for name in ("scripts/finalize-fedora-rootfs.py", "scripts/prepare-root-capacity.py"):
        code = "\n".join(line for line in (ROOT / name).read_text().splitlines()
                         if not line.lstrip().startswith("#"))
        assert "authorized_keys" not in code, f"{name} still writes authorized_keys"

    # Running the hardware staging on the packaged tree must not create one either.
    root.mkdir()
    stage_packaged_static_files(root)
    finalizer.stage_piano_hardware_fixes(root, GNOME)
    finalizer.stage_boot_diagnostics(root, GNOME)
    seeded = [path for path in root.rglob("authorized_keys")]
    assert not seeded, "the finalized image carries pre-provisioned SSH keys: " + str(seeded)
    assert not (root / "root/.ssh").exists() and not (root / "home/piano/.ssh").exists()


def main():
    check_power_overlay_owner()
    check_kde_power_overlay_requires_its_helper()
    check_login_power_policy_follows_the_profile()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        alternatives, man = fixture(root)
        (alternatives / "runtime").symlink_to("/usr/bin/missing-runtime")
        removed = finalizer.prune_missing_manpage_links(root)
        assert sorted(removed) == ["etc/alternatives/apropos.1.gz", "usr/share/man/man1/apropos.1.gz"], removed
        assert not (alternatives / "apropos.1.gz").is_symlink()
        assert not (man / "apropos.1.gz").is_symlink()
        assert (alternatives / "present-man").is_symlink()
        assert (man / "present.1.gz").read_bytes() == b"manual"
        assert (alternatives / "runtime").is_symlink(), "runtime failures must remain visible to the packager"
        assert finalizer.prune_missing_manpage_links(root) == [], "cleanup must be idempotent"
        binary, target = launcher_fixture(root)
        changes = finalizer.normalize_launcher_links(root)
        assert set(changes) == {"usr/bin/gnome-weather"}, changes
        assert (binary / "gnome-weather").resolve() == target
        assert (binary / "gnome-weather").read_bytes() == b"weather launcher"
        assert finalizer.normalize_launcher_links(root) == {}
        (binary / "bad").symlink_to("../../../etc/passwd")
        try:
            finalizer.normalize_launcher_links(root)
        except ValueError:
            pass
        else:
            raise AssertionError("an unexpected runtime escape was normalized")
        assert (binary / "bad").is_symlink()
        # The collector belongs to piano-fedora-configs. The finalizer must not
        # write a second copy over the RPM-owned path, so it refuses a rootfs
        # that lacks it.
        try:
            finalizer.stage_boot_diagnostics(root, GNOME)
        except ValueError:
            pass
        else:
            raise AssertionError("the finalizer must require the packaged collector")
        stage_packaged_static_files(root)
        collector = root / "usr/bin/piano-collect-boot"
        packaged = collector.read_bytes()
        staged = finalizer.stage_boot_diagnostics(root, GNOME)
        assert "usr/bin/piano-collect-boot" in staged
        assert collector.read_bytes() == packaged, "the finalizer overwrote the packaged collector"
        # 这些静态载荷都由矩阵包安装，finalizer 的返回清单里不能有它们。
        owners = {}
        for pkg in ("piano-fedora-configs", "piano-camera", "xiaomi-piano-thp"):
            for path in (ROOT / "packages" / pkg).rglob("*"):
                if path.is_file() and not path.is_symlink():
                    owners[str(path.relative_to(ROOT / "packages" / pkg))] = path.read_bytes()
        for name in (
                "etc/systemd/system/piano-camerad.service.d/20-camera-dependency.conf",
                "etc/systemd/system/piano-touch.service.d/20-fast-restart.conf",
                "etc/piano/camera.conf",
                "etc/wireplumber/wireplumber.conf.d/50-piano-camera.conf",
                "etc/udev/rules.d/70-piano-camera.rules",
                "etc/udev/rules.d/70-piano-power-button.rules",
                "etc/modules-load.d/piano-bwmon.conf",
                "etc/modules-load.d/piano-stats.conf",
                "etc/systemd/sleep.conf.d/piano.conf",
                "etc/systemd/system/qbootctl.service.d/piano.conf",
        ):
            assert name not in staged, f"finalizer still writes the packaged file: {name}"
            assert (root / name).read_bytes() == owners[name], name
        assert "Wants=piano-camera.service" in (
            root / "etc/systemd/system/piano-camerad.service.d/20-camera-dependency.conf"
        ).read_text()
        assert "monitor.libcamera = disabled" in (
            root / "etc/wireplumber/wireplumber.conf.d/50-piano-camera.conf").read_text()
        assert not (root / "etc/systemd/system/gdm.service.d/20-piano-display.conf").exists()
        assert (root / "usr/bin/piano-collect-boot").stat().st_mode & 0o111
        check_debug_handoff(root, staged)
        check_piano_hardware_fixes(root)
        check_first_boot_ssh_key(root / "ssh-key-fixture")
        check_modified_legacy_power_override_is_preserved(root / "legacy-power-fixture")
        check_service_staging_order(root / "service-order-fixture")
        check_login_password(root)
        daemon = root / "usr/bin/adsprpcd"
        daemon.write_bytes(b"daemon fixture")
        daemon.chmod(0o755)
        services = {}
        for name in ("usr/lib/systemd/system/adsprpcd-sensorspd.service",
                     "usr/lib/systemd/system/adsprpcd-sensorspd.service.d/20-fedora-daemon.conf",
                     "usr/lib/systemd/system/adsprpcd-sensorspd.service.d/30-adsp-library.conf"):
            unit = root / name
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text("[Service]\nExecStart=/usr/bin/adsprpcd sensorspd\n")
            services[name] = finalizer.sha256(unit)
        proof = {"fastrpc_daemon": {
            "commit": json.loads((ROOT / "sources.lock.json").read_text())["sources"]["fastrpc"]["commit"],
            "binary_sha256": finalizer.sha256(daemon), "service_sha256": services}}
        finalizer.verify_fastrpc_daemon(root, proof)
        unit.write_text("[Service]\nExecStart=/usr/bin/false\n")
        try:
            finalizer.verify_fastrpc_daemon(root, proof)
        except ValueError:
            pass
        else:
            raise AssertionError("modified FastRPC service accepted")
        unit.write_text("[Service]\nExecStart=/usr/bin/adsprpcd sensorspd\n")
        daemon.write_bytes(b"changed daemon fixture")
        try:
            finalizer.verify_fastrpc_daemon(root, proof)
        except ValueError:
            pass
        else:
            raise AssertionError("modified FastRPC daemon accepted")
        daemon.unlink()
        try:
            finalizer.verify_fastrpc_daemon(root, proof)
        except ValueError:
            pass
        else:
            raise AssertionError("missing FastRPC daemon accepted")
        check_kernel_install(root / "kernel-install-fixture")
    print("OK: manuals pruned, launcher normalized, runtime guards, debug handoff, "
          "kernel payload, device hardware fixes and default login password preserved")


def check_kernel_install(root):
    """kernel-piano 的 DNF 模块树必须逐字节等于本次封存内核。"""
    sys.path.insert(0, str(ROOT / "tests"))
    from kernel_fixture import make_kernel
    root.mkdir()
    kernel = make_kernel(root / "kernel", "7.3.0-fixture")
    release = "7.3.0-fixture"
    installed = root / "rootfs/usr/lib/modules" / release
    shutil.copytree(kernel / "modules/lib/modules" / release, installed)
    proof = finalizer.verify_kernel_install(root / "rootfs", kernel)
    assert proof == {"kernel_release": release, "module_count": 5,
                     "kernel_manifest_sha256": finalizer.sha256(kernel / "manifest.json")}, proof
    changed = next(installed.rglob("*.ko"))
    changed.write_bytes(changed.read_bytes() + b"drift")
    try:
        finalizer.verify_kernel_install(root / "rootfs", kernel)
    except ValueError as error:
        assert "module differs" in str(error), error
    else:
        raise AssertionError("a same-release kernel module tree with different bytes was accepted")


def check_piano_hardware_fixes(root):
    """真机修复必须成套出现：脚本可执行、单元被启用、模块随镜像走。"""
    old_logind = root / "etc/systemd/logind.conf.d/10-piano-powerkey.conf"
    old_dconf = root / "etc/dconf/db/local.d/00-piano-session"
    old_logind.parent.mkdir(parents=True, exist_ok=True)
    old_dconf.parent.mkdir(parents=True, exist_ok=True)
    old_logind.write_text("[Login]\nHandlePowerKey=ignore\n")
    old_dconf.write_text("[org/gnome/desktop/session]\nidle-delay=uint32 0\n"
                         "[org/gnome/desktop/screensaver]\nlock-enabled=false\n")
    staged = finalizer.stage_piano_hardware_fixes(root, GNOME)
    clock_stamp = root / "var/lib/piano-clock/last"
    assert clock_stamp.is_file(), "fresh image has no usable offline clock floor"
    seed = int(clock_stamp.read_text().strip())
    assert seed > 1735689600, "build clock floor is not a usable date"
    # 实际执行镜像中的 restore 脚本；只将绝对状态路径改到 fixture，并隔离 date/logger。
    fake_bin = root / "clock-fixture-bin"
    fake_bin.mkdir()
    date = fake_bin / "date"
    date.write_text('#!/bin/sh\ncase "$*" in\n'
                    '  "-u +%s") printf "%s\\n" "$PIANO_FIXTURE_NOW" ;;\n'
                    '  -u\\ -s\\ @*) printf "%s\\n" "$3" > "$PIANO_FIXTURE_SET" ;;\n'
                    '  *) printf "fixture time\\n" ;;\nesac\n')
    date.chmod(0o755)
    logger = fake_bin / "logger"
    logger.write_text("#!/bin/sh\nexit 0\n")
    logger.chmod(0o755)
    script = root / "clock-fixture-restore"
    script.write_text((root / "usr/libexec/piano-clock-restore").read_text().replace(
        "STAMP=/var/lib/piano-clock/last", "STAMP=" + shlex.quote(str(clock_stamp))))
    capture = root / "clock-fixture-set"
    environment = {**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                   "PIANO_FIXTURE_NOW": "0", "PIANO_FIXTURE_SET": str(capture)}
    subprocess.run(["/bin/sh", script], env=environment, check=True, capture_output=True)
    assert capture.read_text().strip() == "@" + str(seed), "offline 1970 boot was not corrected"
    capture.unlink()
    # systemd 的镜像 epoch 已把 1970 提到构建日，仍须继续恢复更晚的保存时间。
    subprocess.run(["/bin/sh", script], env={**environment, "PIANO_FIXTURE_NOW": str(seed - 3600)},
                   check=True, capture_output=True)
    assert capture.is_file() and capture.read_text().strip() == "@" + str(seed), \
        "an image-epoch clock newer than 2025 bypassed the saved clock floor"
    capture.unlink()
    subprocess.run(["/bin/sh", script], env={**environment, "PIANO_FIXTURE_NOW": str(seed + 3600)},
                   check=True, capture_output=True)
    assert not capture.exists(), "a sane running clock was overwritten"
    # 这里只核对装配期动作：时钟戳、编译后的策略模块、日志轮转覆写。
    expected = {
        "etc/logrotate.d/bootlog",
        "usr/share/piano/selinux/piano_hardware.pp",
        "etc/localtime",
        "var/lib/piano-clock/last",
    }
    assert expected <= set(staged), sorted(set(staged))
    localtime = root / "etc/localtime"
    assert localtime.is_symlink(), "fresh image has no /etc/localtime link"
    assert str(localtime.readlink()) == "/usr/share/zoneinfo/UTC", \
        "/etc/localtime must point at the tzdata UTC zone file"
    # 重跑一次仍是同一个链接：镜像不会因二次装配变成普通文件或改指向。
    assert finalizer.ensure_localtime_link(root) == "etc/localtime"
    assert localtime.is_symlink() and str(localtime.readlink()) == "/usr/share/zoneinfo/UTC"
    for name in ("usr/libexec/piano-clock-restore", "usr/libexec/piano-clock-save",
                 "usr/lib/systemd/system/piano-clock-restore.service",
                 "usr/lib/systemd/system/piano-clock-save.service",
                 "usr/lib/systemd/system/piano-clock-save.timer",
                 "usr/lib/systemd/system/piano-selinux-policy.service",
                 "etc/systemd/system/piano-clock-save.service.d/restore-first.conf"):
        assert name not in staged, f"finalizer still writes the packaged file: {name}"
    # 第二道校正：即使 sysinit 那次没生效，multi-user 也会再设一次。
    dropin = (root / "etc/systemd/system/piano-clock-save.service.d/restore-first.conf").read_text()
    assert "ExecStartPre=/usr/libexec/piano-clock-restore" in dropin
    assert not old_logind.exists() and not old_dconf.exists(), "legacy bring-up overrides survived"
    for name in ("piano-clock-restore", "piano-clock-save"):
        assert (root / "usr/libexec" / name).stat().st_mode & 0o111, name
    # 兜底脚本本身不能把坏时间写回去，也不该在没有戳时动手。
    save = (root / "usr/libexec/piano-clock-save").read_text()
    assert "1735689600" in save and ".last.tmp" in save
    restore = (root / "usr/libexec/piano-clock-restore").read_text()
    assert "1735689600" in restore and '"$saved" -gt "$now"' in restore
    # 策略模块必须与 .te 源码一起在镜像里，且有安装单元兜底。
    assert (root / "usr/share/piano/selinux/piano_hardware.pp").stat().st_size > 0
    unit = (root / "usr/lib/systemd/system/piano-selinux-policy.service").read_text()
    assert "semodule -i /usr/share/piano/selinux/piano_hardware.pp" in unit


def check_modified_legacy_power_override_is_preserved(root):
    root.mkdir()
    custom = root / "etc/systemd/logind.conf.d/10-piano-powerkey.conf"
    generated = root / "etc/dconf/db/local.d/00-piano-session"
    custom.parent.mkdir(parents=True)
    generated.parent.mkdir(parents=True)
    custom.write_text("[Login]\nHandlePowerKey=ignore\n# local admin note\n")
    generated.write_bytes(finalizer.LEGACY_POWER_OVERRIDES[generated.relative_to(root).as_posix()])
    try:
        finalizer.stage_piano_hardware_fixes(root, GNOME)
    except ValueError as error:
        assert "was modified; preserve it for review" in str(error), error
    else:
        raise AssertionError("modified legacy power override was silently removed")
    assert custom.read_text().endswith("# local admin note\n")
    assert generated.is_file(), "exact legacy file was removed before all paths were checked"
    assert not (root / "usr/lib/systemd/system/piano-clock-save.service").exists(), \
        "finalizer staged other changes before rejecting a modified override"


if __name__ == "__main__":
    main()
