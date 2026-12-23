# 本地构建与验证

正式出货产物均在 GitHub Actions arm64 环境构建（需多次 run 产物摘要绑定）；本地主机负责取源、重放检查补丁、运行全套离线契约测试，以及按正确顺序调度 CI。

## 主机依赖工具

仅需 `python3`（纯标准库）与 `git` 即可运行核心检查；以下工具缺失时对应测试项会输出 `SKIPPED`：

| 工具 | 覆盖的检查 |
| --- | --- |
| `cpp`、`dtc`、`fdtoverlay` | overlay 应用、厂商 DT 对照 |
| `gcc`、`readelf`、`meson`、`glib-compile-resources` | 传感器运行时语法与 C 探针 |
| `busybox`、`blkid`、`fsck.f2fs`、`logrotate` | initramfs 与启动证据 |
| `mcopy`、`mdir` | 首启 SSH 公钥注入 |
| `chpasswd` | rootfs 收尾检查 |
| `podman` | 在 `registry.fedoraproject.org/fedora:45` 容器内复现全部检查 |

CI `host-check` 使用 `ubuntu-24.04-arm` 配上述容器内 `busybox binutils util-linux shadow-utils libxcrypt make git python3 gcc patch dtc logrotate glib2-devel f2fs-tools` 运行 `make test`。

## 本地取源与离线测试

`scripts/checkout-sources.py` 按 `sources.lock.json` 将上游检出到 `build/` 下（切换 `--mode` 控制范围：`check` 仅 SunUEFI，`boot` 含内核 dt-bindings 与 dtc，`device` / `graphics` / `installer` / `vendor-dt` / `vendor-blobs` 按需取对应源码；`gunyah` 与 `loopback` 需额外传 `--kernel`）：

```sh
python3 scripts/checkout-sources.py --output build/test-sources --mode boot
python3 scripts/apply-patches.py --sunuefi build/test-sources/sunuefi --check
PIANO_TEST_SUNUEFI=build/test-sources/sunuefi make test
```

- `apply-patches.py --check` 在隔离副本中按序重放全部系列并比对 `targets` 与 `creates`，打印 `CHECKED` 为通过；排查单个失败时不要仅用 `--only`（缺少前置补丁会误报），按顺序手工 `git apply --check` 定位。
- `make test` 通过 `scripts/run-checks.py` 自动运行所有 `tests/check_*.py`（可用 `--pattern <子串>` 或 `--timeout <秒>` 过滤和调整）；设置 `PIANO_TEST_SUNUEFI` 才不会跳过 `check_iris_source.py`、`check_bundle_overlays.py`、`check_upstream_copies.py` 等上游相关测试。其中 `tests/check_bundle_overlays.py` 负责校验 Kbuild 板级 DTB 保留了关键硬件节点与温区绑定。

## CI 发布构建顺序

推荐使用顶层编排器 `scripts/ship-pipeline.py`（或手动触发 `.github/workflows/ship.yml`，默认 `dry_run=true`）：它根据 `scripts/build-inputs.py` 计算每条共享链的输入摘要，直接复用已存在且未过期的成功 run，仅对输入变更的链按依赖波次派发并衔接下游五档桌面：

```sh
python3 scripts/ship-pipeline.py --ref main --desktop all          # 仅打印复用与构建计划
python3 scripts/ship-pipeline.py --ref main --desktop all --execute
```

如需手工逐条触发，各 workflow 通过输入 run id 显式衔接：

| 顺序 | Workflow | 依赖的成功 run |
| --- | --- | --- |
| 1 | `build-uefi` / `build-kernel` / `build-mesa` / `build-ffmpeg` | 无 |
| 2 | `build-device-runtime` | `kernel_run_id`（`calibration_run_id` 可选） |
| 3 | `host-check`（`build_piano_rpms=true`） | `kernel_run_id` |
| 4 | `build-rootfs` | `piano_rpms`、`runtime`、`mesa`、`ffmpeg` |
| 5 | `build-image` | `kernel`、`runtime`、`rootfs`、`mesa`、`ffmpeg` |
| 6 | `build-bundle`（每档或 `all`） | `root_image_run_id`、`uefi_run_id` |
| 7 | `prepare-install` | `bundle_run`（可选扩容） |
| 8 | `release.yml` | 默认 `publish=false` 生成 draft（不可对同一已有 tag 重复覆盖发布，重发需换 tag） |

## 换 Pin 操作顺序

决定跟进哪些上游变更见[上游跟踪](upstream.md)，更新 pin 时按以下顺序调整并全量校验：

1. 更新 `sources.lock.json` 中对应条目的 `commit`（若该条目带 `tag` 则同步更新），并同步全部 `patches/*/series.json` 的 `base.sunuefi_commit`（`tests/check_patches.py` 校验）以及三份锁定 `%global sunuefi_commit` 的 spec（`xiaomi-piano-firmware.spec`、`piano-camera.spec`、`piano-fingerprint.spec`，分别由 `check_firmware_overlays.py`、`check_camera_package.py`、`check_fingerprint_package.py` 校验），同时按实际变化升对应包的 `Release`。
2. 若上游改动了原样搬运文件（如 `HiFi.conf` 或调优 profile），同步更新本仓副本并通过 `tests/check_upstream_copies.py` 与 `tests/check_tuned_profiles.py`；若改动了补丁目标文件，重放补丁并更新对应 `series.json` 的 `targets` 摘要，跑 `apply-patches.py --check` 确认干净。
3. 若上游 Linux 7.3 封存序列增删了补丁，顺延 `patches/kernel/0002` 追加的自有触控补丁编号，在上游源码树上完整重放并重算 `patches/linux/7.3/series.json` 的 `target_tree` / `original_target_commit` 及末条记录，再重新生成 `patches/kernel/0001` 与 `0002` 并更新 `patches/kernel/series.json`。
4. 若重排更改了内核补丁文件名或新增了硬件 DTS 节点，同步复核 `tests/check_iris_source.py` 与 `tests/check_bundle_overlays.py`。
5. 运行上面的取源、补丁与 `PIANO_TEST_SUNUEFI=... make test` 三条门禁命令，全绿后提交。
