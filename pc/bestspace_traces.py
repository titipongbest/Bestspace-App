"""
BestSpace traces – ล้าง "ร่องรอย" ที่ระบบปฏิบัติการเก็บไว้เอง (ภาพย่อ / รายการไฟล์ล่าสุด / ประวัติหน้าต่างเลือกไฟล์)

ร่องรอยพวกนี้ไม่ได้มาจาก BestSpace แต่เกิดจาก:
  • ไฟล์ต้นฉบับก่อนนำเข้าตู้ (Explorer/Nautilus สร้างภาพย่อ, หน้าต่างเลือกไฟล์จำชื่อ)
  • ไฟล์ที่ "เปิดด้วยแอปภายนอก" (แอปนั้นสร้างภาพย่อ/ประวัติของไฟล์ชั่วคราว)

ทุกฟังก์ชันคืนจำนวนรายการที่ลบ และไม่ throw (ล้มเหลว = ข้ามไป)
"""
from __future__ import annotations

import html
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from bestspace_core import fsync_dir, secure_delete


# ----------------------------------------------------------------- helpers
def _uri_to_path(uri: str):
    try:
        u = urlparse(uri)
        if u.scheme != "file":
            return None
        return os.path.normpath(unquote(u.path))
    except Exception:  # noqa: BLE001
        return None


def _match(path, paths: set, under: tuple) -> bool:
    if not path:
        return False
    return path in paths or any(path == u or path.startswith(u.rstrip(os.sep) + os.sep) for u in under)


def _norm(items) -> tuple:
    return tuple(os.path.normpath(os.path.abspath(str(p))) for p in items)


