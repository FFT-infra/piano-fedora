# 上游跟踪

所有构建消费的提交均锁定在 `sources.lock.json`。SunUEFI 跟正式 release：锁条目带 `tag`，`commit` 是该 tag 指向的提交，两次 release 之间落在 `main` 上的提交不跟。其余条目各锁在 `ref` 所指分支上的一个提交。`docs/upstreams.json` 登记全部上游：带 `lock_key` 的行与锁条目一一对应，其余是研究对照仓库，不参与构建。修改文档或查看最新上游动态不会改变已发布镜像的来源。

## 对照基准 pin

`sources.lock.json` 中两条 pin 仅用于 CI 对照任务、禁止进入任何出货构建路径：

- `vendor-kernel`（`android_kernel_xiaomi_piano`）：仅用于 `compare-vendor-dt.py` 核对设备树 overlay 节点。
- `vendor-blobs`（`android_vendor_xiaomi_piano`）：覆盖 148 个厂商仓库文件，仅与出货固件（含 `runtime/matrix-owned-paths.txt` 99 个路径）比对摘要。

`packages/xiaomi-piano-firmware` 在 `%prep` 校验基础 tarball 自带 99 项 `SHA256SUMS`；其上层通过 SunUEFI `config/release.json` 的 `firmware.overlays`（当前 10 份、109 个文件，来自 OS4.0.6.0.XPYCNXM，含 `hyperos4-{adsp,cdsp,fingerprint}`、`piano-display` 及相关外设固件）按清单 SHA256 落盘，由 `tests/check_firmware_overlays.py` 强制锁定与 `sunuefi` pin 一致。

## 自动漂移检查与换 Pin 原则

`.github/workflows/upstream-watch.yml` 每周一运行 `scripts/audit-upstreams.py --execute` 并调用 `scripts/upstream-watch.py`，拿锁定的 `commit` 与上游当前提交比较：带 `tag` 的条目比最新正式 release 的 tag 所指提交，其余比 `ref` 分支头。

- 白名单纯用户态组件（`crosvm`、`librevm`、`piano-sensors`）发生漂移时，在 `upstream-drift` issue 中附带建议 `upstream-watch.py bump` 命令，由维护者审阅后手工更新。
- 内核、UEFI、相机/触控、固件与 `debian-piano` 以及非白名单的厂商树漂移仅开 issue 报告；`upstreams.json` 里不带 `lock_key` 的对照仓库不进这份报告，通过本地手工执行 `audit-upstreams.py --execute [--record-baseline]` 人工复核。

每次跟进上游变更前：完整比对上游具体 commit 与代码差异，复核受影响的补丁 `series.json`、构建容器、DTB/内存交接合同及全链重编产物；绝对不能混用旧二进制或直接照搬上游 16 GB 机器上的设备结论。

## `216a9635` 固件的设备验证范围

`sunuefi` 锁到 `216a9635` 之后，这个 pin 的 UEFI 固件已在一台参考平板上经 Android 侧模块升级实测。平板上是经 COPR 就地升级上来的 `denial` 档系统，没有用 `v45.14` 镜像重装。换 pin 后下表作废，按新固件重做。

| 验证面 | 已通过内容 | 尚未覆盖 |
| --- | --- | --- |
| 固件产物 | 这个 pin 上 `build-uefi`（run `51106795831`）产出的模块载荷：`fd.bin` SHA256 `7a6008bf8bf60a1f4e1b62125e3b242e6cf16d5a3237711b1be6f8c0e6a953ff`、`app.bin` SHA256 `08607e038e1b78f7f3df12fc557f9fe1324b50de1a245c41c1c3d6b20ab843cd`，与 `v45.14` 五档 `build-bundle` 使用同一次 UEFI 构建 | 无 |
| 换固件（Android 模块） | 在 Android 侧经 KernelSU 安装 `SunUEFI-Piano-1.0.0.zip`（versionCode 11），执行 `manager.sh reinstall` 原地升级活动槽 `boot_b`（`WRITTEN_READBACK_VERIFIED`、`restored_source_verified: true`、`canonical_wrapper_verified: true`）并安装早期存储维护 `/metadata/sunuefi/storage-early.rc` | 从原始 GPT 开始的首次安装 |
| 往返切换与直启 | 切换至 Android（`target: 0`）重启激活模块（WebUI 与 Action 均就绪），再切换至 Linux（`target: 2`）直启进入 Fedora `denial` 桌面；`uname -r` 为 `7.3.10-piano-sunuefi-cachy-optimize-b1797256480-g5363d686ea55`，系统与用户态均 0 个 failed unit，0 条 SELinux AVC 拒绝 | 其余四档桌面镜像的冷装与原厂 Recovery |
| 只读 NVMEM 校准交接 | Linux 设备树检出 `/sys/firmware/devicetree/base/reserved-memory/nvram@cf7b9000/nvmem-layout/foursemi-re25@0` 与 `nvram@cf7be000/nvmem-layout/offset@0`；四路功放自动进入 FourSemi 保护 243 增益档，WirePlumber `dap-playback-level.lua` 联动与 48 kHz 立体声双麦录音通过 | 外接 DisplayPort 音频路由 |
| 调度与伴随服务 | `aleph2`（`sched_ext`）开机自启并经休眠唤醒保持活跃；`battery-statsd` 经 udev 规则等待系统电池就绪后冷启动正常；`ufs-boot-lpm` 冷启动正常 | 长时间满载与多轮挂起稳定性压测 |

