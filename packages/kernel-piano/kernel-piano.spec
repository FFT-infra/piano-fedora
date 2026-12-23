%undefine _debugsource_packages
%global debug_package %{nil}
# Ship the sealed modules byte for byte. rpm's brp-strip runs `strip -g` over
# every ELF in the buildroot, which rewrites .symtab inside each .ko; the RPM
# then no longer matches the kernel artifact that build-image verifies against
# (stage-rootfs-payload.same_module_tree). Pointing __strip at a no-op keeps
# the payload identical, and the modules already carry a build-id, so no link
# has to be regenerated.
%global __strip /bin/true
%global _build_id_links none
%global KERNEL_VER 7.3.10
%global KERNEL_TAG piano-7.3.10
%global DEVICE_NAME piano
%global PLATFORM_NAME sm8750

# The real payload is produced by the build-kernel pipeline (SunUEFI
# artifacts/kernels/release), not by this spec. It is handed to rpmbuild as
# a tar of the kernel tree: Image, System.map, config, lib/modules/ and the
# composed board DTB with its manifest.
#
# This used to be optional: `%install` only ran `touch` on empty files and the
# payload copy was guarded by `if [ -d kernel-payload ]`. build-rpms.sh never
# created that directory, so the matrix shipped a kernel-piano RPM whose
# vmlinuz and DTB were 0 bytes. A system built from it has no kernel at all.
# The payload is now mandatory and verified, so the failure is loud.
%global kernel_payload_tar kernel-payload-%{KERNEL_VER}.tar.zst

Name:           kernel-piano
Version:        7.3.10
Release:        6.%{DEVICE_NAME}%{?dist}
Summary:        Mainline Linux kernel with hardware fixes for Xiaomi Pad 8 Pro (piano)
License:        GPL-2.0-only
URL:            https://github.com/blu-sharky/linux-piano
# No Source0 on purpose: the kernel is not built here. See the payload note above.
Source0:        %{kernel_payload_tar}

ExclusiveArch:  aarch64

# 提供 installonlypkg(kernel) 让 DNF5 将 kernel-piano 纳入多内核并存（配合
# piano-fedora-configs 的 /etc/dnf/libdnf5.conf.d/50-piano-kernel.conf
# installonly_limit = 2）。不提供 kernel / kernel-core / kernel-modules /
# kernel-modules-core，避免误满足发行版标准内核依赖。
# Linux 7.3.10 起每次内核构建的 release 自带 -b<epoch>-g<sha>（模块树目录互不冲突），
# 随包的工具与板级 DTB 也全部按 NVRA 装在 /usr/lib/piano/kernels/%{version}-%{release}/，
# 两代内核与各自完整的模块树可在设备端真实并存回滚。
Provides:       installonlypkg(kernel)

Requires:       dracut
Requires:       qbootctl
Requires:       f2fs-tools
# The root filesystem is F2FS; without the tools a rescue shell cannot repair it.
Requires:       linux-firmware
# %posttrans rebuilds the initramfs from the installed tree; that needs the
# interpreter, the static BusyBox it links applets to, blkid from util-linux,
# and depmod from kmod.
Requires:       python3
Requires:       kmod
Requires:       busybox
Requires:       util-linux
# 出厂是 BLS 布局，写启动项不需要 ukify。ESP 若被改成可选 UKI 布局，
# %posttrans 用 systemd-ukify 重打 UKI，stub 由 systemd-boot-unsigned 提供；
# 缺这两个工具时那条路径放弃写 ESP，BLS 布局的升级不受影响。
Requires:       systemd-ukify
Requires:       systemd-boot-unsigned

%description
Mainline Linux kernel adapted for Xiaomi Pad 8 Pro (SM8750 piano):
- F2FS root filesystem and Fedora SELinux label support
- FourSemi FS19xx amplifier hardware volume clamp (capped at 215)
- DPU dual-INTF slave CTL reset deferral to eliminate screen shutdown tearing (0038)
- Iris VPU35 hardware video decoder key frame support (0037)
- Gunyah Type-1 hypervisor guest isolation profile
- NT36532E SPI frame read timeout error retention

