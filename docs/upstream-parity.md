# 与上游的功能差距

对照上游 [Project SunUEFI](https://github.com/slwyts/Project-SunUEFI)（当前构建 pin 见 `sources.lock.json`），记录 Fedora 适配与上游在各子系统的对齐现状及关键技术分叉。

表中标记为 extras 提供的桌面补丁（自动亮度、键盘背光热插拔、GTK3 XI2、mutter 空 gamma 守卫、GDM connector 等待、GCC 指纹等待）位于可选仓库 `xinyang26/piano-fedora-extras`，默认镜像采用 Fedora 原版包（KWin 退出 HDR 背光恢复已进 Fedora `kwin 6.8.4`，mutter 取消触摸 grab 已进 `51.2`）。

## 子系统对齐状态

底层内核（Linux 7.3.10 封存序列）、Kbuild 静态板级设备树与固件均已直接跟随 `sources.lock.json` 锁定的 SunUEFI 提交，硬件支持基线与上游 [status.md](https://github.com/slwyts/Project-SunUEFI/blob/main/docs/status.md) 一致；下表重点记录 Fedora 打包与运行时的对齐状态。

| 子系统 / 特性 | Fedora 实现现状 | 已知限制 / 未验部分 |
| --- | --- | --- |
| 内核与板级 DTB | 同步 SunUEFI Linux 7.3.10（553 条上游补丁 + 1 条 `0773` 触控滤波补丁）与 Kbuild 静态 `qcom/sm8750-xiaomi-piano.dtb`，额外打开 `PSI`、`WIREGUARD`、`USB_UAS`、`SELinux`/`F2FS`、`SCHED_CLASS_EXT`、`FUNCTION_TRACER`、`NTSYNC` 与 `SND_SEQUENCER` | 跟随上游 pin 手动评审升级 |
| 指纹用户态 | 预装 `piano-fingerprint` + `piano-libfprint`（随上游自包含 Linux TEE 路径，设备枚举就绪） | 新路径的录入、重开模板与匹配复测待完成，模板与 Android 隔离 |
| 相机（闪光灯 / JPEG / 高像素 / 录像 / 隐私灯 / 对焦） | 前后摄预览/录像、`piano-camerad` 空闲事件等待与固定分辨率枚举、后摄 8160×6120 RAW10→NV12、闪光灯常亮/短闪、隐私灯与双向 GT9764BA 对焦已接入 | 普通相机应用暂不支持自动闪光 |
| 电源调度 | 沿用上游的 TuneD profile 与 `tuned-ppd` 映射，每个桌面档都装；平衡档的 CPU 上限比上游低 | 性能档满载时背面温度高，见[已知问题](known-issues.md#电源模式与发热) |
| 充电、温控与阈值 | 跟随上游 7.3.10 MCA/SC8541 快充、PMIC 测温与 `charge_control_*_threshold` 充电阈值接口 | 充电阈值与满电停充的长期实机数据待补 |
| 内核触控解码 | 跟随上游内核多点触控约 144 Hz 直接上报，叠加 5 级自适应定点滤波、连续尾域质心与逐屏电极校准；用户态检测到 `kernel_input: enabled` 后自动退避 | 360 Hz 未实现 |
| 中文与输入法 | 预装 `glibc-langpack-zh`、`zh_CN.UTF-8` 与拼音输入法 | 无 |
| 传感器与罗盘 | `iio-sensor-proxy-ssc` + `libssc`（自动旋转、光线、距离、罗盘） | 无 |
| 桌面环境（自动亮度 / KDE HDR / mutter / KDE 默认值） | 默认用 Fedora 原版组件，extras 提供补丁增强；KDE 默认写 `KWIN_DRM_FORCE_SCALING_MODE=FULL` 而禁用 `QT_SCALE_FACTOR` 叠加 | KDE HDR 色准/峰值亮度未测量；12-bit/FRC 未实现 |
| 红外与 NFC | `ir_spi` + `/dev/lirc0` 就绪；内核启用 `fmsh,fm19511`（`CONFIG_NVMEM_FM19511` / `CONFIG_NFC_NDEF`） | 红外波形未仪表校验 |
| 手写笔 | Focus Pen Pro 120 Hz 内核 evdev 定位、压感、倾斜、磁吸与笔电量上报 | 部分侧键手势与多笔细节跟随上游 |
| 扬声器 DAP / DP 音频 | 四扬声器播放（配合新版 UEFI NVMEM 校准开启 FourSemi 保护与 243 增益，旧 UEFI 回落 235；含横屏 Dolby 均衡与 `dap-playback-level.lua` 预增益联动）、双侧边麦立体声录音与原厂降噪、DP 音频路由 | 外接 DP 音频完整验收待补 |
| 伴随硬件服务（`piano-phonewave`） | 预装 `aleph2`（`sched_ext` 帧感知调度器，`denial` 档默认启用）、`battery-statsd`、`ufs-boot-lpm`、`screen-record`、`weatherd`、`video-wallpaper`、`phonewave-pushd`、`wallpaper-depth` + `piano-wallpaper-depth-fetch` | `wallpaper-depth` 模型按需拉取 |
| 图形与视频加速 | Mesa 26.3.2（含上游 4 条 Freedreno/Turnip/WSI 补丁）、Iris V4L2 M2M、FFmpeg 9.0.2 BSP 补丁与 `sm8750-video-accel` 1.2.0 | Fedora Chromium 受 `ffmpeg-free` 限制仅软解 |
| exFAT / NTFS / UAS / WireGuard / BTF | 内核启用 `EXFAT_FS`、`NTFS3_FS`、`USB_UAS`、`WIREGUARD`、`PSI`、`FS_ENCRYPTION` 与 `DEBUG_INFO_BTF` | Waydroid 用户态未预装 |

## 架构分歧说明

针对部分上游方案，本仓库基于 Fedora 生态与本机硬件特性采用了不同做法：

- **跟进内核触控解码并保留用户态契约**：启用 `0399` 内核矩阵解码后，用户态桥接按 `kernel_input: enabled` 自动不创建输入设备以避免冲突；但用户态仍保留 `BUS_SPI` / `0603:6532`、`ABS_MT_TOUCH_MINOR` 与 `MT_TOOL_PALM` 上报逻辑作兜底。
- **平衡档的 CPU 上限低于上游**：上游平衡档不限 CPU 频率，而背面温区没有触发点，满载时背面一直升温。本仓库的 `piano-balanced` 取 2400000 / 3283200 kHz，省电档、性能档与映射文件是上游原文，实测数据见[已知问题](known-issues.md#电源模式与发热)。背面温区有触发点后改回上游的值。
- **允许分数缩放并避免 KDE 二次放大**：屏幕物理尺寸为 239×163 mm，GNOME 默认使用 Mesa/Mutter 自动协商的 2.67 倍分数缩放；KDE 仅启用 `KWIN_DRM_FORCE_SCALING_MODE=FULL` 而拒绝同时设 `QT_SCALE_FACTOR=2`。
- **跳过不需要的上游补丁**：面板拥有规范 384 字节 EDID（不引入 `0002-color-no-edid-standard-profile`）；设备树只在子节点声明 Gunyah，无须引入依赖根节点的 `0001-about-gunyah-primary-domain` 关于页补丁。

## 基线自查命令与暂不跟进项

在设备终端只读对比硬件与上游状态（上游基线对应 `build/test-sources/sunuefi` 的 `linux/desktops/`、`linux/userspace/camera/`、`patches/libfprint/` 与 `docs/status.md`）：

```sh
modetest -M msm -c
busctl introspect net.hadess.SensorProxy /net/hadess/SensorProxy
busctl get-property net.hadess.PowerProfiles /net/hadess/PowerProfiles net.hadess.PowerProfiles Profiles
lsmod | grep -E 'ir_spi|uio_piano_fingerprint|qcomtee|leds_qcom_flash'
zcat /proc/config.gz | grep -E 'CONFIG_LIRC|CONFIG_IR_SPI|CONFIG_UIO_PIANO|CONFIG_ARM64_PIANO'
rpm -q mutter libfprint fprintd tuned glibc-langpack-zh
```

暂未跟进的上游项目：

| 项 | 上游形态 | Fedora 现状与重评条件 |
| --- | --- | --- |
| PipeWire v4l2/libcamera 补丁 | `patches/pipewire/1.6.11` 另含 7 条补丁 | 当前仅重编 `piano-pipewire-gstreamer`，其余用官方 PipeWire；仅当相机应用明确失败时跟进 |
| FFmpeg 9.1 | `patches/ffmpeg/9.1/series.json` | Fedora 45 当前为 FFmpeg 9.0.2，待 Fedora 升级 9.1 后跟进 |
| ACPI 与 Windows 支持 | 固件含 `uefi/components/acpi` | 产物附带 ACPI 表，Fedora 仍只使用 DTB |
| Qt Multimedia 录像与 Plasma Camera | `patches/qt6-multimedia/6.11.2` 让 MP4/MOV 录像先试 V4L2 H.264 编码器；`patches/plasma-camera/26.08.3` 带 libcamera 0.8 适配与 `record-captured-frames` 两条补丁。两者由上游重编后装进它的桌面镜像 | 不重编也不预装，Qt Multimedia 用 Fedora 原版；相机走 `piano-camerad` 与 GNOME Snapshot。镜像要带 Qt 相机应用录像时跟进 |
| IBus 候选窗焦点 | `patches/ibus/1.5.34`：KWin 下候选窗抢走 Xwayland 输入框的键盘焦点，预编辑被清空，敲一个词只上屏一个空格；上游只在 SteamOS 镜像重编 | 用 Fedora 原版 IBus；KDE 档在 Xwayland 应用里输入中文没有在设备上试过，复现后跟进 |
| Denial 方向传感器 | `patches/denial/0.6.8` 让 `deniald` 优先读 SensorProxy，上游曾带补丁从源码构建 Denial | 直接装 `packages.denialwm.org` 的官方 Fedora 源二进制包；`0.7.6` 已原生接入 `iio-sensor-proxy`，无需再维持本地补丁 |
| SteamOS 与 Nyarch 专属补丁 | `patches/gamescope`、`patches/steamos-manager`、`patches/webrtc-audio-processing`（SteamOS 镜像），`patches/blur-my-shell`、`patches/material-you-colors`（Nyarch 桌面） | 没有对应的镜像与桌面，不跟 |
