%global debug_package %{nil}
# piano_dma_routes.py 与 piano_dma_contexts.py 由 piano-ram-hardware-prepare
# 按 SHA256 逐字节校验后 import；brp-mangle-shebangs 改写 #!/usr/bin/env python3
# 会破坏摘要并让启动期硬件校验拒载。
%global __brp_mangle_shebangs_exclude_from ^/usr/lib/piano/piano_dma_.*\.py$

Name:           piano-fedora-configs
Version:        0.1.0
Release:        27%{?dist}
Summary:        System configuration, hardware fixes and power management for Xiaomi Pad 8 Pro (piano)
License:        MIT AND BSD-2-Clause-Patent AND GPL-2.0-only
URL:            https://github.com/FFT-infra/piano-fedora
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  systemd-rpm-macros
Requires:       systemd
Requires:       qbootctl
Requires:       chrony
Requires:       util-linux
Requires:       f2fs-tools
Requires:       python3-evdev
# piano-power-button 用 gi.repository 的 Gio/GLib 走会话总线。
Requires:       python3-gobject
# 三档电源策略由 TuneD 的 sysfs 插件执行，tuned-ppd 给桌面提供 PowerProfiles 接口，
# 它自己依赖同版本的 tuned。
Requires:       tuned-ppd

# Replaces the older standalone piano-session-fixes package. The bound is
# written as `< %{version}-%{release}` so it can never reach this package's
# own provide; a hard-coded number silently becomes wrong the next time the
# version is bumped. piano-runtime is a real package again, so it must not be
# obsoleted here.
Obsoletes:      piano-session-fixes < %{version}-%{release}
Provides:       piano-session-fixes = %{version}-%{release}
# uperf-linux 的守护进程自己管 cpufreq 与 devfreq，会把 TuneD 写的上限改回去。
Obsoletes:      uperf-linux < 0.1.2-3
# TuneD 只定上限，过热降频靠内核温区。带 SoC 温区的板级 DTB 从这一版内核包才有。
Conflicts:      kernel-piano < 7.3.3-12

%description
System integration, hardware platform fixes, and power management configuration
for Xiaomi Pad 8 Pro (SM8750 piano) running Fedora:
- qbootctl A/B slot stability: automatically marks slot Successful: 1 on boot
- f2fs-root-shutdown hook: safely flushes F2FS checkpoint and remounts root read-only
- PMIC RTC software clock floor restore and periodic background save
- Gunyah hypervisor DT node masking to restore GNOME battery & power panel
- GNOME auto-rotation fake tablet mode daemon (SW_TABLET_MODE)
- Power key and hall sensor udev rules plus the per-desktop power-button user services
- Interconnect bwmon and RPMh stats module auto-loading
- Dual-boot SunUEFI / Android return launchers and polkit rules
- CPU schedutil 2ms rate limit tuning for instantaneous touch response
- Three TuneD power profiles with the tuned-ppd mapping, and a guard that keeps
  the ceilings down on a device tree without SoC cooling maps
- Chinese default locale and the pinyin input source for GNOME
- Static tablet chassis identification for systemd and desktop

%prep
%autosetup

%build
# Architecture-independent configurations and scripts; nothing to compile

