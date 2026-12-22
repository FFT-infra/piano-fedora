%global debug_package %{nil}
%global _firmwaredir %{_prefix}/lib/firmware
# 厂商固件叠层取自 SunUEFI 的 vendor/firmware/：cdsp 与指纹固件上游
# piano-firmware 里没有，adsp 也是另一版 ROM，display 校准要落在 qcom/sm8750。
# 每份都带 manifest.json，逐个文件记 bytes 与 sha256，由 firmware-overlays.py
# 在写盘前核对。提交号与 sources.lock.json 的 sunuefi pin 相同，
# 由 tests/check_firmware_overlays.py 守住。
%global sunuefi_commit 216a96351e8f22ed7a0e948fced6db9687151491

Name:           xiaomi-piano-firmware
Version:        20261113
Release:        6%{?dist}
Summary:        Firmware binaries for Xiaomi Pad 8 Pro (piano)
# 厂商没有给出书面许可。包内只有部分文件来自 linux-firmware，按 LICENSES/
# 里的原条款分发；stock ROM 的文件没有再分发许可。整包用 proprietary 标记，
# 只按“设备所有者自用”分发，详见仓库根目录的 NOTICE。
License:        LicenseRef-Xiaomi-Proprietary
URL:            https://github.com/blu-sharky/piano-firmware
Source0:        https://github.com/blu-sharky/piano-firmware/archive/05fc37c09ca8146eecfc4920f8485479db140ae5/piano-firmware-05fc37c.tar.gz
Source1:        https://github.com/slwyts/Project-SunUEFI/archive/%{sunuefi_commit}/Project-SunUEFI-%{sunuefi_commit}.tar.gz
# 同目录的叠层安装脚本，进 SRPM，COPR 从源包重建时也能跑。
Source2:        firmware-overlays.py

BuildArch:      noarch
BuildRequires:  python3

Provides:       piano-firmware = %{version}-%{release}

%description
Firmware binaries for Xiaomi Pad 8 Pro (piano, SM8750):
- Qualcomm Adreno 830 GPU firmware (GMU, AQE, SQE, ZAP)
- Qualcomm Iris VPU35 video decoder firmware
- Qualcomm AudioReach DSP topology & FourSemi FS19xx amplifier DSP
- Novatek NT36532 touch controller firmware (BOE & CSOT panels)
- Qualcomm WCN7850 / PEACH WiFi (ath12k) and Bluetooth (qca)
- Qualcomm Hexagon ADSP and CDSP DSP firmware images and the Goodix
  fingerprint controller firmware, taken from the vendor ROM overlays

%prep
%autosetup -n piano-firmware-05fc37c09ca8146eecfc4920f8485479db140ae5
# 上游树自带 SHA256SUMS，99 个固件逐个核对。之前只有 Source0 的提交号，
# 拿到的 tarball 内容被换掉也发现不了。
(cd firmware && sha256sum --check --quiet SHA256SUMS)
# 叠层的目录放在 Source1 旁边，内容在 %install 里按各自的 manifest 核对。
tar -xf %{SOURCE1} -C %{_builddir}

%install
mkdir -p %{buildroot}%{_firmwaredir}
cp -a firmware/* %{buildroot}%{_firmwaredir}/
# Clean non-firmware metadata if present
rm -f %{buildroot}%{_firmwaredir}/SHA256SUMS 2>/dev/null || true
# 先叠上游的 99 个文件，再换成厂商 ROM 的那几份。adsp / cdsp / 指纹三份
# 都是整份覆盖，缺了 cdsp.mdt 设备上的 remoteproc1 直接起不来。
python3 %{SOURCE2} --sunuefi %{_builddir}/Project-SunUEFI-%{sunuefi_commit} \
        --firmware %{buildroot}%{_firmwaredir}
find %{buildroot}%{_firmwaredir} -type f -exec chmod 0644 {} \;

%files
%license LICENSES/*
%{_firmwaredir}/*

%changelog
* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 6
- 跟到 SunUEFI 216a9635：归档 URL 随 pin 变，固件叠层字节未变

* Mon Dec 21 2026 FFT-infra <dev@piano.invalid> - 5
- 跟到 SunUEFI 6c7416b2：归档 URL 随 pin 变，同步上游固件叠层摘要

* Wed Nov 25 2026 FFT-infra <dev@piano.invalid> - 4
- 跟到 SunUEFI v1.0.0（a6c321d）：叠层清单与固件字节未变，
  归档 URL 随 pin 变，产物摘要因此改变

* Sun Nov 22 2026 FFT-infra <dev@piano.invalid> - 20261113-3
- Source1 的 SunUEFI 提交号跟到 edcf272。叠层文件逐字节未变，只有归档 URL
  变了，所以产物摘要会变，需要新的 release 号

* Mon Nov 17 2026 FFT-infra <dev@piano.invalid> - 20261113-2
- Source1 的 SunUEFI 提交号跟到 18274377。叠层文件本身逐字节未变，
  只有归档 URL 变了，所以产物摘要会变，需要新的 release 号

* Fri Nov 13 2026 FFT-infra <dev@piano.invalid> - 20261113-1
- 跟随 SunUEFI 018634f1：固件换到 OS4.0.6.0.XPYCNXM，叠层从 4 份扩到 10 份
- 新增 ath12k、bluetooth、qcom、qcom-vpu、touch 与 keyboard 六份叠层

* Tue Nov 10 2026 FFT-infra <dev@piano.invalid> - 20261110-1
- 跟随 SunUEFI 61b6c592：叠层按 manifest 的 directory 落位，新增 display 校准两份

* Sun Nov 08 2026 FFT-infra <dev@piano.invalid> - 20261108-1
- 叠加 SunUEFI 的三份厂商固件：ADSP 换 ROM、补上 CDSP 与 Goodix 指纹固件
- 叠层的每个文件按 manifest.json 的 bytes 与 sha256 核对后再写盘

* Fri Oct 16 2026 FFT-infra <dev@piano.invalid> - 20261015-1
- Initial standalone firmware package for Xiaomi Pad 8 Pro (piano)