%prep
%setup -q -c -T
%{__tar} -I zstd -xf %{SOURCE0}

%build
# Nothing to compile: the kernel Image, DTB and modules arrive prebuilt from the
# pinned build-kernel pipeline. Rebuilding here would produce a different ABI
# from the one the external modules (piano-camera, thp) were built against.

%install
# Refuse to package an incomplete kernel. Every one of these has been observed
# missing at some point; a silent empty file is worse than a failed build.
test -s Image
test -s System.map
test -s config
test -d lib/modules
test -s board.dtb
test -s board-dtb.json

install -d %{buildroot}/boot
install -d %{buildroot}%{_prefix}/lib/modules

install -m 0644 Image    %{buildroot}/boot/vmlinuz-%{version}-%{release}
install -m 0644 System.map %{buildroot}/boot/System.map-%{version}-%{release}
install -m 0644 config   %{buildroot}/boot/config-%{version}-%{release}

# Modules keep the kernel's own release string (7.3.3-piano-sunuefi-cachy-optimize);
# the RPM version alone would not match the modules' vermagic.
cp -a lib/modules/. %{buildroot}%{_prefix}/lib/modules/
test -s "$(find %{buildroot}%{_prefix}/lib/modules -name 'modules.dep' | head -n 1)"

# Record which upstream commit this kernel came from, so a shipped image can be
# traced back without unpacking the RPM.
#
# The name still carries the package NVRA. A fixed
# /usr/share/piano/kernel-manifest.json collided when two packages owned it and
# rpm refused the whole transaction ("file ... conflicts with file from package
# kernel-piano-7.2.9-1"). The NVRA name also keeps leftover manifests
# distinguishable for piano-kernel-esp-update.
if [ -f manifest.json ]; then
    install -D -m 0644 manifest.json \
        %{buildroot}%{_datadir}/piano/kernel-manifest-%{version}-%{release}.json
fi

# 设备侧重建 initramfs 与重打 ESP 的工具及板级 DTB 全部按 NVRA 隔离在
# /usr/lib/piano/kernels/%{version}-%{release}/：既保持与本版内核同版本发布，
# 又确保 installonly 多内核并存时零路径冲突。板级 DTB 放在模块树之外，避免
# build-image 逐文件比对模块树时多出额外文件。
install -d %{buildroot}%{_prefix}/lib/piano/kernels/%{version}-%{release}
install -m 0755 piano-tools/f2fs-disk-bootstrap \
               piano-tools/piano-kernel-esp-update \
               %{buildroot}%{_prefix}/lib/piano/kernels/%{version}-%{release}/
install -m 0644 piano-tools/build-initramfs.py \
               piano-tools/piano_artifacts.py \
               board.dtb board-dtb.json \
               %{buildroot}%{_prefix}/lib/piano/kernels/%{version}-%{release}/

