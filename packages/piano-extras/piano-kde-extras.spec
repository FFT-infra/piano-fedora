%global debug_package %{nil}

Name:           piano-kde-extras
Version:        0.1.0
Release:        2%{?dist}
Summary:        Optional KDE desktop patches for Xiaomi Pad 8 Pro (piano)
License:        MIT
URL:            https://github.com/FFT-infra/piano-fedora
BuildArch:      noarch

Requires:       gtk3

%description
Installs the optional KDE extras for the Xiaomi Pad 8 Pro:

- gtk3 with the X11 XI2 tool-atom fix

The KWin HDR backlight restore fix is now upstream in Fedora kwin >= 6.8.4.
The default image keeps Fedora's stock packages. Install this package only
when you need the patched GTK3 for X11 stylus apps.

%install
install -d %{buildroot}%{_datadir}/piano-extras
echo "kde" > %{buildroot}%{_datadir}/piano-extras/kde

%files
%{_datadir}/piano-extras/kde

%changelog
* Mon Dec 21 2026 FFT-infra <dev@piano.invalid> - 0.1.0-2
- Drop kwin requirement; the HDR backlight restore fix is upstream in Fedora kwin 6.8.4

* Wed Nov 11 2026 FFT-infra <dev@piano.invalid> - 0.1.0-1
- Optional KWin HDR backlight restore and GTK3 XI2 extras
