> **实验性项目。** 面向驱动适配与硬件调试，不是稳定日用系统。
> 刷写会解锁 Bootloader、改写 GPT 并替换活动槽 `boot` 与 Linux 分区，请先备份全盘与个人数据。本项目按 [MIT 许可证](LICENSE) 原样提供。

# Fedora 45 for Xiaomi Pad 8 Pro (piano)

[English](README.en.md) | 简体中文

[![host-check](https://github.com/FFT-infra/piano-fedora/actions/workflows/host-check.yml/badge.svg)](https://github.com/FFT-infra/piano-fedora/actions/workflows/host-check.yml)

在小米平板 8 Pro（`piano`，骁龙 8 至尊版 SM8750）上运行原生 Fedora 45（F2FS 根分区，Linux 7.3.10 主线适配内核），通过 [SunUEFI](https://github.com/slwyts/Project-SunUEFI) 与原生 HyperOS 共存双系统。两个方向都能脱机切换。

启动链、内核封存序列、Kbuild 板级设备树与部分 UEFI 补丁来自或移植自 Project SunUEFI；本仓库负责 Fedora 后端、F2FS 全链路、首次分区与相关补丁，架构边界见[系统架构](docs/architecture.md)，署名与文件级许可见 [NOTICE](NOTICE)。

## 硬件支持

硬件支持跟随上游 [Project SunUEFI 项目状态](https://github.com/slwyts/Project-SunUEFI/blob/main/docs/status.md)（内核、设备树与固件均同步至 `sources.lock.json` 锁定的上游提交）；下表列出各子系统当前状态与 Fedora 侧差异。

状态图例：✅ 可用 | ⚠️ 部分可用（带已知限制） | ❌ 未实现

| 模块 | 状态 | 说明 |
| --- | --- | --- |
| 显示与渲染 | ✅ | 3200×2136，默认 120 Hz，支持低分辨率缩放、144 Hz、10-bit 输出与 HDR10/BT.2020；Mesa 26.3.2 Turnip/Freedreno（Adreno 830）硬件加速，Fedora `kwin 6.8.4+` 已含退出 HDR 背光恢复（12-bit/FRC 未实现，见 [HDR 说明](docs/known-issues.md#hdr)） |
| 触屏 | ✅ | 内核直接上报标准多点触控，含 5 级自适应定点滤波、连续尾域质心与逐屏电极校准，点按、拖动、长按与手势约 144 Hz 可用（360 Hz 未实现）；用户态桥接保留作兜底 |
| 官方键盘与触控板 | ✅ | 打字、触控板、键盘背光与睡眠恢复可用；GNOME 键盘背光热插拔刷新可选装 extras 中的 `gnome-settings-daemon-piano` |
| 触控笔 | ✅ | Focus Pen Pro 在 120 Hz 下通过内核 evdev 上报坐标、压感与倾斜，保留磁吸、笔电量、充满停电与自动重新配对；侧键与手势范围见[手写笔](docs/known-issues.md#手写笔) |
| 视频编解码 | ✅ | Iris V4L2 M2M 1080p H.264/HEVC 硬编硬解与 `sm8750-video-accel` VA-API 就绪；Chrome 与 Firefox 默认硬解，Fedora Chromium 因 `ffmpeg-free` 限制仅软解，见[已知问题](docs/known-issues.md#触屏网络音频与相机) |
| 电源与电池 | ✅ | 双电池、PD 与小米快充、拓展坞充电与 OTG、合盖恢复、深度挂起与 RTC/电源键唤醒，内核提供 `charge_control_*_threshold` 充电阈值接口（不支持磁盘休眠） |
| 性能调度 | ✅ | TuneD 三档电源模式定 CPU 与 GPU 频率上限，桌面经 `tuned-ppd` 切换；Fedora 平衡档 CPU 上限低于上游以控制背面发热，见[电源模式与发热](docs/known-issues.md#电源模式与发热) |
| 音频 | ✅ | 四扬声器播放（配套新版 UEFI NVMEM 校准开启 FourSemi 保护与原厂 243 增益，旧 UEFI 安全回落 235；含横屏 Dolby 均衡与动态预增益）、双侧边麦立体声录音与原厂降噪、DisplayPort 音频路由与睡眠恢复 |
| 相机与闪光灯 | ✅ | `piano-camerad` 前后摄预览、录像、自动曝光/对焦/白平衡、物理绿色隐私指示灯与两路 LED 闪光灯常亮/短闪，见[已知问题](docs/known-issues.md#触屏网络音频与相机) |
| 无线 | ✅ | Wi-Fi 6E/7（含断电恢复修复）与蓝牙（p81 板级 NVM，自动读取本机原厂地址） |
| USB 与外接存储 | ✅ | Type-C 方向与角色切换、5 Gbit/s USB 调试网络、UAS 高速外置存储与 FAT32/exFAT/NTFS 读写 |
| 传感器与自动亮度 | ✅ | SSC 后端（`libssc` + `iio-sensor-proxy-ssc`）提供自动旋转、光线、距离与罗盘；GNOME 自动亮度曲线见下方 extras |
| 指纹 | ⚠️ | 预装 `piano-fingerprint` / `piano-libfprint`（Goodix 自包含 Linux TEE 路径），与 Android 模板隔离；初始化与 `fprintd` 枚举就绪，完整录入与匹配复测见[指纹与硬件](docs/known-issues.md#指纹红外与-hdr) |
| 红外与 NFC | ✅ | `/dev/lirc0` 红外发射可用；内核启用 `fmsh,fm19511` NFC 驱动 |
| 虚拟化与容器前置 | ✅ | `/dev/gunyah`、`librevm`、`piano-crosvm` 单 vCPU 客体启动可用；内核已启用 `PSI`、`WireGuard`、`fscrypt` 与 `BTF` |
| 引导与双系统往返 | ✅ | `qbootctl.service` 上报 `Successful: 1`；活动槽合体 BOOT 支持 Linux 与 Android 互切（`sunuefi-next-boot` / `piano-next-boot`），UEFI 菜单支持触屏与官方磁吸键盘，见[双系统切换](docs/known-issues.md#双系统切换) |

## 桌面

五档桌面共用同一内核、ESP 与刷机脚本，仅 rootfs 与 `root-install/` 按档区分。各档的登录管理器、电源策略与配置细节见[桌面档](docs/desktops.md)。

| 档位 | 会话 | 登录 | 自动旋转 | 当前状态 |
| --- | --- | --- | --- | --- |
| `gnome` | GNOME 51（默认） | GDM 自动登录 | Mutter | 已登录桌面，旋转实机验证通过 |
| `kde` | KDE Plasma | `plasma-login-manager` | KWin（`qt6-qtsensors`） | 已登录桌面，旋转实机验证通过 |
| `niri` | niri | greetd + tuigreet | 无（手动 `transform`） | 已登录桌面 |
| `hyprland` | Hyprland（第三方 COPR） | greetd + tuigreet | 无（手动设置） | 已登录桌面 |
| `denial` | Denial（第三方 DNF 源） | greetd + tuigreet | `iio-sensor-proxy`（0.7.6+，待测旋转） | 会话可拉起，验证范围见[已知问题](docs/known-issues.md#denial-桌面) |

### extras 可选组件

默认镜像使用 Fedora 原版桌面包。如需原厂自动亮度曲线、X11 手写笔适配等补丁组件，可按 [COPR 软件源](docs/copr-repository.md#可选的-extras-软件源) 启用默认关闭的 `xinyang26/piano-fedora-extras`：

| 能力 | 适用档位 | 包与作用 |
| --- | --- | --- |
| 环境光自动亮度与键盘背光热插拔 | GNOME | `gnome-settings-daemon-piano` 按原厂 lux 曲线调光并刷新键盘背光 |
| X11 应用手写笔适配 | 五档 | `gtk3` 修复 XI2 工具原子查询 |
| GNOME KMS 与启动等待保护 | GNOME | `mutter` 增加空 gamma LUT 守卫；`gdm` 等 KMS connector 就绪再启动；`gnome-control-center` 指纹录入等待 `fprintd` |

## 安装

完整流程与故障排查见[安装指南](docs/installation.md)。手动路径逐条核对命令，是主路径；一键脚本做完全相同的写入。

1. 解锁 Bootloader 并准备好电脑端 `adb` 与 `fastboot`。
2. **原始 GPT 设备必须先分区**：按[从原始 GPT/UFS 开始的首次安装](docs/installation.md#四-从原始-gptufs-开始的首次安装)划出 Linux 分区、擦除 `userdata` 并让 Android 完成首次开机。**没有这一步，一键脚本不能运行。**
3. 从 [Releases](https://github.com/FFT-infra/piano-fedora/releases) 下载所选档位的 `.sha256` 与全部分片到空目录，校验并解包（或直接运行 `bash scripts/unpack-release.sh --tag <tag> --desktop <档位>`）：

   ```sh
   sha256sum -c piano-<tag>-<档位>.sha256
   cat piano-<tag>-<档位>.tar.zst.part-* | zstd -dc | tar -x
   sha256sum -c SHA256SUMS
   ```

   从源码构建时，需配套同一次成功 `build-bundle` 的 `deploy-bundle-<档位>` 与同 run 派生的 `prepare-install` 的 `root-install-<档位>`，不要混用不同 run 的产物。
4. 在暂存目录运行 `./make-device-boot.sh`，基于平板自己的原厂 BOOT 生成 `device-boot/boot_linux.img`。
5. 关机后长按 `电源键 + 音量减键` 进入 Fastboot，确认 `fastboot getvar current-slot` 返回 `a` 或 `b`。按[手动刷写](docs/installation.md#五-手动刷写-linux)校验材料后依次写入活动槽 `boot`、`sunuefi_esp`、`sunuefi_root` 并重启；或直接运行一键脚本：

   ```sh
   ./flash-linux.sh --ssh-key ~/.ssh/id_ed25519.pub   # Windows 使用 flash-linux.bat（不注入公钥）
   ```

6. 自动重启进入桌面。默认用户 `piano`，密码 `piano123456`，登录后请立即用 `passwd` 改密。

**不要擦除 `dtbo_a` 或 `dtbo_b`**，否则 ABL 会拒绝引导。回滚原厂 BOOT 见[回滚到 Android](docs/installation.md#4-回滚到-android)。

### 双系统切换

- **Linux 到 Android**：点击应用抽屉里的「返回 Android」，或执行 `sunuefi-next-boot android --reboot`（保留兼容别名 `piano-next-boot`）。
- **Android 到 Linux**：在 KernelSU/SukiSU 中使用「SunUEFI 引导助手」模块，或开机亮屏 3 秒内按音量键进入选择器。

装好后通过 `sudo dnf upgrade --refresh` 即可直接升级内核与适配包，无需重刷镜像，详见[升级与回滚](docs/upgrade.md)。

## 文档与发布产物

Release 由维护者手动 dispatch 生成，每档打成一个完整归档 `piano-<tag>-<档位>.tar.zst`（超 2 GiB 自动分片；GNOME 约 2.1 GiB，niri 约 1 GiB），文件构成见[交付物与流水线](docs/artifacts.md#release-发布)。

- [文档中心](docs/README.md)：按安装、日常使用、桌面、开发维护分类索引
- [构建与维护参考](docs/internals.md)：CI 流水线、真机取证脚本与 PR 验收门槛
- [参与贡献](CONTRIBUTING.md)：本地测试、补丁检查与提交流程
- [安全策略](SECURITY.md)：漏洞反馈方式

## 构建与测试

```sh
make test                  # 全套离线检查（含 GPT、镜像、补丁与文档链接检查）
make plan RELEASEVER=45    # 打印 Fedora 45 默认桌面装配计划
```

自有代码遵循 [MIT 许可证](LICENSE)，上游组件与内核补丁保留各自许可证，详情见 [sources.lock.json](sources.lock.json) 与 [NOTICE](NOTICE)。