# ----------------------------------------------------------------- Linux / BSD (freedesktop)
def _png_thumb_uri(p: Path):
    """อ่านค่า Thumb::URI จาก tEXt chunk ของภาพย่อ PNG (ตามมาตรฐาน freedesktop)"""
    try:
        with open(p, "rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                return None
            for _ in range(64):
                hdr = f.read(8)
                if len(hdr) < 8:
                    return None
                n, typ = int.from_bytes(hdr[:4], "big"), hdr[4:]
                if typ == b"IDAT" or n > 1 << 20:
                    return None
                data = f.read(n)
                f.read(4)                              # CRC
                if typ in (b"tEXt", b"iTXt") and data.startswith(b"Thumb::URI\x00"):
                    val = data[len(b"Thumb::URI\x00"):]
                    if typ == b"iTXt":                 # compression flag/method/lang/translated
                        val = val[2:].split(b"\x00", 2)[-1]
                    return val.decode("utf-8", "replace")
    except OSError:
        return None
    return None


def freedesktop_thumb_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "thumbnails"


def clean_thumbnails(paths=(), under=()) -> int:
    """ลบภาพย่อของระบบที่ชี้ไปยังไฟล์ใน paths หรือโฟลเดอร์ under (เขียนทับก่อนลบ)"""
    root = freedesktop_thumb_dir()
    if not root.is_dir():
        return 0
    pset, und = set(_norm(paths)), _norm(under)
    n = 0
    for p in root.rglob("*.png"):
        if _match(_uri_to_path(_png_thumb_uri(p) or ""), pset, und):
            try:
                secure_delete(p)
                n += 1
            except OSError:
                pass
    return n


def clean_all_thumbnails() -> int:
    root = freedesktop_thumb_dir()
    n = 0
    if root.is_dir():
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    secure_delete(p)
                    n += 1
                except OSError:
                    pass
    return n


_BOOKMARK = re.compile(r'[ \t]*<bookmark\b[^>]*?\bhref="([^"]*)"[^>]*>.*?</bookmark>[ \t]*\n?', re.S)


def recent_xbel_path() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "recently-used.xbel"


def clean_recent_xbel(paths=(), under=()) -> int:
    """ลบรายการ "ไฟล์ล่าสุด" (GTK/GNOME) ที่ชี้ไปยังไฟล์เหล่านั้น – เขียนทับไฟล์เดิมในที่ (ไม่ทิ้งของเก่าบนดิสก์)"""
    f = recent_xbel_path()
    try:
        text = f.read_text("utf-8")
    except OSError:
        return 0
    pset, und = set(_norm(paths)), _norm(under)
    count = [0]

    def repl(m):
        if _match(_uri_to_path(html.unescape(m.group(1))), pset, und):
            count[0] += 1
            return ""
        return m.group(0)

    new = _BOOKMARK.sub(repl, text)
    if count[0]:
        try:
            data = new.encode("utf-8")
            with open(f, "r+b") as fh:
                old_len = fh.seek(0, 2)
                fh.seek(0)
                fh.write(data + b" " * max(0, old_len - len(data)))   # ทับของเก่าทั้งหมดก่อน
                fh.flush()
                os.fsync(fh.fileno())
                fh.truncate(len(data))
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            return 0
    return count[0]


# ----------------------------------------------------------------- Windows
def _win_recent_dir():
    a = os.environ.get("APPDATA")
    return Path(a) / "Microsoft" / "Windows" / "Recent" if a else None


def clean_win_recent_by_names(names) -> int:
    """ลบทางลัดใน 'Recent' ที่ Windows สร้างจากชื่อไฟล์ (เช่น beach.jpg.lnk)"""
    d = _win_recent_dir()
    if not d or not d.is_dir():
        return 0
    n = 0
    for name in set(names):
        p = d / (name + ".lnk")
        if p.exists():
            try:
                secure_delete(p)
                n += 1
            except OSError:
                pass
    return n


def clear_win_recent_all() -> int:
    """ล้างรายการไฟล์ล่าสุดทั้งหมด รวม Jump List ของทุกโปรแกรม"""
    d = _win_recent_dir()
    if not d or not d.is_dir():
        return 0
    n = 0
    for p in list(d.glob("*.lnk")) + list((d / "AutomaticDestinations").glob("*")) + \
            list((d / "CustomDestinations").glob("*")):
        try:
            secure_delete(p)
            n += 1
        except OSError:
            pass                                       # ไฟล์ที่ระบบเปิดค้างอยู่
    return n


def clear_win_dialog_history() -> int:
    """ล้างประวัติของหน้าต่าง 'เปิด/บันทึกไฟล์' (Windows จำชื่อไฟล์ที่เคยเลือกไว้ในรีจิสทรี)"""
    if sys.platform != "win32":
        return 0
    import winreg
    base = r"Software\Microsoft\Windows\CurrentVersion\Explorer\ComDlg32"

    def delete_tree(root, path) -> int:
        try:
            with winreg.OpenKey(root, path, 0, winreg.KEY_ALL_ACCESS) as k:
                while True:
                    try:
                        sub = winreg.EnumKey(k, 0)
                    except OSError:
                        break
                    delete_tree(root, path + "\\" + sub)
            winreg.DeleteKey(root, path)
            return 1
        except OSError:
            return 0

    return sum(delete_tree(winreg.HKEY_CURRENT_USER, base + "\\" + sub)
               for sub in ("OpenSavePidlMRU", "LastVisitedPidlMRU", "OpenSaveMRU", "LastVisitedMRU",
                           "CIDSizeMRU"))


def clear_win_thumbcache(restart_explorer: bool) -> tuple:
    """ลบ thumbcache_*.db ของ Explorer – ไฟล์ที่ Explorer ล็อคอยู่ต้องรีสตาร์ท Explorer ก่อน"""
    la = os.environ.get("LOCALAPPDATA")
    if sys.platform != "win32" or not la:
        return 0, 0
    d = Path(la) / "Microsoft" / "Windows" / "Explorer"
    files = list(d.glob("thumbcache_*.db"))
    if restart_explorer:
        subprocess.run(["taskkill", "/f", "/im", "explorer.exe"], capture_output=True)
    done = locked = 0
    for p in files:
        try:
            p.unlink()                                 # ฐานข้อมูลขนาดใหญ่: ลบตรงๆ (เขียนทับใช้เวลานาน)
            done += 1
        except OSError:
            locked += 1
    if restart_explorer:
        subprocess.Popen(["explorer.exe"])
    return done, locked


# ----------------------------------------------------------------- macOS
def clear_mac_quicklook() -> int:
    if sys.platform != "darwin":
        return 0
    try:
        r = subprocess.run(["qlmanage", "-r", "cache"], capture_output=True, timeout=30)
        return 1 if r.returncode == 0 else 0
    except Exception:  # noqa: BLE001
        return 0


# ----------------------------------------------------------------- รวม: หลังลบต้นฉบับ / หลังล็อค
def clean_traces_of(paths, dirs=()) -> int:
    """ล้างร่องรอยของไฟล์ต้นฉบับที่เพิ่งเข้ารหัสและลบไป (เฉพาะไฟล์เหล่านี้)
    dirs = โฟลเดอร์ต้นทางที่ลบไปด้วย (ไม่ให้ชื่อโฟลเดอร์ค้างในรายการล่าสุด / Quick access)"""
    paths, dirs = list(paths), list(dirs)
    n = 0
    if sys.platform == "win32":
        names = {Path(p).name for p in paths} | {Path(p).parent.name for p in paths} | {Path(d).name for d in dirs}
        n += clean_win_recent_by_names(names)
    elif sys.platform != "darwin":
        n += clean_thumbnails(paths=paths)
        n += clean_recent_xbel(paths=paths + dirs)
    return n


def clean_traces_under(folder) -> int:
    """ล้างร่องรอยของไฟล์ชั่วคราวที่เคยเปิดด้วยแอปภายนอก"""
    n = 0
    if sys.platform not in ("win32", "darwin"):
        n += clean_thumbnails(under=[folder])
        n += clean_recent_xbel(under=[folder])
    return n


__all__ = ["clean_traces_of", "clean_traces_under", "clean_thumbnails", "clean_all_thumbnails",
           "clean_recent_xbel", "clean_win_recent_by_names", "clear_win_recent_all",
           "clear_win_dialog_history", "clear_win_thumbcache", "clear_mac_quicklook", "fsync_dir"]
