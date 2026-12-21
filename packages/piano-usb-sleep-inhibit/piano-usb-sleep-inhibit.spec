%global debug_package %{nil}
%global phonewave_commit 0e793453f0e4241d845fc57aaf213355ba1504d4
%global phonewave_short  0e793453

Name:           piano-usb-sleep-inhibit
Version:        0.1.0
Release:        1%{?dist}
Summary:        Inhibit system sleep while a USB data host is connected (from denialwm/phonewave)
License:        MIT
URL:            https://github.com/denialwm/phonewave
Source0:        %{url}/archive/%{phonewave_commit}/phonewave-%{phonewave_short}.tar.gz

ExclusiveArch:  aarch64

BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  pkgconf-pkg-config
BuildRequires:  systemd-devel
BuildRequires:  systemd-rpm-macros
Requires:       systemd

%description
Event-driven daemon from denialwm/phonewave that holds a systemd-logind sleep
inhibitor lock while a USB peripheral data host is actively enumerated, keeping
the tablet reachable over USB during debugging and file transfers with zero
polling when idle.

%prep
%autosetup -n phonewave-%{phonewave_commit}

%build
%make_build -C services/power/usb-sleep-inhibit CC=gcc PREFIX=%{_prefix}

%install
make -C services/power/usb-sleep-inhibit install DESTDIR=%{buildroot} PREFIX=%{_prefix}

%files
%license %{_datadir}/licenses/usb-sleep-inhibit/LICENSE
%{_bindir}/usb-sleep-inhibit
%{_unitdir}/usb-sleep-inhibit.service

%post
%systemd_post usb-sleep-inhibit.service
systemctl enable usb-sleep-inhibit.service || :

%preun
%systemd_preun usb-sleep-inhibit.service

%postun
%systemd_postun_with_restart usb-sleep-inhibit.service

%changelog
* Tue Dec 22 2026 FFT-infra <dev@piano.invalid> - 0.1.0-1
- Initial package of denialwm/phonewave usb-sleep-inhibit (commit 0e793453)
