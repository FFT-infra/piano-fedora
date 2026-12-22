%global debug_package %{nil}
%global yz_commit 8eb77f92db53d23fa167d561a4bda751da9ff304
%global yz_short  8eb77f92

Name:           piano-keyboard-auth
Version:        0.1.0
Release:        2%{?dist}
Summary:        TEE authentication daemon for the Xiaomi Pad 8 Pro magnetic keyboard cover
License:        BSD-3-Clause AND MIT
URL:            https://github.com/yzddmr6/xiaomipad-8pro-mainline
Source0:        %{url}/archive/%{yz_commit}/xiaomipad-8pro-mainline-%{yz_short}.tar.gz

ExclusiveArch:  aarch64

BuildRequires:  gcc
BuildRequires:  systemd-rpm-macros
Requires:       systemd

%description
Answers challenge-response authentication requests from /dev/nanosic_auth
(hid-nanosic-wn8030) using the device's stock devauth TEE trusted application
via /dev/tee0. The proprietary devauth.mbn TA blob is not distributed in this
package; the systemd service activates automatically once the device owner
places their own tablet's devauth.mbn at /usr/lib/piano-keyboard-auth/devauth.mbn.

%prep
%autosetup -n xiaomipad-8pro-mainline-%{yz_commit}

%build
cd device/keyboard/auth
gcc -O2 -pthread -ffile-prefix-map="$(pwd)=." \
    -o piano-keyboard-auth \
    main.c \
    minkipc/listeners/librpmbservice/*.c \
    minkipc/listeners/listenercbo/src/CListenerCBO.c \
    -Igenerated \
    -Iminkipc/listeners/listenercbo/include \
    -Iinclude \
    -Iminkipc/libminkadaptor/include \
    -Llib -lminkadaptor -lqcomtee -lqcbor

%install
install -Dm0755 device/keyboard/auth/piano-keyboard-auth \
    %{buildroot}%{_libexecdir}/piano-keyboard-auth
install -d %{buildroot}%{_prefix}/lib/piano-keyboard-auth
install -Dm0644 packaging/piano-device-support/usr/lib/udev/rules.d/74-piano-keyboard-auth.rules \
    %{buildroot}%{_udevrulesdir}/74-piano-keyboard-auth.rules
install -Dm0644 device/keyboard/auth/README.md \
    %{buildroot}%{_docdir}/%{name}/keyboard-auth.md
install -Dm0644 device/keyboard/auth/lib/LICENSE \
    %{buildroot}%{_datadir}/licenses/%{name}/LICENSE-libs
install -Dm0644 device/keyboard/auth/minkipc/LICENSE.txt \
    %{buildroot}%{_datadir}/licenses/%{name}/LICENSE-minkipc
install -Dm0644 /dev/stdin %{buildroot}%{_unitdir}/piano-keyboard-auth.service <<'EOF'
[Unit]
Description=Piano keyboard cover TEE authentication
Documentation=file:///usr/share/doc/piano-keyboard-auth/keyboard-auth.md
Requires=dev-nanosic_auth.device dev-tee0.device
After=dev-nanosic_auth.device dev-tee0.device
ConditionPathExists=/usr/lib/piano-keyboard-auth/devauth.mbn

[Service]
ExecStart=/usr/libexec/piano-keyboard-auth
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

%files
%license %{_datadir}/licenses/%{name}/LICENSE-libs
%license %{_datadir}/licenses/%{name}/LICENSE-minkipc
%doc %{_docdir}/%{name}/keyboard-auth.md
%dir %{_prefix}/lib/piano-keyboard-auth
%{_libexecdir}/piano-keyboard-auth
%{_unitdir}/piano-keyboard-auth.service
%{_udevrulesdir}/74-piano-keyboard-auth.rules

%post
%systemd_post piano-keyboard-auth.service
udevadm control --reload >/dev/null 2>&1 || :
udevadm trigger --subsystem-match=tee --subsystem-match=misc >/dev/null 2>&1 || :
systemctl enable piano-keyboard-auth.service || :

%preun
%systemd_preun piano-keyboard-auth.service

%postun
%systemd_postun_with_restart piano-keyboard-auth.service

%changelog
* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-2
- Reload and trigger udev for tee/misc in %%post so dev-tee0.device and
  dev-nanosic_auth.device pick up TAG+="systemd" immediately after install

* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-1
- Initial package of piano-keyboard-auth built from yzddmr6/xiaomipad-8pro-mainline (8eb77f92);
  proprietary devauth.mbn TA is excluded and guarded by ConditionPathExists
