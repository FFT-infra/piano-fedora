%global debug_package %{nil}

Name:           xiaomi-piano-thp
Version:        0.2.0
Release:        10%{?dist}
Summary:        Pen initializer unit and touch and pen calibration data for Xiaomi Pad 8 Pro (piano)
License:        MIT
URL:            https://github.com/FFT-infra/piano-fedora
Source0:        %{name}-%{version}.tar.gz

ExclusiveArch:  aarch64

BuildRequires:  systemd-rpm-macros
# %install 用 python3 从 JSON 生成内核读取的电极校准 .cfg。构建容器里恰好
# 预装了 python3，COPR 的 mock 根没有，缺这一行整包在 %install 就失败。
BuildRequires:  python3
Requires:       systemd
Requires:       python3
Requires:       python3-evdev
# 本包拥有 piano-touch.service，它启动的 pen-control.py 走 Gio/GLib 连 BlueZ。
Requires:       python3-gobject
Requires:       bluez

Provides:       piano-touch = %{version}-%{release}

%description
Runtime data for the touchscreen and the Xiaomi Focus Pen (P81C) on Xiaomi Pad 8
Pro (SM8750 piano). The kernel decodes fingers and the pen; this package ships:
- piano-touch.service, which runs the BlueZ pen initializer from piano-runtime
- Pen calibration for the CSOT and BOE panels and the P81C radio parameters
- Per-panel finger electrode calibration for piano-touch-view

%prep
%autosetup

%build
# Nothing to compile: the package carries a unit, its drop-in and data files.

%install
mkdir -p %{buildroot}
cp -a usr etc %{buildroot}/
# 由单一真源 JSON 生成内核 nt36532e_ts 通过 firmware_request_nowarn() 读取的
# 电极映射与边缘拉伸配置，不入库第二份副本。
mkdir -p %{buildroot}%{_prefix}/lib/firmware/novatek
python3 - %{buildroot}%{_datadir}/piano/touch %{buildroot}%{_prefix}/lib/firmware/novatek <<'PY'
import json, sys
from pathlib import Path
src, dst = Path(sys.argv[1]), Path(sys.argv[2])
for vendor in ("boe", "csot"):
    cal = json.loads((src / f"piano-{vendor}.json").read_text())["calibration"]
    lines = [
        f"edge_base={cal['edge_base']}",
        f"edge_gain={cal['edge_gain']}",
        f"edge_size={cal['edge_size']}",
        "row_map=" + ",".join(str(x) for x in cal["row_map"]),
        "column_map=" + ",".join(str(x) for x in cal["column_map"]),
    ]
    (dst / f"piano-{vendor}-touch.cfg").write_text("\n".join(lines) + "\n")
PY
chmod 0644 %{buildroot}%{_prefix}/lib/firmware/novatek/piano-*-touch.cfg

%files
# piano-touch-view, pen-control.py 与 piano-pen-offline 归 piano-runtime：
# SunUEFI 从 pin 的 debian-piano overlay 与 linux/userspace/pen 生成它们。
# 在这里再放一份同名文件就有两个所有者，内容一旦分叉 rpm 会整单回滚。
%{_unitdir}/piano-touch.service
%config(noreplace) %{_sysconfdir}/systemd/system/piano-touch.service.d/20-fast-restart.conf
%dir %{_datadir}/piano/touch
%{_datadir}/piano/touch/piano-csot.json
%{_datadir}/piano/touch/piano-boe.json
%{_prefix}/lib/firmware/novatek/piano-csot-touch.cfg
%{_prefix}/lib/firmware/novatek/piano-boe-touch.cfg
%dir %{_datadir}/piano/pen
%{_datadir}/piano/pen/p81c-radio.json
%dir %{_datadir}/piano/pen/calibration
%{_datadir}/piano/pen/calibration/piano-csot.ini
%{_datadir}/piano/pen/calibration/piano-boe.ini

%post
# unit 与上游一致，没有 [Install]：79-piano-touch.rules 在 /proc/nvt_thp_stream
# 出现时用 SYSTEMD_WANTS 拉起，不在这里 enable。
%systemd_post piano-touch.service

%preun
%systemd_preun piano-touch.service

%postun
%systemd_postun_with_restart piano-touch.service

%changelog
* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.2.0-10
- 补上 BuildRequires: python3。%install 用 python3 生成电极校准 .cfg，而
  COPR 的 mock 构建根没有 python3（本地 podman 容器恰好预装了），0.2.0-9
  在 COPR build 11573196 的 %install 阶段 `python3: command not found` 失败

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.2.0-9
- 从现有 piano-{boe,csot}.json 在安装期生成 /usr/lib/firmware/novatek/piano-{boe,csot}-touch.cfg，
  供内核 nt36532e_ts 通过 firmware_request_nowarn() 动态加载逐屏电极映射与边缘拉伸参数

* Sat Nov 28 2026 FFT-infra <dev@piano.invalid> - 0.2.0-8
- 删掉 piano-thp-live 与仓库里编它的那份源码：手指与笔由内核解码，没有 unit 启动它，
  用户态的兜底是 piano-runtime 的 piano-touch-view。本包不再编译任何东西
- License 去掉 Apache-2.0：改编自 xiaomi-sheng-thp 的源码已不在包里

* Sun Nov 22 2026 FFT-infra <dev@piano.invalid> - 0.2.0-7
- piano-touch.service 跟到 SunUEFI edcf272：手指与笔改由内核解码，
  unit 只剩 BlueZ 笔初始化，启动 /usr/lib/piano/pen-control.py。
  已装设备上的旧 unit 指向已删除的 touch-input，不换 NEVRA 就升级不到

* Mon Nov 16 2026 FFT-infra <dev@piano.invalid> - 0.2.0-6
- 笔校准 INI 跟到上游 BSP 的普通 Focus Pen 参数，补 stylus_2 一组键值

* Sun Nov 15 2026 FFT-infra <dev@piano.invalid> - 0.2.0-5
- piano-touch 的快速重启 drop-in 由构建器直接写 rootfs 改为本包载荷，
  dnf upgrade 能送到已装设备，装配脚本不再覆盖 RPM 拥有的路径

* Tue Nov 10 2026 FFT-infra <dev@piano.invalid> - 0.2.0-4
- p81c-radio.json 补上 `slide`：与上游 BSP 副本逐字节一致。piano-runtime
  的 pen-bluetooth 要求这个键，缺了它每次开机都抛 KeyError 退出

* Mon Nov 09 2026 FFT-infra <dev@piano.invalid> - 0.2.0-3
- piano-touch.service 跟上游 pin 对齐：去掉 touch-start 预启动与
  piano-display 依赖，交给 79-piano-touch udev 规则激活

* Tue Oct 20 2026 FFT-infra <dev@piano.invalid> - 0.2.0-2
- 交还 touch-start/touch-input/pen-bluetooth/piano-touch-view 给 piano-runtime，
  本包不再重复拥有这批由 SunUEFI 生成的运行时文件

* Fri Oct 16 2026 FFT-infra <dev@piano.invalid> - 0.2.0-1
- Modularize THP touch and pen stack with 5-stage Kalman filtering and 32000x21360 calibration
