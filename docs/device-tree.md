# 设备树与 Overlay

本仓库启动链涉及三条设备树来源，排查硬件问题前先核对所属来源：

| 来源 | 形态 | 是否随镜像发货 | 作用 |
| --- | --- | --- | --- |
| 内核 Kbuild `qcom/sm8750-xiaomi-piano.dtb` | 二进制，由 `build_piano_full_kernel.py` 编译到 `artifacts/kernels/release/board.dtb` | 是 | 启动使用的静态板级设备树 |
| `android_kernel_xiaomi_piano`（`arch/arm64/boot/dts/vendor/qcom/`） | Android 下游 DTS 源码（808 个 `.dts`/`.dtsi`） | 否 | 仅供 CI `compare-vendor-dt.py` 对照参考 |
| `sunuefi/vendor/piano-linux/board.dtb` 与 `sunuefi/linux/dts/*.dtso` | 历史出货基线与 overlay 源码 | 否（仅保留作对照） | 历史叠加方案与硬件节点对照参考 |

从 SunUEFI `7472073`（Linux 7.3.10 封存序列）起，板级设备树已全部整合进内核源码树 `arch/arm64/boot/dts/qcom/sm8750-xiaomi-piano.dts` 与配套 `sm8750.dtsi`，不再在打包阶段用 `fdtoverlay` 对 `vendor/piano-linux/board.dtb` 合成 24 份 overlay。

## Kbuild 静态板级设备树

`tools/build_piano_full_kernel.py` 编译内核的同时产出 `board.dtb` 并写入内核 `manifest.json` 摘要。

- **主线节点命名**：总线节点使用 `/soc@0/...`（例如 `/soc@0/clock-controller@f204008`、`/soc@0/ufs@1d84000`、`/soc@0/usb@a600000`），根节点 `model` 为 `"Xiaomi Pad 8 Pro"`，内建 47 个 SoC `tsens` 温区与 CPU/GPU 降频映射、LLCC、PMIC 测温、UFS 供电复位、NFC、磁吸键盘休眠及 DP HBR2 绑定。
- **单源一致校验**：`scripts/compose-board-dtb.py` 在 `build-piano-rpms.yml` 里校验 `kernel/board.dtb` 与内核 manifest 的摘要并暂存给 `kernel-piano` 打包；`tests/check_bundle_overlays.py` 核对最终 `board.dtb` 中的板级关键节点与温区映射；`build-bundle.yml` 把 `kernel-piano` 里的同一份 `board.dtb` 原样写进 ESP 并做逐字节 `cmp`。
- **运行时固件修正**：合并后的 DTB 在 BLS 布局下位于 `/linux/<release>/board.dtb`（UKI 布局打入 PE `.dtb` 节区），由 `kernel-piano` `%posttrans` 随内核同步升级。每次启动时 UEFI 固件再通过 `EFI_DT_FIXUP_PROTOCOL` 动态重写 `/memory`、面板 `compatible`、蓝牙地址、RTC 偏移与 Gunyah RM 属性。

## Oracle 厂商对照检查

CI 的 `vendor-dt` 任务运行 `scripts/compare-vendor-dt.py`：用厂商基线 DTB（`sun.dts` + `piano-sm8750-overlay.dts` 及 techpack 显示/相机/音频 overlay）对照上游历史 overlay 的目标节点与属性值，并将结果输出到 `build/vendor-dt-report/report.{json,md}`。

由于与主线源码树结构不同，预期内的命名或存在差异登记在 `KNOWN_MISSING`；出现列表外的新增缺失时脚本报错，提醒维护者审查硬件节点变化。所有出货构建脚本均禁止直接消费 `vendor-kernel`，见[上游跟踪](upstream.md)。面板 profile 与 RAM 边界判据见[上游跟踪的内存与面板章节](upstream.md#内存与面板边界)。
