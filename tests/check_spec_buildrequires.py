#!/usr/bin/env python3
"""spec 在构建段调用的程序必须有对应的 BuildRequires。

COPR 用干净的 mock 构建根，只有 BuildRequires 解析出来的包；本地矩阵在
podman 的 Fedora 容器里跑，那里预装了 python3、gcc 等常见工具，所以漏写
BuildRequires 的 spec 在 CI 全绿、到 COPR 才失败。xiaomi-piano-thp 0.2.0-9
就是这样在 %install 里 `python3: command not found` 挂掉的（COPR build
11573196），而它的 `Requires: python3` 只影响安装后的运行时。

这里只钉「构建段调用了某个程序」这一件事，工具表按 mock 根里不保证存在的
程序列，加新工具时一并给出提供它的包名。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "packages"

# 程序 → 提供它的 BuildRequires 名。只列最小 mock 根里不保证存在的。
PROVIDERS = {
    "python3": ("python3",),
    "cargo": ("cargo", "rust"),
    "rustc": ("rust", "cargo"),
    "gcc": ("gcc",),
    "g++": ("gcc-c++",),
    "cc": ("gcc",),
    "cmake": ("cmake",),
    "meson": ("meson",),
    "ninja": ("ninja-build",),
    "dtc": ("dtc",),
    "pkg-config": ("pkgconf-pkg-config", "pkgconfig"),
    "vala": ("vala",),
    "protoc": ("protobuf-compiler",),
    "protoc-c": ("protobuf-c-compiler",),
    "wayland-scanner": ("wayland-devel",),
    "glib-compile-schemas": ("glib2-devel",),
    "g-ir-scanner": ("gobject-introspection-devel",),
}

BUILD_SECTIONS = re.compile(r"^%(prep|build|install|check)\b")
OTHER_SECTIONS = re.compile(
    r"^%(files|changelog|description|package|generate_buildrequires|conf|"
    r"pre|post|preun|postun|posttrans|pretrans|trigger\w*|verifyscript)\b")


def build_body(text):
    """拼出 %prep/%build/%install/%check 的内容，跳过其他段。"""
    body, active = [], False
    for line in text.splitlines():
        if BUILD_SECTIONS.match(line):
            active = True
            continue
        if OTHER_SECTIONS.match(line):
            active = False
            continue
        if active:
            body.append(line)
    return "\n".join(body)


def build_requires(text):
    return "\n".join(line for line in text.splitlines()
                     if line.lower().startswith("buildrequires"))


def invokes(body, program):
    """按命令位置匹配，避免把路径片段或注释里的单词当成调用。"""
    pattern = re.compile(r"(^|[\s;|&(`$/])" + re.escape(program) + r"(?=[\s;|&)`]|$)",
                         re.M)
    return pattern.search(body) is not None


def main():
    problems = []
    for spec in sorted(PACKAGES.glob("*/*.spec")):
        text = spec.read_text(encoding="utf-8")
        body = build_body(text)
        requires = build_requires(text)
        for program, providers in PROVIDERS.items():
            if not invokes(body, program):
                continue
            if not any(provider in requires for provider in providers):
                problems.append(f"{spec.parent.name}: %build 段调用了 {program}，"
                                f"但没有 BuildRequires: {' 或 '.join(providers)}")
    if problems:
        print("\n".join(problems))
        sys.exit(1)
    print("spec build-time programs all have BuildRequires")


if __name__ == "__main__":
    main()
