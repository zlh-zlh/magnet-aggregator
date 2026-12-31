"""下载软件关联：识别本机的迅雷、qBittorrent 等，按配置启动并传入磁力链接。"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import infohash_of

# 常见下载器：显示名、可执行文件名、常见安装目录（相对 Program Files / 用户目录等）
_PRESETS: list[tuple[str, str, list[str]]] = [
    (
        "迅雷",
        "Thunder.exe",
        [
            r"Program Files (x86)\Thunder Network\Thunder",
            r"Program Files\Thunder Network\Thunder",
            r"Program Files (x86)\Thunder Network\Thunder\Program",
            r"Program Files\Thunder Network\Thunder\Program",
            r"LocalAppData\Thunder Network\Thunder",
            r"AppData\Thunder Network\Thunder",
        ],
    ),
    (
        "qBittorrent",
        "qbittorrent.exe",
        [r"Program Files\qBittorrent", r"Program Files (x86)\qBittorrent"],
    ),
    (
        "比特彗星 BitComet",
        "BitComet.exe",
        [r"Program Files\BitComet", r"Program Files (x86)\BitComet"],
    ),
    (
        "uTorrent",
        "uTorrent.exe",
        [
            r"AppData\uTorrent",
            r"LocalAppData\uTorrent",
            r"Program Files (x86)\uTorrent",
            r"Program Files\uTorrent",
        ],
    ),
    (
        "Motrix",
        "Motrix.exe",
        [r"LocalAppData\Programs\Motrix", r"Program Files\Motrix", r"Program Files (x86)\Motrix"],
    ),
    (
        "Free Download Manager",
        "fdm.exe",
        [r"Program Files\Free Download Manager", r"Program Files (x86)\Free Download Manager"],
    ),
]

_SYSTEM_DEFAULT = "系统默认"


@dataclass
class Downloader:
    """一个下载软件配置。path 为空表示交给系统默认关联的程序打开。"""

    name: str = _SYSTEM_DEFAULT
    path: str = ""
    args: str = "{magnet}"  # 支持 {magnet} {hash}

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "path": self.path, "args": self.args}

    @classmethod
    def from_dict(cls, data: Any) -> "Downloader":
        if isinstance(data, str):
            return cls(name=os.path.basename(data) or _SYSTEM_DEFAULT, path=data)
        if not isinstance(data, dict):
            return cls()
        name = str(data.get("name") or "").strip() or _SYSTEM_DEFAULT
        path = str(data.get("path") or "").strip().strip('"')
        args = str(data.get("args") or "{magnet}").strip() or "{magnet}"
        return cls(name=name, path=path, args=args)


def system_default() -> Downloader:
    return Downloader(name=_SYSTEM_DEFAULT, path="", args="{magnet}")


def is_system_default(d: Downloader) -> bool:
    return not (d.path or "").strip()


# --------------------------------------------------------------------------
# 自动检测
# --------------------------------------------------------------------------
def _reg_app_path(exe_name: str) -> str:
    """从注册表 App Paths 里找可执行文件完整路径。"""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    sub = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for flag in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | flag) as key:
                    val, _ = winreg.QueryValueEx(key, None)
                    path = str(val).strip().strip('"')
                    if path and Path(path).is_file():
                        return path
            except OSError:
                continue
    return ""


def _uninstall_locations() -> list[str]:
    """扫描卸载信息里的安装目录，用于自定义安装路径的软件。"""
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    found: list[str] = []
    for root, sub in roots:
        try:
            with winreg.OpenKey(root, sub) as key:
                count = winreg.QueryInfoKey(key)[0]
                for i in range(min(count, 500)):
                    try:
                        name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, name) as item:
                            loc, _ = winreg.QueryValueEx(item, "InstallLocation")
                            loc = str(loc or "").strip().strip('"')
                            if loc and Path(loc).is_dir():
                                found.append(loc)
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _candidate_files(exe_name: str, dirs: list[str]) -> list[str]:
    out: list[str] = []
    for d in dirs:
        try:
            p = Path(d) / exe_name
            if p.is_file():
                out.append(str(p))
        except OSError:
            continue
    return out


_DETECT_CACHE: list[Downloader] | None = None


def detect_downloaders(refresh: bool = False) -> list[Downloader]:
    """检测本机已安装的常见下载软件，返回去重后的列表（找不到返回空列表）。

    结果会缓存，refresh=True 时重新扫描。
    """
    global _DETECT_CACHE
    if _DETECT_CACHE is not None and not refresh:
        return [Downloader(d.name, d.path, d.args) for d in _DETECT_CACHE]
    found: list[Downloader] = []
    seen: set[str] = set()
    uninstall_dirs = _uninstall_locations()

    def add(name: str, path: str) -> None:
        if not path:
            return
        key = os.path.normcase(os.path.normpath(path))
        if key in seen or not Path(path).is_file():
            return
        seen.add(key)
        found.append(Downloader(name=name, path=path, args="{magnet}"))

    for name, exe_name, rel_dirs in _PRESETS:
        # 1) 注册表 App Paths
        add(name, _reg_app_path(exe_name))
        # 2) 常见安装路径
        expanded: list[str] = []
        for rel in rel_dirs:
            if rel.startswith("Program Files"):
                expanded.append(os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), *rel.split("\\")[1:]))
                expanded.append(
                    os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), *rel.split("\\")[1:])
                )
            else:
                head, _, tail = rel.partition("\\")
                base = os.environ.get(head) or (os.path.expanduser("~") if head == "AppData" else "")
                if base:
                    expanded.append(os.path.join(base, *tail.split("\\")) if tail else base)
        for path in _candidate_files(exe_name, expanded):
            add(name, path)
        # 3) 卸载信息里的安装目录
        for loc in uninstall_dirs:
            for path in _candidate_files(exe_name, [loc, os.path.join(loc, "Program")]):
                add(name, path)
    _DETECT_CACHE = [Downloader(d.name, d.path, d.args) for d in found]
    return found


def ensure_downloaders(downloaders: list[Downloader]) -> list[Downloader]:
    """列表为空时自动补上：检测到的软件；一个都没有就放「系统默认」。"""
    if downloaders:
        return downloaders
    found = detect_downloaders()
    return found if found else [system_default()]


# --------------------------------------------------------------------------
# 启动
# --------------------------------------------------------------------------
def build_command(d: Downloader, magnet: str) -> list[str]:
    """拼出启动参数列表，{magnet} 和 {hash} 会被替换。"""
    exe = (d.path or "").strip().strip('"')
    template = (d.args or "{magnet}").strip() or "{magnet}"
    try:
        parts = shlex.split(template, posix=False)
    except ValueError:
        parts = [template]
    tokens = [p.replace("{magnet}", magnet).replace("{hash}", infohash_of(magnet)) for p in parts]
    tokens = [t.strip('"') if t.startswith('"') and t.endswith('"') else t for t in tokens]
    if not any(magnet in t for t in tokens):
        tokens.append(magnet)
    return [exe] + tokens


def launch_downloader(d: Downloader, magnet: str) -> tuple[bool, str]:
    """用指定下载器打开磁力链接，返回 (是否成功, 说明)。"""
    magnet = (magnet or "").strip()
    if not magnet.lower().startswith("magnet:"):
        return False, "这条结果没有磁力链接"
    if is_system_default(d):
        try:
            if sys.platform == "win32":
                os.startfile(magnet)  # type: ignore[attr-defined]
            else:
                webbrowser.open(magnet)
            return True, "已交给系统默认程序打开"
        except Exception as e:  # pragma: no cover - 依赖系统关联
            return False, f"系统默认程序打开失败：{e}"

    exe = Path(d.path.strip().strip('"'))
    if not exe.is_file():
        return False, f"找不到下载器：{exe}（到「设置」里重新选择）"
    cmd = build_command(d, magnet)
    try:
        kwargs: dict[str, Any] = {"close_fds": True}
        cwd = str(exe.parent)
        if cwd:
            kwargs["cwd"] = cwd
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(cmd, **kwargs)
        return True, f"已用「{d.name}」打开"
    except Exception as e:
        return False, f"启动「{d.name}」失败：{e}"