[PR 验收门槛](internals.md#pr-验收门槛)要求的首次分区安装与同一流水线镜像的冷装不在上表范围内，这组结果不能记作完整冷装真机验收。

## 核心补丁分叉与策略

本仓库内核补丁集（`patches/kernel/`）在封存上游 Linux 7.3.10 的 553 条补丁之后追加自有 1 条适配补丁（`0773-LOCAL-input-nt36532e-adaptive-filter-and-calibration.patch`，共 554 条）。`patches/kernel/0001` 改写 `config/release.json` 启动参数，`0002` 追加触控补丁并更新 `patches/linux/7.3/series.json` 的 `target_tree`；各组补丁的 `series.json` 均记录目标文件摘要，由 `apply-patches.py --check` 逐条核对。其余 Fedora 临时重编包的移除条件记录于 `scripts/fedora-overlays.json`。主要策略包括：

- **内核与触控解码**：启用 LLVM 23.1.5 + ThinLTO + `-O3` + `CONFIG_ARM64_PIANO_OPTIMIZE`；在上游内核 IRQ 线程手指/笔解码基线上合入 `0773`（64 位 Q16.16 定点 5 级自适应滤波、连续尾域质心、匈牙利多指追踪、掌压锁存与动态逐屏电极校准），`/proc/nvt_thp_status` 输出 `kernel_input: enabled` 时由用户态 `piano-touch-view` 自动退避。
- **调度、虚拟化与兼容开关**：`patches/kernel-tuning` 开启 `CONFIG_SCHED_CLASS_EXT=y`、`CONFIG_FUNCTION_TRACER=y`（供 ARM64 BPF trampoline 与 `phonewave/aleph2`）及 `CONFIG_NTSYNC=m`；`patches/kernel-gunyah` 启用内置 Gunyah；`patches/kernel-snd-seq` 编入 `CONFIG_SND_SEQUENCER=m`；`patches/pen-control-idle` 放宽无笔待机 BLE 轮询间隔。
- **电源与充电**：跟随上游 7.3.10 的 4.0.6 循环充电、MCA/SC8541 FFC、PPS 直充温控与防电荷泵过流策略，以及合盖后触控板中断防打断深度睡眠修复。
- **启动与固件补丁**：同步支持 BLS（`/linux/<release>/`）与单 UKI 布局，`EFI_DT_FIXUP_PROTOCOL` 启动期重写 `/memory` 并通过只读 NVMEM 传递 RTC 偏移与四路扬声器电阻校准；`patches/uefi-ufs` 与 `patches/uefi-dwc3-halt` 补充 1 TB UFS 唤醒及 USB 复位容错；`patches/android-module` 在 OTA 或重刷 BOOT 后自动重新认领。
- **桌面与命令行**：GSD 移植原厂 108 点 lux 曲线与启动锁屏状态读取；默认启动命令行（`patches/kernel/0001-linux-73-series.patch`）设置正整数 `deferred_probe_timeout` 缓解首次冷启 GPU 未绑定问题。

## 内存与面板边界

上游状态基线面向 16 GB 机型与 Debian/ext4；本仓库运行于 24 GB 机型与 F2FS。当前出货 DTB 描述的 16 段 RAM 总计 16,470,685,696 字节，启动期 `Raw Linux` 交接仅改写面板 compatible 与 cmdline/initrd 而不会自动发现新增物理内存。

装机/更新校验脚本会检查 Linux 描述的内存区间是否为当前 Android `/sys/firmware/fdt` 的子集，且与固定保留区无冲突。切勿手动放宽内存校验门槛；通过校验也仅证明交接安全，不等于全量 24 GB 已纳入实机压测范围。面板标识由原厂 ABL `msm_drm.dsi_display0` 下发，UEFI 据此在两个面板 profile（CSOT `42_02_0a` / BOE `35_02_0b`）间自动匹配。