%install
mkdir -p %{buildroot}
cp -a usr etc %{buildroot}/
# Fedora is merged-usr: /usr/local/sbin is a symlink to bin (owned by the
# `filesystem` package). Listing both /usr/local/bin/X and /usr/local/sbin/X
# therefore names the same inode twice, and rpm 6 aborts the whole transaction:
#
#   file /usr/local/sbin/piano-debug-bootstrap conflicts between attempted
#   installs of piano-fedora-configs-0.1.0-4.fc44.noarch and
#   piano-fedora-configs-0.1.0-4.fc44.noarch
#
# Only the canonical /usr/local/bin paths are shipped. Callers that spell the
# rescue helper as /usr/local/sbin/... still work, because that directory is a
# symlink to bin.
chmod 0755 %{buildroot}%{_bindir}/* %{buildroot}%{_libexecdir}/*
chmod 0755 %{buildroot}%{_prefix}/lib/systemd/system-sleep/* || true
chmod 0755 %{buildroot}/usr/local/bin/* %{buildroot}%{_prefix}/lib/piano/* || true
# DMA 校验模块由 piano-ram-hardware-prepare 按原文件 SHA256 import，不是可执行入口；
# 与 stage-rootfs-payload.py 保持 0644，避免 RPM brp-mangle-shebangs 改写首行。
chmod 0644 %{buildroot}%{_prefix}/lib/piano/*.py
ln -s sunuefi-next-boot %{buildroot}%{_bindir}/piano-next-boot

%files
# 这份 .repo 不带 noreplace：内核升级放开之后，已装设备上那份还带着
# exclude=kernel-piano，noreplace 会把它留成旧文件，升级永远拿不到内核。
# 与下面看门狗那条是同一个理由：要换掉的是文件内容，不是保护本地改动。
%config %{_sysconfdir}/yum.repos.d/piano-fedora-copr.repo
%config(noreplace) %{_sysconfdir}/dnf/libdnf5.conf.d/50-piano-kernel.conf
%config(noreplace) %{_sysconfdir}/chrony.d/piano.conf
%config(noreplace) %{_sysconfdir}/systemd/system/qbootctl.service.d/piano.conf
%config(noreplace) %{_sysconfdir}/systemd/sleep.conf.d/piano.conf
%config(noreplace) %{_sysconfdir}/systemd/logind.conf.d/piano.conf
%config(noreplace) %{_sysconfdir}/modules-load.d/piano-bwmon.conf
%config(noreplace) %{_sysconfdir}/modules-load.d/piano-stats.conf
# 不加 noreplace，跟上面几份不同，这是有意的。早先的 initramfs 用 printf
# 直接写这个文件，绕过 rpm 的 SELinux 事务，留下的副本标签是 unlabeled_t，
# systemd-modules-load 每次启动都被拒。`%config(noreplace)` 遇到已存在的文件
# 会把新版本落成 .rpmnew 并保留旧文件，那份 unlabeled_t 永远换不掉——实测
# 从故障态升级到 0.1.0-7 后 rpm -qf 认了主，ls -Z 仍是 unlabeled_t。
# 改成 %config（无 noreplace），升级时把旧文件存成 .rpmorig、装上带正确
# 标签的新文件，实测标签变回 modules_conf_t。
%config %{_sysconfdir}/modprobe.d/piano-blacklist-watchdog.conf
%config(noreplace) %{_sysconfdir}/udev/rules.d/70-piano-power-button.rules
%config(noreplace) %{_sysconfdir}/dconf/db/local.d/00-power
# KDE 的合盖动作在 0.1.0-16 之后从 0 改到 64，已装设备必须收到这份新文件。
# 不带 noreplace：用户改过的旧文件留成 .rpmsave，不会被 .rpmnew 挡住。
%config %{_sysconfdir}/xdg/powerdevilrc
%{_sysconfdir}/environment.d/60-piano-display.conf
%config(noreplace) %{_sysconfdir}/systemd/system/piano-clock-save.service.d/restore-first.conf
%config(noreplace) %{_sysconfdir}/systemd/system/serial-getty@ttyGS0.service.d/20-piano-debug.conf
# 不带 noreplace：旧默认值必须能在升级时换掉，否则已装设备的 USB-C 口
# 仍然停在 device 角色。
%attr(0600,root,root) %config %{_sysconfdir}/piano/linux-debug.conf
%attr(0600,root,root) %config(noreplace) %{_sysconfdir}/NetworkManager/system-connections/piano-debug-ncm.nmconnection

%{_unitdir}/piano-clock-restore.service
%{_unitdir}/piano-clock-save.service
%{_unitdir}/piano-clock-save.timer
%{_unitdir}/piano-charge-policy.service
%{_unitdir}/piano-fake-tablet-mode.service
%{_unitdir}/piano-physical-platform.service
%{_unitdir}/piano-first-boot-ssh-key.service
%{_unitdir}/xiaomi-charger-mode.service
%{_unitdir}/piano-wait-display.service
%{_unitdir}/piano-selinux-policy.service
%{_prefix}/lib/systemd/system-shutdown/f2fs-root-shutdown
%{_prefix}/lib/systemd/system-sleep/piano-charge-policy
%{_unitdir}/piano-linux-debug.service
%{_userunitdir}/piano-power-button.service
%{_userunitdir}/piano-plasma-power-button.service
%{_userunitdir}/piano-speaker-rotation.service
%{_userunitdir}/graphical-session.target.wants/piano-power-button.service
%{_userunitdir}/graphical-session.target.wants/piano-plasma-power-button.service
%{_userunitdir}/graphical-session.target.wants/piano-speaker-rotation.service

%{_libexecdir}/piano-clock-restore
%{_libexecdir}/piano-clock-save
%{_libexecdir}/piano-speaker-rotation
%{_libexecdir}/piano-wait-display
%{_libexecdir}/piano-fake-tablet-mode
%{_libexecdir}/piano-physical-platform
%{_libexecdir}/xiaomi-charger-mode
%{_libexecdir}/piano-thermal-guard
%{_prefix}/lib/piano/power-button
%{_prefix}/lib/piano/plasma-power-button
%{_prefix}/lib/piano/first-boot-ssh-key
%{_prefix}/lib/piano/piano-ram-hardware-prepare
%{_prefix}/lib/piano/piano-disk-hardware-prepare
%{_prefix}/lib/piano/piano_dma_routes.py
%{_prefix}/lib/piano/piano_dma_contexts.py
%{_prefix}/lib/piano/piano-boot-task-snapshot

%{_bindir}/piano-charge-policy
%{_bindir}/piano-collect-boot
%{_bindir}/piano-firmware-check
%{_bindir}/sunuefi-next-boot
%{_bindir}/piano-next-boot
%{_libexecdir}/sunuefi-next-boot-helper
/usr/local/bin/piano-debug-bootstrap
/usr/local/bin/piano-debug-stage

%{_prefix}/lib/tmpfiles.d/piano-machine-info.conf
%{_prefix}/lib/tmpfiles.d/cpufreq-schedutil.conf
%config(noreplace) %{_sysconfdir}/tuned/piano-ppd.conf
%config(noreplace) %{_sysconfdir}/locale.conf
%config(noreplace) %{_sysconfdir}/dconf/db/local.d/00-input-sources
%{_prefix}/lib/tuned/profiles/piano-power-saver/tuned.conf
%{_prefix}/lib/tuned/profiles/piano-balanced/tuned.conf
%{_prefix}/lib/tuned/profiles/piano-performance/tuned.conf
%{_unitdir}/tuned-ppd.service.d/50-piano-ppd.conf
%{_unitdir}/tuned.service.d/50-piano-thermal-guard.conf
%{_datadir}/piano/machine-info

%{_datadir}/applications/org.sunuefi.ReturnAndroid.desktop
%{_datadir}/applications/org.sunuefi.BootMenu.desktop
%{_datadir}/polkit-1/actions/org.sunuefi.boot-request.policy
%{_datadir}/polkit-1/rules.d/49-piano-boot-request.rules

%post
%systemd_post piano-clock-restore.service piano-clock-save.timer piano-charge-policy.service piano-fake-tablet-mode.service piano-physical-platform.service xiaomi-charger-mode.service
systemctl enable piano-clock-restore.service piano-clock-save.timer piano-charge-policy.service piano-fake-tablet-mode.service piano-physical-platform.service xiaomi-charger-mode.service qbootctl.service chronyd.service || :
# 两个电源键助手的 vendor wants 链接都由包提供，单元各自的
# ConditionEnvironment 决定当前会话跑哪一个，装配脚本不再按桌面档建链接。
# 旧安装把 piano-power-button 当 system 单元 enable 过，rpm 只会删
# /usr/lib/systemd/system 下的文件，那条链接会指向一个不存在的单元。这段必须
# 留在 %post，因为升级时 %preun 跑的是旧包的脚本。
# 旧进程还占着电源键的独占 grab，必须停掉，否则桌面收不到按键。
systemctl --no-reload disable piano-power-button.service >/dev/null 2>&1 || :
systemctl --no-reload stop piano-power-button.service >/dev/null 2>&1 || :
rm -f /etc/systemd/system/multi-user.target.wants/piano-power-button.service
if [ -x %{_bindir}/dconf ]; then
    %{_bindir}/dconf update || :
fi
systemd-tmpfiles --create %{_prefix}/lib/tmpfiles.d/piano-machine-info.conf %{_prefix}/lib/tmpfiles.d/cpufreq-schedutil.conf || :
# 0.1.0-10 起不再有 piano-boot-request-autoconfig.service。rpm 只删
# /usr/lib/systemd/system 下的 unit 文件，旧安装 enable 出来的
# /etc/systemd/system/multi-user.target.wants 链接会留下，指向一个不存在的
# unit。这段必须放在 %post：升级时 %preun 跑的是旧包的脚本，0.1.0-9 里没有
# 清理逻辑。
systemctl --no-reload disable piano-boot-request-autoconfig.service >/dev/null 2>&1 || :
rm -f /etc/systemd/system/multi-user.target.wants/piano-boot-request-autoconfig.service

%preun
%systemd_preun piano-clock-restore.service piano-clock-save.timer piano-charge-policy.service piano-fake-tablet-mode.service piano-physical-platform.service xiaomi-charger-mode.service

%postun
%systemd_postun_with_restart piano-clock-restore.service piano-clock-save.timer piano-charge-policy.service piano-fake-tablet-mode.service piano-physical-platform.service xiaomi-charger-mode.service

%posttrans
# 运行中的系统：uperf 在这次事务里卸掉了，带温区的设备树要到重启才生效。让守卫按
# 当前设备树判一次，正在跑的 TuneD 重启时过同一个检查。镜像构建里没有运行中的
# systemd，整段跳过。
if [ -d /run/systemd/system ]; then
    systemctl daemon-reload || :
    systemctl try-restart tuned.service || :
    %{_libexecdir}/piano-thermal-guard || :
fi

%changelog
* Wed Dec 23 2026 FFT-infra <dev@piano.invalid> - 0.1.0-27
- 新增 /etc/dnf/libdnf5.conf.d/50-piano-kernel.conf（installonly_limit = 2），配合
  kernel-piano 的 Provides: installonlypkg(kernel) 在 512 MiB ESP 下安全保留最近两代内核

* Wed Dec 23 2026 FFT-infra <dev@piano.invalid> - 0.1.0-26
- 新增只读自检命令 piano-firmware-check：核对 SunUEFI 传递给 Linux 设备树的只读
  NVMEM 节点（foursemi-re25 四路扬声器电阻校准、RTC 偏移）与 sched_ext 状态，
  当用户仅通过 DNF 升级 Linux 而活动槽 UEFI 核心滞后时给出明确升级提示

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-25
- 接入 chrony（chronyd.service + /etc/chrony.d/piano.conf makestep）并将 piano-clock-restore/save
  升级为基于 PMIC rtc0 增量偏移计算，离线关机后也能准确还原时间
- 新增 piano-charge-policy 工具、开机恢复服务与睡眠恢复钩子，持久化控制旁路停充
  （charge_behaviour）与充电上限阈值（charge_control_end_threshold）
- 新增桌面无关的 piano-speaker-rotation 用户服务，监听 iio-sensor-proxy 在倒置横屏时交换声道

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-24
- /usr/lib/piano/piano_dma_*.py 保持 0644 并从 brp-mangle-shebangs 排除：
  SunUEFI 6c7416b2 将两个校验模块首行改为 #!/usr/bin/env python3，0755 会触发
  RPM 改写 shebang 破坏 piano-ram-hardware-prepare 的 SHA256 核验
- power-button 与 70-piano-power-button.rules 同时支持 gpio-keys 与
  soc:piano-hall-ml：7.3.10 Kbuild 静态 DTB 将 SW_LID 合入 gpio-keys

* Mon Dec 21 2026 FFT-infra <dev@piano.invalid> - 0.1.0-23
- 跟到 SunUEFI 6c7416b2：引导请求工具切换为上游 sunuefi-next-boot /
  sunuefi-next-boot-helper（保留 /usr/bin/piano-next-boot 符号链接兼容），
  并同步更新桌面入口、polkit 策略、piano-ram-hardware-prepare 与两个 DMA 校验模块
  以适配 Kbuild 静态板级 DTB 的 /soc@0 节点路径

* Sat Nov 28 2026 FFT-infra <dev@piano.invalid> - 0.1.0-22
- 三档电源策略换成 SunUEFI 的 TuneD profile：sysfs 插件直接定 CPU 与 GPU 的频率
  上限，不再经 piano-power-mode 转给 uperf-linux。依赖 tuned-ppd，每个桌面档都有
  PowerProfiles 接口；uperf-linux 由本包 Obsoletes
- 平衡档的 CPU 上限取 2400000 / 3283200 kHz，比上游低：背面温区没有触发点，
  上游的上限下八核满载 8 分钟背面到 43 C 还在升，这组上限下是 35 C
- 加 piano-thermal-guard 作 tuned.service 的 ExecStartPre：运行中的设备树没有降频
  映射时按省电档封顶，TuneD 不启动。7.3.3-12 之前的板级 DTB 没有 SoC 温区，升级后
  到重启前、ESP 没写成、从上一代启动项启动都是这种情况
- 描述不再写 Fedora 44 / GNOME

* Mon Nov 23 2026 FFT-infra <dev@piano.invalid> - 0.1.0-21
- 删掉遮住发行版 dist-alsa.conf 的同名文件。内核早就有 CONFIG_SND_SEQUENCER=m，
  留着它 MIDI 与音序器软件拿不到 /dev/snd/seq

* Mon Nov 23 2026 FFT-infra <dev@piano.invalid> - 0.1.0-20
- linux-debug.conf 的出厂值从 usb=acm-ncm 改成 usb=off。acm-ncm 让开机时的
  piano-linux-debug 绑 ACM/NCM gadget，USB-C 口切成 device 角色，xHCI 注销，
  键盘鼠标都不枚举，denial 卡在没有虚拟键盘的锁屏。改后单元只做诊断就退出，
  冷启动实测角色 host。要用调试 gadget 把 usb= 改回 acm-ncm 再重启

* Mon Nov 16 2026 FFT-infra <dev@piano.invalid> - 0.1.0-19
- dist-alsa.conf 注释按当前内核 CONFIG_SND_SEQUENCER=m 的事实更正；
  Obsoletes 说明去掉写死的 piano-runtime 版本号

* Sun Nov 15 2026 FFT-infra <dev@piano.invalid> - 0.1.0-18
- GNOME 电源键单元的条件改成精确匹配 XDG_CURRENT_DESKTOP=GNOME。systemd 按
  字面比较，-17 里的 GNOME* 永远不成立，GNOME 会话两个助手都不启动；真机上
  已确认用户管理器里的值就是 GNOME

* Sun Nov 15 2026 FFT-infra <dev@piano.invalid> - 0.1.0-17
- 构建器直接写的静态文件收回 RPM：KDE 的 powerdevilrc 与 60-piano-display.conf、
  三份只差注释的 %config、相机与调试的 drop-in、等待显示的单元与脚本、
  SELinux 策略安装单元、日志轮转之外的调试落点都改由包提供，装配脚本不再
  覆盖 RPM 拥有的路径，rpm -V 不再把包内文件报成改过
- 两个电源键助手的 vendor wants 链接改由包提供，单元用
  ConditionEnvironment=XDG_CURRENT_DESKTOP 互斥：GNOME 那份精确匹配 GNOME
  经典会话，KDE 那份匹配 KDE。旧镜像按桌面档建的链接在升级后仍由 %post 清掉
- powerdevilrc 不带 noreplace：LidAction 从 0 改到 64 必须到达已装设备，
  用户改过的旧文件留成 .rpmsave
- 删掉 piano-runtime 的 Obsoletes/Provides：runtime 已是真包（0.2.0-5），
  旧的 `< %{version}-%{release}` 界不再命中，留着只会误导

* Sat Nov 14 2026 FFT-infra <dev@piano.invalid> - 0.1.0-16
- KDE 档加 `piano-plasma-power-button` 用户服务：短按调 PowerDevil 自己的
  "Turn Off Screen" 动作，长按开关机对话框。PowerDevil 的动作在按下时就
  触发，长按到 800 毫秒时屏已经黑且锁上，对话框看不见，所以 KDE 的电源键
  交回助手、`PowerButtonAction` 改成 NoAction；合盖仍由 PowerDevil 负责

* Sat Nov 14 2026 FFT-infra <dev@piano.invalid> - 0.1.0-15
- 电源键助手换成 SunUEFI 的 GNOME 实现：不再独占电源键，锁屏与熄屏走
  Mutter 的 PowerSaveMode 和 ScreenSaver 异步 D-Bus，随 graphical-session
  生命周期启停。单元改为 user 级，只在 GNOME 档启用

* Thu Nov 12 2026 FFT-infra <dev@piano.invalid> - 0.1.0-14
- 虚拟平板模式跟随上游 nanosic 的 `Nanosic WN8030 tablet mode` 节点。键盘盖
  接上时不把 `SW_TABLET_MODE` 置 ON，避免 libinput 屏蔽悬浮键盘触控板（#22）

* Tue Nov 10 2026 FFT-infra <dev@piano.invalid> - 0.1.0-13
- 默认中文：`/etc/locale.conf` 写 `zh_CN.UTF-8`，GNOME 输入源默认带
  `ibus`/`libpinyin`，配合 base 包里的 `glibc-langpack-zh`

* Tue Nov 10 2026 FFT-infra <dev@piano.invalid> - 0.1.0-12
- 补上 GNOME 的三档电源策略：三份 piano tuned profile 与 piano-ppd.conf，
  由 tuned-ppd.service.d 的 BindReadOnlyPaths 呈现给 tuned-ppd，不动 tuned
  自己拥有的 conffile

* Sun Nov 08 2026 FFT-infra <dev@piano.invalid> - 0.1.0-11
- 用同名 modprobe 配置遮住 alsa-lib 的 dist-alsa.conf，不再加载内核没有的 snd-seq

* Mon Oct 26 2026 FFT-infra <dev@piano.invalid> - 0.1.0-10
- 跟到 SunUEFI `0a8ec14`：上游在 `7dbabdc` 里删掉了 `/etc/piano/boot-request.json`
  整套机制，活动槽改为只读主备 GPT（两份头与条目 CRC 都校验）加高通 A/B 属性
  判定。`piano-next-boot` 与 `piano-next-boot-helper` 换成上游版本，
  `piano-next-boot-configure`、`piano-boot-request-autoconfig` 及其 service 一并
  删除。必须升 Release，否则 0.1.0-9 已装的设备不会失去这些文件

* Thu Oct 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-9
- udev 电源键规则改用真机上的盖子设备名：`hall_lid` 改成 `soc:piano-hall-ml`。
  旧名来自早期 DTS，规则从未匹配过任何设备，`event1` 因此没有 uaccess ACL；
  现在靠 piano 在 input 组的组权限才打得开。已经发布出去的同 NEVRA 包里内容
  不同，必须升 Release，否则 COPR 会对同一个 NVRA 给出两份不同的 RPM

* Wed Oct 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-8
- 放开内核在线升级：.repo 去掉 exclude=kernel-piano，改由 kernel-piano 的
  %posttrans 重建 initramfs 并重打 ESP 的 boot.img。这份 .repo 去掉 noreplace，
  否则已装设备上的旧文件会被留成 .rpmnew，排除规则永远消不掉

* Wed Oct 21 2026 FFT-infra <dev@piano.invalid> - 0.1.0-7
- 看门狗黑名单改由本包提供：initramfs 直接写 /etc/modprobe.d 会绕过 rpm 的
  SELinux 标签事务，留下 unlabeled_t 的无主文件，systemd-modules-load 被拒。
  已在 COPR 的 0.1.0-6 之后修复，必须升 Release 才能让 dnf upgrade 取到。
  这份文件不带 noreplace：已经处在故障态的设备升级时，noreplace 会把新版
  落成 .rpmnew、把 unlabeled_t 的旧文件留在原位，标签修不回来
* Tue Oct 20 2026 FFT-infra <dev@piano.invalid> - 0.1.0-6
- 收敛路径归属：收纳 xiaomi-charger-mode 与 logind 落点，交还 piano-boot-request
  给运行时（piano-next-boot-helper 要求的是那份原生实现），不再重复拥有
  SunUEFI 运行时派生的同一批文件
* Mon Oct 19 2026 FFT-infra <dev@piano.invalid> - 0.1.0-5
- Ship the COPR repository definition, with kernel-piano excluded from upgrades

* Fri Oct 16 2026 FFT-infra <dev@piano.invalid> - 0.1.0-4
- Package piano-ram-hardware-prepare, DMA route/context verifiers, and debug stage helpers into piano-fedora-configs

* Fri Oct 16 2026 FFT-infra <dev@piano.invalid> - 0.1.0-3
- Obsolete legacy piano-runtime, add boot-request autoconfig service and fix binary permissions

* Fri Oct 16 2026 FFT-infra <dev@piano.invalid> - 0.1.0-2
- Obsolete monolithic piano-session-fixes, add tmpfiles and machine-info tablet configs, drop conflicting plymouth bootlog

* Fri Oct 16 2026 FFT-infra <dev@piano.invalid> - 0.1.0-1
- Initial package for Xiaomi Pad 8 Pro (piano)