%files
/boot/vmlinuz-%{version}-%{release}
/boot/System.map-%{version}-%{release}
/boot/config-%{version}-%{release}
# 整个模块树归本包所有，包括 updates/ 里的 v4l2loopback：它按本内核的 ABI
# 编译，模块树的名字就是本内核的 release。piano-runtime 不再提供第二份。
%{_prefix}/lib/modules/*
%{_datadir}/piano/kernel-manifest-%{version}-%{release}.json
%dir %{_prefix}/lib/piano/kernels/%{version}-%{release}
%{_prefix}/lib/piano/kernels/%{version}-%{release}/f2fs-disk-bootstrap
%{_prefix}/lib/piano/kernels/%{version}-%{release}/piano-kernel-esp-update
%{_prefix}/lib/piano/kernels/%{version}-%{release}/build-initramfs.py
%{_prefix}/lib/piano/kernels/%{version}-%{release}/piano_artifacts.py
%{_prefix}/lib/piano/kernels/%{version}-%{release}/board.dtb
%{_prefix}/lib/piano/kernels/%{version}-%{release}/board-dtb.json

%preun
# installonly 淘汰旧内核或用户手动 dnf remove 坏内核时，安全清理它对应的 ESP
# 启动项并按需把 loader.conf default 切回当前运行内核。工具内置三道保护
# （不删正在运行的内核、不删最后一条启动项、不删仍被其他 manifest 引用的 release）。
ESP=/boot/efi
if [ ! -d "$ESP/loader/entries" ] && [ ! -d "$ESP/EFI/Linux" ]; then
    exit 0
fi
MANIFEST=%{_datadir}/piano/kernel-manifest-%{version}-%{release}.json
TOOLDIR=%{_prefix}/lib/piano/kernels/%{version}-%{release}
if [ -f "$MANIFEST" ] && [ -x "$TOOLDIR/piano-kernel-esp-update" ]; then
    RELEASE=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["kernel_release"])' "$MANIFEST" 2>/dev/null || true)
    if [ -n "$RELEASE" ]; then
        "$TOOLDIR/piano-kernel-esp-update" --remove-release "$RELEASE" --manifest "$MANIFEST" || :
    fi
fi

%posttrans
# 设备侧升级：depmod 之后重建 initramfs，再为刚装上的内核写一条 systemd-boot
# 启动项。出厂是 BLS 布局（/linux/<release>/ 与 /loader/entries/），工具也认
# 可选的 UKI 布局。镜像构建（dnf --installroot）里没有 ESP 载荷，直接跳过；
# 判据是 ESP 上有没有启动项，而不是靠调用方传参，%posttrans 拿不到上下文。
ESP=/boot/efi
if [ ! -d "$ESP/loader/entries" ] && [ ! -d "$ESP/EFI/Linux" ]; then
    echo "piano: no ESP boot entries at $ESP; skipping the boot entry update"
    exit 0
fi
# manifest 与工具均按 NVRA 存放，盘上在 installonly 下会并存两代。这里显式点名
# 刚装上的这一份，不让工具在多份之间猜。
MANIFEST=%{_datadir}/piano/kernel-manifest-%{version}-%{release}.json
TOOLDIR=%{_prefix}/lib/piano/kernels/%{version}-%{release}
[ -f "$MANIFEST" ] || exit 1
RELEASE=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["kernel_release"])' "$MANIFEST") || exit 1
[ -d "/usr/lib/modules/$RELEASE" ] || exit 1
depmod -a "$RELEASE" || exit 1
"$TOOLDIR/piano-kernel-esp-update" --release "$RELEASE" --manifest "$MANIFEST" --dtb-dir "$TOOLDIR" || exit 1

%changelog
* Wed Dec 23 2026 FFT-infra <dev@piano.invalid> - 7.3.10-6.piano
- 启用 DNF5 双内核 installonly 真实回滚：新增 Provides: installonlypkg(kernel)，
  将随包工具与 board.dtb/board-dtb.json 迁入按 NVRA 隔离的
  /usr/lib/piano/kernels/%{version}-%{release}/ 目录，并新增 %preun 安全清理钩子
  （piano-kernel-esp-update --remove-release），确保旧内核在 systemd-boot 回退时
  保留完整 /usr/lib/modules/<release>/ 模块树且卸载坏内核时自动切回 loader.conf default
* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 7.3.10-5.piano
- 跟到 SunUEFI 216a9635：合入 FourSemi 扬声器保护与只读 NVMEM 电阻校准回读、
  Dolby DAP 播放预增益联动、双侧边麦克风立体声录音与原厂降噪、合盖后触控板
  中断防打断深度睡眠、PPS 直充原厂温控与防电荷泵过流策略及 QCOM_PMIC_PDCHARGER_ULOG

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 7.3.10-4.piano
- 内核启用 CONFIG_FUNCTION_TRACER=y（自动开启 ARM64 DYNAMIC_FTRACE / BPF trampoline），
  修复 phonewave/aleph2 等 sched_ext BPF 调度器附加 scx_lib_init_probe 时报 -ENOTSUPP

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 7.3.10-3.piano
- piano-kernel-esp-update 写完新启动项后原子更新 /loader/loader.conf 的 default 行：
  SunUEFI 不支持 SetVariableRT（efivarfs 只读），缺 default 行时 systemd-boot 按版本
  号排序，同主版本只差 git 短哈希的内核（如 g6a79f5209e09 vs g403ec13d3d3a）会把
  新内核排在旧内核后面导致重启仍进旧内核

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 7.3.10-2.piano
- nt36532e 内核触控驱动合入 5 级自适应定点滤波、连续尾域质心、匈牙利多指追踪、
  掌压锁存衰减、1 帧落指消抖、260/180 双阈值迟滞与动态逐屏电极校准加载，
  默认关闭 BOE 屏易丢帧的 idle_scan（保留全套运行时模块参数）
- 内核启用 CONFIG_SCHED_CLASS_EXT=y（帧感知 BPF 调度器）与 CONFIG_NTSYNC=m（ARM64 Wine/Steam）

* Mon Dec 21 2026 FFT-infra <dev@piano.invalid> - 7.3.10-1.piano
- 跟到 SunUEFI 6c7416b2 的 Linux 7.3.10 封存序列（539 条补丁），不再分叉维护历史下游源码补丁
- 板级 DTB 切换为内核 Kbuild 编译的静态 qcom/sm8750-xiaomi-piano.dtb（内建 SoC 温区、
  LLCC、PMIC 测温、UFS 供电复位、NFC、磁吸键盘休眠与 DP HBR2）
- 补齐 Fedora 所需的 CONFIG_PSI=y、CONFIG_WIREGUARD=m、CONFIG_USB_UAS=m 与上游 BTF 配置

* Sat Nov 28 2026 FFT-infra <dev@piano.invalid> - 7.3.3-12.piano
- 板级 DTB 补上 SoC 温区：47 个 tsens 温区取自这个内核自己的 sm8750.dtsi，
  九个 CPU 温区到 95 °C 被动降频，GPU 温区绑到 GPU 降频。此前的设备树没有
  SoC 温区，过热时内核不降频
- 内核与模块同 7.3.3-11，只换设备树

* Thu Nov 26 2026 FFT-infra <dev@piano.invalid> - 7.3.3-11.piano
- 板级 DTB 随包发布，%posttrans 写进 ESP：此前升级沿用 ESP 上旧的 DTB，
  内核跟到 SunUEFI v1.0.0 后设备树里缺独立的 CSI2 PHY 节点，相机起不来
- 同一个 release 重写载荷时逐个文件原子替换，条目不再有指向空目录的窗口
- 不再带 /boot/dtb 下那份没叠 overlay 的 vendor DTB

* Wed Nov 25 2026 FFT-infra <dev@piano.invalid> - 7.3.3-10.piano
- ESP 只保留当前与一套回退的启动项；正在运行的内核始终保留，
  避免新内核起不来时把回退项清掉

* Wed Nov 25 2026 FFT-infra <dev@piano.invalid> - 7.3.3-9.piano
- 封存序列跟到 SunUEFI v1.0.0（a6c321d）：上游 290 条，自有 36 条后移到
  0465–0500，末端树 e08cdb7d → 5a404cc5。上游新增相机 CSI2 PHY 重构、
  触屏关屏不阻塞显示管线（0464）与关屏充电查询修复；0464 与自有 0468
  （panel vendor/THP 字符设备）同区域，两者按顺序重放无冲突

* Sun Nov 22 2026 FFT-infra <dev@piano.invalid> - 7.3.3-8.piano
- ESP 升级按固件契约选目标：ESP 上没有 systemd-boot 时写固定的
  /EFI/Linux/sunuefi.efi，不再写固件从不读取的版本化文件名

* Sun Nov 22 2026 FFT-infra <dev@piano.invalid> - 7.3.3-7.piano
- 封存序列跟到 SunUEFI edcf272：上游 261 条（新增 q6apm/audioreach 五条与
  音频 DAP 一条），自有 36 条后移到 0261–0296，末端树 b2107541 → a152a01d

* Mon Nov 17 2026 FFT-infra <dev@piano.invalid> - 7.3.3-6.piano
- 封存序列跟到 SunUEFI 18274377：上游 126 条（新增 GT9764BA 镜头驱动与
  绑定两条，排除与用户态卡尔曼冲突的 0095 及依赖它的 0122–0124），
  自有 35 条后移到 0127–0161，末端树 472ad593 → f92d2647

* Mon Nov 16 2026 FFT-infra <dev@piano.invalid> - 7.3.3-5.piano
- 内核补丁序列跟到 SunUEFI 30e23d75，重放封存序列并去掉 uefi-ebs-identity

* Sun Nov 15 2026 FFT-infra <dev@piano.invalid> - 7.3.3-4.piano
- 去掉 kernel / kernel-core / kernel-modules / kernel-modules-core 这四个
  provides。DNF 按它们判定 installonly，而模块树目录只跟编译期 release 走，
  新旧 Release 争同一批文件，`dnf upgrade` 在安装阶段报 file conflict（-3
  在真机上撞到，没有装上）。改成普通升级，`%posttrans` 照旧重建 initramfs
  并重打 UKI

* Sun Nov 15 2026 FFT-infra <dev@piano.invalid> - 7.3.3-3.piano
- 重发同一内核载荷，给设备上的 dnf upgrade 一个可见的新 NVRA。`%posttrans`
  会重建 initramfs 并重打 ESP 上的 UKI；这条自动路径要在真机上验完才记账，
  在验证前不写成已通过

* Tue Nov 10 2026 FFT-infra <dev@piano.invalid> - 7.3.3-2.piano
- 内核发布串从 -piano-sunuefi-cachy 变成 -piano-sunuefi-cachy-optimize，模块树
  目录随之改名。同一 NVRA 的下一个 Release 是设备侧 dnf 唯一能看见这次替换的
  途径，否则已装系统继续跑旧内核，只有新装机拿到新载荷
- 编译器换成固定的 LLVM 23.1.5，打开 O3、ThinLTO 与 Oryon-1 调度模型

* Sun Nov 08 2026 FFT-infra <dev@piano.invalid> - 7.3.3-1.piano
- 跟到 SunUEFI 8b0fc42d 的 stable 7.3.3。封存序列整体重放，上游 41 行加本仓库
  38 行共 79 行全部 clean apply，`target_tree` 为 `2d19373cafae`；补丁号随之
  重排到 0042–0079
- 板级 overlay 按上游 `release.json` 补到 18 个，新增 DisplayPort、蓝牙 NVM
  与 IR SPI 控制器；UFS 补丁改用上游的 `EnsureDeviceActive()`
- 打包版本号随内核升到 7.3.3，NVRA 变化让 installonly 升级替换内核载荷

* Sun Nov 08 2026 FFT-infra <dev@piano.invalid> - 7.3.0-5.piano
- 内核按 Fedora 做法补上 firewalld 需要的十个 conntrack helper，全部为模块；
  设备侧 dnf 升级需要新的 NVRA，否则同版本号不会替换内核载荷

* Mon Oct 26 2026 FFT-infra <dev@piano.invalid> - 7.3.0-4.piano
- 封存序列补齐到 55 行（`target_tree` 仍是 `81983254f51a`），整核重编
  `MAKE_EXIT=0`，Image 48650752 字节、0 error。补的是上游 2026-10 那批
  cherry-pick 的主线修复，含 `0055` 的 iris 关电线程化 IRQ 退出

* Thu Oct 22 2026 FFT-infra <dev@piano.invalid> - 7.2.9-3.piano
- manifest 按 NVRA 命名：installonly 升级时新旧内核不再争同一个
  /usr/share/piano/kernel-manifest.json，rpm 事务得以完成

* Thu Oct 22 2026 FFT-infra <dev@piano.invalid> - 7.2.9-2.piano
- 内核纳入设备侧 dnf 升级：%posttrans 重建 initramfs 并重打 ESP 的 boot.img，
  失败时旧文件保持不动；v4l2loopback 改由本包拥有，外部模块跟着内核走

* Thu Oct 22 2026 FFT-infra <dev@piano.invalid> - 7.2.9-1.piano
- Standalone kernel packaging spec with F2FS, DPU, Iris, and FS19xx hardware limit patches
