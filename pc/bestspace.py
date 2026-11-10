"""
BestSpace – ตู้เซฟไฟล์เข้ารหัส (Desktop: Windows / macOS / Linux)

รัน:  python bestspace.py
ค่าเริ่มต้น: ตู้ .bestspace อยู่โฟลเดอร์เดียวกับตัวโปรแกรม (ย้ายไปไหนก็ได้ทั้งชุด)
เลือกตู้อื่นได้ด้วยปุ่ม "📂 เลือกตู้…" หรือ env BESTSPACE_DIR
"""
from __future__ import annotations

import atexit
import gc
import getpass
import io
import json
import mimetypes
import os
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import hashlib
import time
import uuid
from pathlib import Path

if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk

try:
    from PIL import Image, ImageEnhance, ImageOps, ImageTk
    PIL_OK = True
except ImportError:
    PIL_OK = False

try:
    import av  # PyAV (มี ffmpeg ในตัว) – ภาพย่อวิดีโอ + เล่นวิดีโอ/เสียงในแอป
    # หมายเหตุ: ห้ามเรียก av.logging.set_level(...) – จะติดตั้ง log callback ของ Python
    # ซึ่ง deadlock กับตัวถอดรหัสแบบหลายเธรดของ ffmpeg ได้ (ค่าเริ่มต้นปิดอยู่แล้ว)
    from bestspace_player import SD_OK, Player, frame_to_image
    AV_OK = PIL_OK
except Exception:  # noqa: BLE001
    AV_OK = False
    SD_OK = False

from bestspace_core import (KeyfileError, keyfile_fp, read_keyfile, find_keyfile,
                            write_keyfile, RemoteRekey, conflict_kind, device_id)
from bestspace_core import (Vault, clean_name, VaultError, WrongPassword,
                            secure_delete, verify_file, wipe, wipe_reliability,
                            Journal, GenStore, part_name, fsync_dir)
import bestspace_traces as traces
from bestspace_notes import NotesUI

# ------------------------------------------------------------- settings
APP = "BestSpace"
VERSION = "1.0.0"
CREDIT = f"v{VERSION}  •  by Northxbar"
# โฟลเดอร์ของตัวโปรแกรม (.py หรือ .exe ที่ build ด้วย PyInstaller)
def _app_dir() -> Path:
    """โฟลเดอร์ "ตัวโปรแกรมจริง" – ห้ามได้โฟลเดอร์ชั่วคราวที่ไฟล์ exe แตกตัวออกไป
    (ไม่งั้นตู้/ไฟล์กุญแจจะถูกสร้างในโฟลเดอร์ชั่วคราวแล้วหายไปตอนปิดโปรแกรม)"""
    if os.environ.get("APPIMAGE"):                       # Linux AppImage
        return Path(os.environ["APPIMAGE"]).resolve().parent
    if getattr(sys, "frozen", False):                    # PyInstaller (.exe / Linux binary)
        return Path(sys.executable).resolve().parent
    if "__compiled__" in globals():                      # Nuitka
        return Path(sys.argv[0]).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = _app_dir()
DEFAULT_VAULT = APP_DIR / ".bestspace"
CONFIG_FILE = APP_DIR / "bestspace.cfg"   # จำแค่ตำแหน่งตู้ล่าสุด ไม่มีข้อมูลลับ
IDLE_LOCK_SEC = 180            # ไม่มีการใช้งานกี่วินาทีแล้วล็อคเอง
LOCK_ON_MINIMIZE = True        # ย่อหน้าต่าง = ล็อคทันที
LOCK_ON_FOCUS_LOSS = False     # สลับไปแอปอื่น = ล็อค (เข้มสุด เปิดได้)
LOCK_ON_SESSION_LOCK = True    # Windows: กด Win+L / ล็อคหน้าจอ = ล็อคตู้
MAX_PREVIEW = 200 * 1024 * 1024
MIN_PASSWORD = 6
# ล็อค = ปิดโปรแกรมแล้วเปิดใหม่ (หน่วยความจำทั้งหมดคืนระบบ รวมเศษข้อความที่ Python/Tk ปล่อยไว้)
RESTART_ON_LOCK = os.environ.get("BESTSPACE_NO_RESTART") != "1"
_RESTART_ENV = "BESTSPACE_RESTARTED"
def _private_tmp_base() -> Path:
    """โฟลเดอร์ชั่วคราวส่วนตัวของผู้ใช้ (ไม่ใช้ /tmp ที่ผู้ใช้อื่นเขียนได้)
    Windows: %TEMP% ของผู้ใช้ • macOS: $TMPDIR ส่วนตัว • Linux: $XDG_RUNTIME_DIR (อยู่ใน RAM) หรือ ~/.cache"""
    if sys.platform.startswith("linux") or (os.name == "posix" and sys.platform != "darwin"):
        rt = os.environ.get("XDG_RUNTIME_DIR")
        if rt and Path(rt).is_dir() and os.stat(rt).st_uid == os.getuid():
            return Path(rt) / "bestspace-view"
        return Path.home() / ".cache" / "bestspace-view"
    return Path(tempfile.gettempdir()) / f"bestspace-{getpass.getuser()}-view"


SESSION_TMP = _private_tmp_base()


def ensure_private_dir(path: Path) -> Path:
    """สร้าง/ตรวจโฟลเดอร์: ต้องเป็นโฟลเดอร์จริง ไม่ใช่ symlink เป็นของเรา และคนอื่นเข้าไม่ได้"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise VaultError(f"โฟลเดอร์ชั่วคราวไม่ปลอดภัย (เป็นลิงก์/ไม่ใช่โฟลเดอร์): {path}")
    if os.name == "posix":
        if st.st_uid != os.getuid():
            raise VaultError(f"โฟลเดอร์ชั่วคราวเป็นของผู้ใช้อื่น – ไม่ถอดรหัสลงไป: {path}")
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
    return path

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".html",
            ".css", ".xml", ".ini", ".yaml", ".yml", ".sql", ".srt"}

C = {"bg": "#14161c", "panel": "#1c1f27", "panel2": "#252935", "fg": "#e8eaf0",
     "muted": "#8a90a2", "accent": "#5b8cff", "danger": "#ff5b6e", "ok": "#3ecf8e"}


# ------------------------------------------------------------- helpers
def scrub_heap(budget_mb: int = 96, small_per_class: int = 3000) -> None:
    """เขียนทับหน่วยความจำว่างที่เพิ่งคืน (best-effort – ลดได้มาก แต่ไม่รับประกันว่าหมด)
    ข้อมูลอย่างชื่อไฟล์/ข้อความ อยู่ในบล็อกเล็ก-กลางที่ถูกปล่อยแล้วแต่ยังไม่ถูกเขียนทับ
    → จองบล็อก "ทุกขนาด" ที่ตัวจัดสรรใช้ (เติมศูนย์) ให้มันหยิบพื้นที่เดิมกลับมาใช้ แล้วปล่อย
    (บล็อกใหญ่ 32MB ไม่ได้ผล เพราะได้หน้าใหม่จาก OS ไม่ได้ใช้พื้นที่เดิม)"""
    import ctypes
    gc.collect()
    keep = []
    try:
        for size in range(1, 520, 8):                      # pymalloc ของ Python: ทุก size class
            keep.append([bytearray(size) for _ in range(small_per_class)])
        budget = budget_mb * 1024 * 1024
        for size in (600, 800, 1024, 1536, 2048, 3072, 4096, 6144, 8192, 12288, 16384,
                     24576, 32768, 49152, 65536, 98304, 131072):  # heap ของ C (malloc) ช่วงกลาง
            keep.append([bytearray(size) for _ in range(max(16, min(6000, budget // 24 // size)))])
    except MemoryError:
        pass
    finally:
        del keep
        gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)       # คืนหน้าว่างให้ OS
        except Exception:  # noqa: BLE001
            pass


def scrub_pil(img) -> None:
    """ทับพิกเซลของรูปที่ถอดรหัสแล้วด้วยสีดำ ก่อนปล่อยหน่วยความจำ"""
    try:
        img.paste(0 if len(img.getbands()) == 1 else (0,) * len(img.getbands()), (0, 0) + img.size)
    except Exception:  # noqa: BLE001
        pass
    try:
        img.close()
    except Exception:  # noqa: BLE001
        pass


def blank_photo(ph) -> None:
    """ล้างบัฟเฟอร์ภาพของ Tk (PhotoImage) ก่อนทิ้ง"""
    try:
        inner = getattr(ph, "_PhotoImage__photo", ph)
        inner.blank()
    except Exception:  # noqa: BLE001
        pass


def human_size(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} TB"


def wipe_dir(path: Path) -> list:
    """ลบไฟล์ถอดรหัสชั่วคราวทั้งหมด (เขียนทับก่อนลบ) ไม่ตาม symlink
    คืนรายการไฟล์ที่ยังลบไม่ได้ (เช่น แอปอื่นเปิดค้างอยู่บน Windows)"""
    left = []
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):   # ไม่มี / เป็น symlink → ลบแค่ลิงก์
            os.unlink(path)
            return left
    except FileNotFoundError:
        return left
    except OSError:
        return [path]
    for root_, dirs, files in os.walk(path, topdown=False, followlinks=False):
        for n in files:
            p = Path(root_) / n
            try:
                secure_delete(p)
            except Exception:  # noqa: BLE001
                try:
                    p.unlink()
                except Exception:  # noqa: BLE001
                    left.append(p)
        for n in dirs:
            p = Path(root_) / n
            try:
                if os.path.islink(p):
                    os.unlink(p)
                else:
                    p.rmdir()
            except OSError:
                pass
    try:
        path.rmdir()
    except OSError:
        pass
    return left


CLOUD_MARKERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud", "mobile documents",
                 "box sync", "pcloud", "mega")


def in_cloud_folder(p: Path) -> bool:
    low = str(p).lower()
    if any(m in low for m in CLOUD_MARKERS):
        return True
    for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        root = os.environ.get(env)
        if root and low.startswith(root.lower()):
            return True
    return False


# ไฟล์ที่ "เปิด" = "รันโปรแกรม" – ห้ามเปิดจากตู้ (กันไฟล์ .bsx จากคนอื่นที่แฝงโปรแกรมอันตราย)
DANGEROUS_EXT = {
    ".exe", ".com", ".bat", ".cmd", ".scr", ".pif", ".msi", ".msp", ".msc", ".cpl", ".hta",
    ".js", ".jse", ".vbs", ".vbe", ".wsf", ".wsh", ".ws", ".ps1", ".psm1", ".psd1", ".lnk", ".url",
    ".reg", ".jar", ".appref-ms", ".application", ".gadget", ".inf", ".scf", ".sct", ".chm",
    ".dll", ".sys", ".ocx", ".xll", ".library-ms", ".settingcontent-ms", ".diagcab", ".appx",
    ".msix", ".appxbundle", ".msixbundle", ".appinstaller", ".iso", ".img", ".vhd", ".vhdx",
    ".py", ".pyw", ".pyc", ".sh", ".bash", ".command", ".app", ".desktop", ".run", ".bin",
    ".pkg", ".dmg", ".workflow", ".action", ".terminal", ".scpt", ".applescript",
}


def is_dangerous(name: str) -> bool:
    low = name.lower().rstrip(" .")
    return any(low.endswith(ext) for ext in DANGEROUS_EXT)


def win_set_private_clipboard(text: str) -> bool:
    """Windows 10/11: ใส่ข้อความลงคลิปบอร์ดพร้อมรูปแบบพิเศษที่บอกระบบว่า
    • ExcludeClipboardContentFromMonitorProcessing – โปรแกรมเฝ้าคลิปบอร์ดไม่ต้องเก็บ
    • CanIncludeInClipboardHistory = 0 – ไม่เข้าประวัติคลิปบอร์ด (Win+V)
    • CanUploadToCloudClipboard = 0 – ไม่ซิงก์ข้ามเครื่องผ่านบัญชี Microsoft
    (แบบเดียวกับที่โปรแกรมจัดการรหัสผ่านใช้) คืน False ถ้าทำไม่ได้"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        k32.GlobalAlloc.restype = wintypes.HGLOBAL
        k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.SetClipboardData.restype = wintypes.HANDLE
        u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u32.RegisterClipboardFormatW.restype = wintypes.UINT
        u32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]

        def put(fmt, data: bytes) -> bool:
            h = k32.GlobalAlloc(0x0002, max(1, len(data)))        # GMEM_MOVEABLE
            if not h:
                return False
            ptr = k32.GlobalLock(h)
            if not ptr:
                k32.GlobalFree(h)
                return False
            ctypes.memmove(ptr, data, len(data))
            k32.GlobalUnlock(h)
            if not u32.SetClipboardData(fmt, h):
                k32.GlobalFree(h)                                  # ระบบไม่รับ → เราต้องคืนหน่วยความจำเอง
                return False
            return True

        for _ in range(10):
            if u32.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return False
        try:
            u32.EmptyClipboard()
            ok = put(13, text.encode("utf-16-le") + b"\0\0")          # CF_UNICODETEXT
            zero = (0).to_bytes(4, "little")
            for name, val in (("ExcludeClipboardContentFromMonitorProcessing", b"\0"),
                              ("CanIncludeInClipboardHistory", zero),
                              ("CanUploadToCloudClipboard", zero)):
                fmt = u32.RegisterClipboardFormatW(name)
                if fmt:
                    put(fmt, val)
            return bool(ok)
        finally:
            u32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return False


def mark_from_internet(path: Path) -> None:
    """Windows: ติดป้าย Mark-of-the-Web → Office เปิดแบบ Protected View, บล็อกมาโคร, SmartScreen ทำงาน"""
    if sys.platform != "win32":
        return
    try:
        with open(str(path) + ":Zone.Identifier", "w", encoding="ascii") as f:
            f.write("[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        pass        # ไดรฟ์ที่ไม่ใช่ NTFS (FAT/exFAT) ติดป้ายไม่ได้


def windows_session_locked():
    """True = หน้าจอ Windows ถูกล็อค (Win+L) • None = ตรวจไม่ได้"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        u = ctypes.windll.user32
        u.OpenInputDesktop.restype = ctypes.c_void_p
        u.SwitchDesktop.argtypes = [ctypes.c_void_p]
        u.CloseDesktop.argtypes = [ctypes.c_void_p]
        h = u.OpenInputDesktop(0, False, 0x0100)      # DESKTOP_SWITCHDESKTOP
        if not h:
            return True
        try:
            return not u.SwitchDesktop(h)
        finally:
            u.CloseDesktop(h)
    except Exception:  # noqa: BLE001
        return None


def open_with_system(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def unique_path(folder: Path, name: str) -> Path:
    p = folder / name
    stem, suf, i = p.stem, p.suffix, 1
    while p.exists():
        p = folder / f"{stem} ({i}){suf}"
        i += 1
    return p


# ------------------------------------------------------------- ตัวนับรหัสผิด (จำข้ามการปิดแอป)
LOCK_FREE_TRIES = 3              # ผิดได้กี่ครั้งก่อนเริ่มหน่วงเวลา
LOCK_MAX_WAIT = 3600             # หน่วงนานสุด 1 ชั่วโมง


def _user_config_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home()) / "BestSpace"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BestSpace"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "bestspace"


# ตู้หลอก: ตู้อีกใบในโฟลเดอร์ข้อมูลของโปรแกรมของผู้ใช้นี้ เปิดได้จากหน้าใส่รหัสของทุกตู้ด้วย "รหัสตู้หลอก"
FAKE_DIR = _user_config_dir() / "fake" / ".bestspace"


# งานที่กำลังเขียนไฟล์ (นำเข้า/ส่งออก/สำรอง) – ถูกขัดจังหวะแล้วครั้งหน้าเก็บกวาดให้
JOURNAL = Journal(_user_config_dir() / "jobs.json")
# เลขรุ่นดัชนีที่เครื่องนี้เคยเห็น – ตรวจว่าตู้ถูกย้อนกลับเป็นเวอร์ชันเก่า (เช่น จากคลาวด์)
GENS = GenStore(_user_config_dir() / "seen.json")


def keep_awake(on: bool) -> None:
    """ระหว่างทำงานยาวๆ (นำเข้า/ส่งออกไฟล์จำนวนมาก): กันเครื่องเข้าโหมดพักเอง (จอดับได้ตามปกติ)"""
    global _caffeinate
    try:
        if sys.platform == "win32":
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
        elif sys.platform == "darwin":
            if on and _caffeinate is None:
                _caffeinate = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif not on and _caffeinate is not None:
                _caffeinate.terminate()
                _caffeinate = None
    except Exception:  # noqa: BLE001
        pass


_caffeinate = None


class Job:
    """ความคืบหน้าของงานนำเข้า/ส่งออก (worker thread เขียน, หน้าจออ่านทุก 80 ms)
    หน่วยงาน (units) = ไบต์ที่ต้องประมวลผล เช่น เข้ารหัส+ตรวจสำเนา = 2 เท่าของขนาดไฟล์"""

    def __init__(self, title, count, total_units, total_bytes=None):
        self.title = title
        self.count = max(0, int(count))
        self.total_units = max(1, int(total_units))
        self.total_bytes = int(total_bytes if total_bytes is not None else total_units)
        self.i = 0
        self.name = ""
        self.phase = ""
        self._before = 0
        self._cur_units = 0
        self._cur_done = 0
        self.t0 = time.monotonic()

    def file(self, i, name, units, phase=""):
        self._before += self._cur_units       # ไฟล์ก่อนหน้า (สำเร็จหรือไม่ก็ตาม) นับว่าผ่านไปแล้ว
        self._cur_units = max(0, int(units))
        self._cur_done = 0
        self.i, self.name, self.phase = i, name, phase

    def advance(self, n):
        self._cur_done = min(self._cur_units, max(0, int(n)))

    def absolute(self, i, done_units):
        self.i = i
        self._before, self._cur_units, self._cur_done = int(done_units), 0, 0

    @property
    def done(self):
        return min(self.total_units, self._before + self._cur_done)

    def frac(self):
        return self.done / self.total_units

    def file_frac(self):
        return self._cur_done / self._cur_units if self._cur_units else 0.0

    def summary(self) -> str:
        """ข้อความสรุป (ไม่มีชื่อไฟล์ – ใช้บนหน้าปิดทับจอได้)"""
        f = self.frac()
        b = self.total_bytes * f
        parts = [f"{min(self.i, self.count)}/{self.count} ไฟล์" if self.count else "",
                 f"{human_size(b)} / {human_size(self.total_bytes)}" if self.total_bytes else "",
                 f"{int(f * 100)}%"]
        el = time.monotonic() - self.t0
        if el > 3 and f > 0.01:
            left = el * (1 - f) / f
            parts.append("เหลือ ~" + (f"{int(left)} วินาที" if left < 90 else
                                       f"{int(left / 60 + 0.5)} นาที" if left < 5400 else
                                       f"{left / 3600:.1f} ชั่วโมง"))
        return "  •  ".join(x for x in parts if x)


class JobCancelled(VaultError):
    """ผู้ใช้กดยกเลิกงานนำเข้า/ส่งออก"""

    def __init__(self):
        super().__init__("ยกเลิกแล้ว (ไฟล์ที่ค้างครึ่งทางถูกลบทิ้ง)")


class _Prog:
    """ส่งเข้า task: prog("ข้อความ") แบบเดิม + prog.start(...) → Job สำหรับแถบความคืบหน้า
    prog.cancelled: ผู้ใช้กดยกเลิก • prog.check(): เรียกระหว่างอ่าน/เขียน → หยุดกลางไฟล์ได้"""

    def __init__(self, q):
        self._q = q
        self.job = None
        self.cancelled = threading.Event()

    def check(self):
        if self.cancelled.is_set():
            raise JobCancelled()

    def __call__(self, msg):
        self._q.put(("prog", msg))

    def start(self, title, count, total_units, total_bytes=None) -> Job:
        self.job = Job(title, count, total_units, total_bytes)
        return self.job


class Lockout:
    """เก็บจำนวนครั้งที่ใส่รหัสผิดไว้ 2 ที่ (ในตู้ + โปรไฟล์ผู้ใช้) แล้วใช้ค่าที่มากกว่า
    → ปิด/เปิดแอปใหม่ หรือลบไฟล์ที่ใดที่หนึ่ง ก็ไม่รีเซ็ตตัวนับ
    หมายเหตุ: ช่วยกันการเดาผ่านหน้าจอแอปเท่านั้น – การเดาแบบออฟไลน์กันด้วยไฟล์กุญแจ + scrypt"""

    def __init__(self, vault: Vault):
        import hashlib
        try:
            vid = hashlib.sha256(vault.meta()["kdf"]["salt"].encode()).hexdigest()[:16]
        except Exception:  # noqa: BLE001
            vid = hashlib.sha256(str(vault.root).encode()).hexdigest()[:16]
        self.paths = [vault.root / "lockout.json", _user_config_dir() / f"lockout-{vid}.json"]

    def load(self) -> dict:
        st = {"fails": 0, "until": 0.0, "since_ok": 0, "last_fail": 0.0}
        for p in self.paths:
            try:
                d = json.loads(p.read_text("utf-8"))
                for k in st:
                    st[k] = max(st[k], type(st[k])(d.get(k, 0)))
            except (OSError, ValueError, TypeError):
                pass
        now = time.time()
        st["until"] = min(st["until"], now + LOCK_MAX_WAIT)   # กันนาฬิกาเครื่องถูกตั้งล่วงหน้า
        return st

    def _save(self, st: dict) -> None:
        data = json.dumps(st).encode()
        for p in self.paths:
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                from bestspace_core import atomic_write
                atomic_write(p, data)
            except OSError:
                pass

    def wait_left(self) -> float:
        return max(0.0, self.load()["until"] - time.time())

    def failed(self) -> dict:
        st = self.load()
        now = time.time()
        st["fails"] += 1
        st["since_ok"] += 1
        st["last_fail"] = now
        if st["fails"] >= LOCK_FREE_TRIES:
            st["until"] = now + min(30 * 2 ** (st["fails"] - LOCK_FREE_TRIES), LOCK_MAX_WAIT)
        self._save(st)
        return st

    def succeeded(self) -> dict:
        """คืนสถิติก่อนรีเซ็ต (ไว้แจ้งเตือนว่ามีคนพยายามเดารหัส)"""
        st = self.load()
        self._save({"fails": 0, "until": 0.0, "since_ok": 0, "last_fail": 0.0})
        return st


def fmt_wait(sec: float) -> str:
    sec = int(sec) + 1
    return f"{sec // 60} นาที {sec % 60} วินาที" if sec >= 60 else f"{sec} วินาที"


def load_vault_path() -> Path:
    env = os.environ.get("BESTSPACE_DIR")
    if env:
        return Path(env)
    try:
        p = Path(json.loads(CONFIG_FILE.read_text("utf-8"))["vault"])
        if not p.is_absolute():
            p = APP_DIR / p
        if (p / "vault.json").exists():
            return p
    except Exception:
        pass
    return DEFAULT_VAULT


def _load_cfg() -> dict:
    try:
        d = json.loads(CONFIG_FILE.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_cfg(d: dict) -> bool:
    try:
        CONFIG_FILE.write_text(json.dumps(d, ensure_ascii=False), "utf-8")
        return True
    except OSError:
        return False  # โฟลเดอร์โปรแกรมเขียนไม่ได้ (เช่น Program Files) ก็ใช้ได้แค่รอบนี้


def _portable(p: Path) -> str:
    """เก็บเป็น path สัมพัทธ์ถ้าอยู่ใต้โฟลเดอร์โปรแกรม เพื่อให้ย้ายทั้งชุดไปเครื่อง/ไดรฟ์อื่นได้"""
    p = p.resolve()
    try:
        return str(p.relative_to(APP_DIR))
    except ValueError:
        return str(p)


def save_vault_path(p: Path) -> None:
    d = _load_cfg()
    d["vault"] = _portable(p)
    _save_cfg(d)


# ตำแหน่งไฟล์กุญแจที่เลือกไว้ (ลายนิ้วมือ → path) – เก็บแค่ตำแหน่ง ไม่ใช่ตัวกุญแจ
_KEY_PATHS: dict = {}


def remembered_key_path(fp: str):
    v = _KEY_PATHS.get(fp) or (_load_cfg().get("keys") or {}).get(fp)
    if not isinstance(v, str) or not v:
        return None
    p = Path(v)
    return p if p.is_absolute() else APP_DIR / p


def remember_key_path(fp: str, p: Path) -> bool:
    val = _portable(p)
    _KEY_PATHS[fp] = val
    d = _load_cfg()
    keys = d.get("keys") if isinstance(d.get("keys"), dict) else {}
    keys[fp] = val
    d["keys"] = keys
    return _save_cfg(d)


def resolve_vault_dir(folder: Path):
    """คืน path ตู้ถ้า folder เป็นตู้เอง หรือมี .bestspace อยู่ข้างใน"""
    if (folder / "vault.json").exists():
        return folder
    if (folder / ".bestspace" / "vault.json").exists():
        return folder / ".bestspace"
    return None


KINDS = [("all", "ทั้งหมด"), ("image", "รูปภาพ"), ("video", "วิดีโอ"),
         ("doc", "เอกสาร"), ("other", "อื่นๆ")]
SORTS = ["ใหม่สุด", "เก่าสุด", "ชื่อ A–Z", "ขนาดใหญ่สุด"]
DOC_EXT = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".rtf", ".epub"}
ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"}
THUMB_SHORT = 320          # ด้านสั้นของภาพย่อที่เก็บ (px)
# อ่านรูปเฉพาะฟอร์แมตทั่วไป – Pillow เดาฟอร์แมตจาก "เนื้อไฟล์" ไม่ใช่นามสกุล ไฟล์ที่ปลอมเป็น .jpg
# (เช่น EPS) จะทำให้ Pillow เขียนเนื้อไฟล์ที่ถอดรหัสแล้วลงโฟลเดอร์ temp และเรียก Ghostscript
_WANT_IMAGE_FORMATS = ("JPEG", "PNG", "GIF", "BMP", "WEBP", "TIFF", "ICO", "AVIF")   # JPEG รวม MPO ของ iPhone
if PIL_OK:
    Image.init()
    SAFE_IMAGE_FORMATS = tuple(f for f in _WANT_IMAGE_FORMATS if f in Image.OPEN)
else:
    SAFE_IMAGE_FORMATS = ()
# อ่านวิดีโอ/เสียงเฉพาะคอนเทนเนอร์ทั่วไป (ไม่รับไฟล์ประเภท playlist/อ้างอิงไฟล์อื่น)
SAFE_MEDIA_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mp3,flac,wav,ogg,aac,mpegts,asf,flv,mpeg,amr,aiff,w64,wv,ape"
VIEW_BG = "#0b0c10"


def file_kind(e: dict) -> str:
    m, ext = e["mime"], Path(e["name"]).suffix.lower()
    if m.startswith("image/"):
        return "image"
    if m.startswith("video/"):
        return "video"
    if is_text(e) or ext in DOC_EXT:
        return "doc"
    return "other"


def file_icon(e: dict) -> str:
    m, ext = e["mime"], Path(e["name"]).suffix.lower()
    if m.startswith("image/"):
        return "🖼"
    if m.startswith("video/"):
        return "🎬"
    if m.startswith("audio/"):
        return "🎵"
    if ext == ".pdf":
        return "📕"
    if ext in ARCHIVE_EXT:
        return "🗜"
    if ext in DOC_EXT or is_text(e):
        return "📄"
    return "📦"


def is_dir(item_id) -> bool:
    return isinstance(item_id, str) and item_id.startswith("dir-")


_WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)),
                 *(f"lpt{i}" for i in range(10))}


def safe_name(name: str) -> str:
    """ชื่อที่ใช้เป็นชื่อไฟล์/โฟลเดอร์บนดิสก์ได้ทุกระบบ (รวมชื่อต้องห้ามของ Windows เช่น CON, COM1)"""
    out = "".join("_" if ch in '<>:"/\\|?*' or ord(ch) < 32 else ch for ch in name).strip(" .")
    if out.split(".")[0].lower() in _WIN_RESERVED:
        out = "_" + out
    return out or "_"


def video_frame(vault: Vault, fid: str, at=None):
    """ดึงเฟรมจากวิดีโอโดยอ่านผ่าน DecryptedReader (ถอดรหัสทีละก้อนใน RAM ไม่ลงดิสก์)
    at = วินาทีที่ต้องการ (None = วินาทีที่ 1)  คืน (PIL.Image, ความยาววินาที)"""
    with vault.open_reader(fid) as raw:
        buf = io.BufferedReader(raw, buffer_size=256 * 1024)
        with av.open(buf, mode="r", container_options={"format_whitelist": SAFE_MEDIA_FORMATS}) as box:
            vs = box.streams.video[0]
            vs.thread_type = "AUTO"
            dur = 0.0
            if box.duration:
                dur = box.duration / av.time_base
            elif vs.duration and vs.time_base:
                dur = float(vs.duration * vs.time_base)
            if at is None:
                t = min(1.0, dur * 0.1) if dur else 0.0     # วินาทีที่ 1 (หรือ 10% ถ้าคลิปสั้น)
            else:
                t = max(0.0, min(float(at), dur - 0.01 if dur else float(at)))
            if t > 0 and vs.time_base:
                try:
                    box.seek(int(t / vs.time_base), stream=vs)   # ไป keyframe ก่อนหน้า
                except Exception:  # noqa: BLE001
                    box.seek(0)
            best = None
            for n, frame in enumerate(box.decode(vs)):          # ถอดต่อจนถึงเวลาที่ต้องการพอดี
                best = frame
                if frame.pts is None or frame.pts * frame.time_base >= t - 0.001 or n > 900:
                    break
            if best is not None:
                return frame_to_image(best), dur       # หมุนตาม metadata (คลิปแนวตั้งจากมือถือ)
    raise VaultError("ไม่พบเฟรมวิดีโอ")


def fmt_duration(sec: float) -> str:
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


_THUMB_LOCK = threading.Lock()   # สร้างภาพย่อทีละไฟล์ กันสองเธรดทำไฟล์เดียวกันชนกัน


def is_audio(e: dict) -> bool:
    return e["mime"].startswith("audio/") or Path(e["name"]).suffix.lower() in {
        ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma"}


def is_media(e: dict) -> bool:
    return AV_OK and (file_kind(e) == "video" or is_audio(e))


def make_thumb(vault: Vault, fid: str):
    with _THUMB_LOCK:
        return _make_thumb(vault, fid)


def decode_image(vault: Vault, fid: str, draft_box):
    """ถอดรูปจากตู้โดยอ่านทีละก้อนผ่าน DecryptedReader (ไม่มีสำเนาไฟล์ทั้งก้อนใน BytesIO)
    และทับพิกเซลของรูปตัวกลางที่ไม่ใช้แล้วทิ้ง"""
    with vault.open_reader(fid) as r:
        src = Image.open(r, formats=SAFE_IMAGE_FORMATS)
        orig = src.size
        src.draft("RGB", draft_box)
        src.load()
        reduced = src.size != orig
    img = ImageOps.exif_transpose(src)
    if img is not src:
        scrub_pil(src)
    if img.mode not in ("RGB", "RGBA", "L"):
        conv = img.convert("RGBA" if "transparency" in img.info or "A" in img.mode else "RGB")
        scrub_pil(img)
        img = conv
    img.bs_reduced = reduced          # ถอดแบบย่อ (JPEG draft) – ซูมลึกแล้วจะถอดละเอียดเต็มใหม่
    return img


STRIP_FORMATS = {"JPEG": ("JPEG", ".jpg"), "MPO": ("JPEG", ".jpg"), "PNG": ("PNG", ".png"),
                 "WEBP": ("WEBP", ".webp"), "TIFF": ("TIFF", ".tif")}


def strip_image_metadata(vault: Vault, fid: str):
    """คืน (bytes ใหม่, นามสกุล) ที่ไม่มี EXIF/GPS/XMP/ข้อมูลกล้อง – หมุนภาพตาม EXIF ให้แล้ว
    คืน None ถ้าลบไม่ได้ (เช่น HEIC/AVIF) หรือไม่ใช่รูป"""
    with vault.open_reader(fid) as r:
        try:
            src = Image.open(r, formats=SAFE_IMAGE_FORMATS)
        except Exception:  # noqa: BLE001
            return None
        fmt = STRIP_FORMATS.get(src.format or "")
        if fmt is None or getattr(src, "n_frames", 1) > 1 and src.format not in ("MPO", "JPEG"):
            src.close()
            return None
        src.load()
    icc = src.info.get("icc_profile")                     # โปรไฟล์สีเก็บไว้ (ไม่มีข้อมูลส่วนตัว)
    img = ImageOps.exif_transpose(src)
    if img is not src:
        scrub_pil(src)
    out = io.BytesIO()
    kw = {"icc_profile": icc} if icc else {}
    if fmt[0] == "JPEG":
        if img.mode not in ("RGB", "L"):
            conv = img.convert("RGB")
            scrub_pil(img)
            img = conv
        img.save(out, "JPEG", quality=95, subsampling=0, optimize=True, **kw)
    elif fmt[0] == "WEBP":
        img.save(out, "WEBP", quality=95, **kw)
    else:
        img.save(out, fmt[0], **kw)                       # PNG/TIFF: ไม่ใส่ text/EXIF chunk
    scrub_pil(img)
    return out.getvalue(), fmt[1]


def write_new_file(path: Path, data) -> Path:
    """เขียนไฟล์ใหม่ลงชื่อชั่วคราว (O_EXCL, ไม่ตาม symlink) → fsync → อ่านกลับมาเทียบ → ค่อยตั้งชื่อจริง
    ผิดพลาด/ไม่ตรง = เขียนทับ+ลบไฟล์ที่เขียนไม่ครบทิ้ง แล้วแจ้งข้อผิดพลาด
    ถูกขัดจังหวะ (ปิดโปรแกรม/ไฟดับ) = ไม่มีไฟล์ชื่อจริงที่เขียนไม่ครบ + ไฟล์ชั่วคราวถูกเก็บกวาดครั้งหน้า"""
    path = Path(path)
    tmp = path.with_name(part_name())
    try:
        tok = JOURNAL.add(k="out", p=str(tmp.absolute()))
    except OSError:
        tok = None
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        verify_file(tmp, hashlib.sha256(data).digest(), len(data))
        if os.path.lexists(path):
            raise FileExistsError(f"มีไฟล์ {path.name} อยู่แล้ว")
        os.replace(tmp, path)
        fsync_dir(path.parent)
    except BaseException:
        try:
            secure_delete(tmp)
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        if tok and not os.path.lexists(tmp):
            JOURNAL.remove(tok)
    return path


def _make_thumb(vault: Vault, fid: str):
    """คืน JPEG ภาพย่อ (bytes) – อ่านจากตู้ถ้ามีแล้ว ไม่งั้นสร้างในหน่วยความจำแล้วเก็บแบบเข้ารหัส
    วิดีโอ: เก็บความยาวคลิปไว้ใน comment ของ JPEG (อยู่ในภาพย่อที่เข้ารหัสแล้ว)"""
    e = vault.entries()[fid]
    cover_at = e.get("cover_at") if file_kind(e) == "video" else None
    data = vault.read_thumb(fid)
    if data:
        at = thumb_fields(_jpeg_comment(data)).get("at")
        # ภาพปกวิดีโอที่เลือกไว้ (จากเครื่องไหนก็ได้) ไม่ตรงกับภาพย่อที่มี → สร้างใหม่จากเฟรมนั้น
        if cover_at is None or (at is not None and abs(at - cover_at) <= 0.05) or not AV_OK:
            return data
        try:
            img, dur = video_frame(vault, fid, at=cover_at)
        except Exception:  # noqa: BLE001
            return data                      # ดึงเฟรมไม่ได้ – ใช้ภาพย่อเดิม
        wipe(data)
        return _store_thumb(vault, fid, img, thumb_comment(dur, cover_at))
    comment = b""
    if file_kind(e) not in ("image", "video"):
        return None
    if file_kind(e) == "video":
        if not AV_OK:
            return None
        img, dur = video_frame(vault, fid, at=cover_at)
        comment = thumb_comment(dur, cover_at)
    else:
        if e["size"] > MAX_PREVIEW:
            return None
        img = decode_image(vault, fid, (THUMB_SHORT * 2, THUMB_SHORT * 2))
    return _store_thumb(vault, fid, img, comment)


def _store_thumb(vault: Vault, fid: str, img, comment: bytes):
    try:
        data = bytearray(encode_thumb(img, comment))
    finally:
        scrub_pil(img)
    vault.save_thumb(fid, data)
    return data


def thumb_comment(dur, at=None) -> bytes:
    """คอมเมนต์ในภาพย่อ: "dur=12.34" หรือ "dur=12.34;at=5.00" (at = เฟรมที่เลือกเป็นภาพปก) – ตรงกับแอป Android"""
    parts = [f"dur={dur:.2f}"] + ([f"at={at:.2f}"] if at is not None else [])
    return ";".join(parts).encode()


def thumb_fields(c) -> dict:
    if isinstance(c, (bytes, bytearray)):
        c = bytes(c).decode("ascii", "ignore")
    out = {}
    for p in (c or "").split(";"):
        k, _, v = p.partition("=")
        try:
            out[k] = float(v)
        except ValueError:
            pass
    return out


def _jpeg_comment(data) -> bytes:
    """อ่าน COM segment ของ JPEG โดยไม่ถอดภาพ"""
    i, n = 2, len(data)
    while i + 4 <= n and data[i] == 0xFF:
        marker, ln = data[i + 1], (data[i + 2] << 8) | data[i + 3]
        if marker == 0xFE and ln >= 2 and i + 2 + ln <= n:
            return bytes(data[i + 4:i + 2 + ln])
        if marker == 0xDA or ln < 2:
            return b""
        i += 2 + ln
    return b""


def encode_thumb(img, comment=b"") -> bytes:
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        base = Image.new("RGB", img.size, (37, 41, 53))
        base.paste(img, mask=img.split()[3])
        img = base
    else:
        img = img.convert("RGB")
    s = min(1.0, THUMB_SHORT / max(1, min(img.size)))
    if s < 1:
        img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=82, comment=comment)
    return out.getvalue()


def is_image(e: dict) -> bool:
    return e["mime"].startswith("image/")


def is_text(e: dict) -> bool:
    return e["mime"].startswith("text/") or Path(e["name"]).suffix.lower() in TEXT_EXT


def decode_text(raw) -> tuple:
    """→ (ข้อความ, encoding, ใช้ CRLF ไหม, ถอดได้ตรงเป๊ะไหม) – รองรับ UTF-8/UTF-16 และไทย TIS-620 (cp874)
    ถ้าถอดตรงไม่ได้ จะแสดงแบบแทนตัวอักษรเสียและเปิดแบบอ่านอย่างเดียว (กันบันทึกทับแล้วข้อมูลเพี้ยน)"""
    b = bytes(raw)
    cands = []
    if b.startswith(b"\xef\xbb\xbf"):
        cands.append("utf-8-sig")
    elif b.startswith((b"\xff\xfe", b"\xfe\xff")):
        cands.append("utf-16")
    cands += ["utf-8", "cp874"]
    text, enc, exact = None, "utf-8", False
    for c in cands:
        try:
            text, enc, exact = b.decode(c), c, True
            break
        except UnicodeDecodeError:
            continue
    if text is None or (exact and "\x00" in text and enc != "utf-16"):
        text, enc, exact = b.decode("utf-8", "replace"), "utf-8", False
    del b
    crlf = "\r\n" in text
    if crlf:
        text = text.replace("\r\n", "\n")
    return text, enc, crlf, exact


def text_snippet(vault: Vault, fid: str) -> str:
    """ข้อความต้นไฟล์ (1 KB แรก) สำหรับแสดงในช่องแกลเลอรี – ถอดรหัสในหน่วยความจำเท่านั้น ไม่เก็บลงดิสก์"""
    with vault.open_reader(fid) as r:
        raw = bytearray(r.read(1024) or b"")
    try:
        end = len(raw)
        if end == 1024:                       # ตัดกลางตัวอักษร UTF-8 → ถอยไปต้นตัวอักษรนั้น
            i = end - 1
            while i > 0 and raw[i] & 0xC0 == 0x80:
                i -= 1
            if raw[i] & 0xC0 == 0xC0:
                end = i
        text = decode_text(memoryview(raw)[:end])[0]
    finally:
        wipe(raw)
    return text.replace("\t", " ").lstrip()[:600]


# ----------------------------------------------------------------- app
def _self_cmd() -> list:
    """คำสั่งเปิดโปรแกรมนี้ใหม่ (.py / .exe ของ PyInstaller / Nuitka / AppImage)"""
    if os.environ.get("APPIMAGE"):
        return [os.environ["APPIMAGE"]] + sys.argv[1:]
    if getattr(sys, "frozen", False):
        return [sys.executable] + sys.argv[1:]
    if "__compiled__" in globals():
        return [sys.argv[0]] + sys.argv[1:]
    return [sys.executable, str(Path(__file__).resolve())] + sys.argv[1:]


def _take_restart_info() -> dict:
    """ข้อมูลที่โปรเซสเดิมส่งมาตอนล็อคแล้วเปิดใหม่ (ข้อความหน้าล็อค / ตำแหน่งหน้าต่าง) – ไม่มีข้อมูลลับ"""
    raw = os.environ.pop(_RESTART_ENV, None)      # ไม่ส่งต่อให้แอปอื่นที่เปิดจากโปรแกรมนี้
    if not raw:
        return {}
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


class App(NotesUI):
    APP_NAME = APP
    APP_VERSION = VERSION
    APP_BG = C["bg"]

    def __init__(self, root: tk.Tk):
        self.root = root
        self.vault = self._new_vault(load_vault_path())
        self.fake_session = False             # กำลังเปิดตู้หลอกอยู่ (หน้าตาเหมือนตู้จริงทุกอย่าง)
        self._sel_root = None                 # ตู้ที่เลือกไว้ตอนเปิดตู้หลอก (กลับไปตู้นี้ตอนล็อค)
        self._beat_n = 0
        self.busy = False
        self.pending_lock = False
        self.pending_close = False
        self._prog = None              # _Prog ของงานที่กำลังทำ (มีแถบความคืบหน้า)
        self._job_shown = None
        self._close_armed = 0.0
        self.in_dialog = False
        self._dialog_depth = 0
        self._lock_after_dialog = False
        self._lock_msg = ""
        self._blind_frame = None
        self._clip_dirty = False
        self._last_tick = time.time()
        self._tmp_left = []
        self._ws_prev = None          # สถานะล็อคหน้าจอ Windows ครั้งก่อน
        self._ws_ok = LOCK_ON_SESSION_LOCK
        self.last_activity = time.monotonic()
        self.tile = 170
        self.sort_mode = SORTS[0]
        self.thumb_gen = 0
        self.canvas = None
        self.main_frame = None
        self.viewer_open = False
        self.player = None
        self._player_job = None
        self.fullscreen = False
        self.p_volume = 1.0
        self.p_muted = False
        self._reset_view_state()

        self._restart_pending = False
        rinfo = _take_restart_info()
        root.title(f"{APP} v{VERSION}")
        geom = rinfo.get("geom")
        root.geometry(geom if isinstance(geom, str)
                      and re.fullmatch(r"\d{2,5}x\d{2,5}[+-]-?\d{1,5}[+-]-?\d{1,5}", geom) else "1100x700")
        if rinfo.get("state") == "zoomed":
            try:
                root.state("zoomed")
            except tk.TclError:
                try:
                    root.attributes("-zoomed", True)
                except tk.TclError:
                    pass
        elif rinfo.get("state") == "iconic":      # ล็อคเพราะย่อหน้าต่าง → เปิดใหม่แบบย่อไว้
            root.iconify()
        root.minsize(760, 480)
        root.configure(bg=C["bg"])
        self._setup_fonts()
        self._style()
        self.font_family = tkfont.nametofont("TkDefaultFont").actual("family")
        self.small_font = tkfont.Font(family=self.font_family, size=10)
        self._name_cache = {}

        self._tmp_left = wipe_dir(SESSION_TMP)      # เก็บกวาดไฟล์ที่ค้างจากการปิดแอปผิดปกติ
        try:   # ไฟล์ส่งออก/สำรองที่เขียนไม่เสร็จเพราะงานถูกขัดจังหวะครั้งก่อน
            self._cleaned_outputs = JOURNAL.cleanup_outputs()
        except Exception:  # noqa: BLE001
            self._cleaned_outputs = 0
        self._clean_tmp_traces()
        atexit.register(wipe_dir, SESSION_TMP)
        # คัดลอกข้อความจากไฟล์ในตู้ → จำไว้ เพื่อล้างคลิปบอร์ดตอนล็อค
        for cls in ("Text", "Entry", "TEntry"):            # คัดลอก/ตัดจากช่องข้อความ → ล้างตอนล็อค
            if sys.platform == "win32":
                # Windows: แอปคัดลอกเอง (แทนของ Tk) เพื่อใส่ป้ายห้ามเก็บประวัติ/ซิงก์ตั้งแต่แรก
                root.bind_class(cls, "<<Copy>>", lambda e: self._secure_copy(e, cut=False))
                root.bind_class(cls, "<<Cut>>", lambda e: self._secure_copy(e, cut=True))
            else:
                for ev in ("<<Copy>>", "<<Cut>>"):
                    root.bind_class(cls, ev, self._on_copy, add="+")
        if sys.platform == "win32":                  # กันแคปจอ dialog ของแอป (ย้ายโฟลเดอร์ เปลี่ยนชื่อ ฯลฯ)
            root.bind_class("Toplevel", "<Map>", self._protect_toplevel, add="+")

        self.container = ttk.Frame(root)
        self.container.pack(fill="both", expand=True)
        self._statusbar()

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Unmap>", self.on_unmap)
        root.bind("<FocusOut>", self.on_focus_out)
        for ev in ("<Any-KeyPress>", "<Motion>", "<Button>", "<MouseWheel>"):
            root.bind_all(ev, self.touch, add="+")
        root.bind_all("<MouseWheel>", self.on_wheel, add="+")
        root.bind_all("<Button-4>", self.on_wheel, add="+")
        root.bind_all("<Button-5>", self.on_wheel, add="+")
        for seq in ("<Left>", "<Right>", "<Up>", "<Down>", "<Return>", "<Delete>",
                    "<Escape>", "<space>", "<Control-a>", "<Command-a>", "<Prior>", "<Next>",
                    "<KeyPress-m>", "<KeyPress-M>", "<KeyPress-f>", "<KeyPress-F>", "<F11>",
                    "<BackSpace>", "<KeyPress-plus>", "<KeyPress-equal>", "<KeyPress-minus>",
                    "<KeyPress-0>", "<KP_Add>", "<KP_Subtract>", "<KP_0>"):
            try:
                root.bind(seq, self.on_key)
            except tk.TclError:
                pass
        root.after(2000, self.idle_check)
        root.after(300, self.protect_window)

        if self._cleaned_outputs:
            root.after(1500, lambda: self.status_var.set(
                f"🧹 ลบไฟล์ส่งออกที่เขียนไม่ครบจากงานที่ถูกขัดจังหวะครั้งก่อน {self._cleaned_outputs} รายการ"))
        # เปิดมาเจอหน้าโน้ตก่อนเสมอ (กดปุ่ม + ค้าง 2 วิ = หน้าใส่รหัสตู้) – ยกเว้นล็อคเพื่อสลับไปตู้อื่น
        self.notes_init(_user_config_dir())
        if rinfo.get("after") == "browse":
            self.reveal_vault()
        else:
            self.show_notes()
        if isinstance(rinfo.get("msg"), str) and rinfo["msg"]:
            self.status_var.set(rinfo["msg"][:200])
        if rinfo.get("after") == "browse":
            root.after(300, self.browse_vault)

    # ---------------------------------------------------------- look
    def _setup_fonts(self):
        """เลือกฟอนต์ที่แสดงภาษาไทยได้ แล้วตั้งเป็นฟอนต์หลักของแอป"""
        if sys.platform == "win32":
            prefs = ["Leelawadee UI", "Segoe UI", "Tahoma"]
        elif sys.platform == "darwin":
            prefs = ["Thonburi", "Sukhumvit Set", "Helvetica Neue"]
        else:
            prefs = ["Noto Sans Thai UI", "Noto Sans Thai", "Sarabun", "Loma", "Garuda",
                     "Waree", "Tlwg Typo", "Umpush"]
        have = {f.lower(): f for f in tkfont.families(self.root)}
        fam = next((have[p.lower()] for p in prefs if p.lower() in have), None)
        if not fam:
            return
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                     "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(name).configure(family=fam)
            except tk.TclError:
                pass

    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        base = ("TkDefaultFont", 11)
        s.configure(".", background=C["bg"], foreground=C["fg"], fieldbackground=C["panel2"],
                    bordercolor=C["panel2"], lightcolor=C["panel"], darkcolor=C["panel"],
                    font=base)
        s.configure("TFrame", background=C["bg"])
        s.configure("Panel.TFrame", background=C["panel"])
        s.configure("TLabel", background=C["bg"], foreground=C["fg"])
        s.configure("Panel.TLabel", background=C["panel"])
        s.configure("Muted.TLabel", foreground=C["muted"])
        s.configure("PanelMuted.TLabel", background=C["panel"], foreground=C["muted"])
        s.configure("Title.TLabel", font=("TkDefaultFont", 22, "bold"))
        s.configure("Err.TLabel", foreground=C["danger"])
        s.configure("Ok.TLabel", foreground=C["ok"])
        s.configure("TButton", background=C["panel2"], foreground=C["fg"], padding=(12, 6),
                    borderwidth=0)
        s.map("TButton", background=[("active", "#323849"), ("disabled", C["panel"])],
              foreground=[("disabled", C["muted"])])
        s.configure("Accent.TButton", background=C["accent"], foreground="white")
        s.map("Accent.TButton", background=[("active", "#4a78e6")])
        s.configure("Danger.TButton", foreground=C["danger"])
        s.configure("TEntry", padding=8, insertcolor=C["fg"])
        s.configure("Treeview", background=C["panel"], fieldbackground=C["panel"],
                    foreground=C["fg"], rowheight=30, borderwidth=0)
        s.configure("Treeview.Heading", background=C["panel2"], foreground=C["muted"], borderwidth=0)
        s.map("Treeview", background=[("selected", C["accent"])])
        s.configure("Toolbutton", background=C["panel2"], foreground=C["muted"], padding=(12, 5),
                    borderwidth=0)
        s.map("Toolbutton", background=[("selected", C["accent"]), ("active", "#323849")],
              foreground=[("selected", "white"), ("active", C["fg"])])
        s.configure("Vertical.TScrollbar", background=C["panel2"], troughcolor=C["bg"],
                    bordercolor=C["bg"], arrowcolor=C["muted"], lightcolor=C["panel2"],
                    darkcolor=C["panel2"])
        s.map("Vertical.TScrollbar", background=[("active", "#323849")])
        s.configure("TScale", background=C["bg"], troughcolor=C["panel2"])
        s.configure("Crumb.TButton", background=C["bg"], foreground=C["muted"], padding=(6, 2))
        s.map("Crumb.TButton", background=[("active", C["panel2"])], foreground=[("active", C["fg"])])
        s.configure("CrumbCur.TButton", background=C["bg"], foreground=C["fg"], padding=(6, 2),
                    font=("TkDefaultFont", 11, "bold"))
        s.map("CrumbCur.TButton", background=[("active", C["panel2"])])
        s.configure("TCombobox", arrowcolor=C["fg"], padding=4)
        s.map("TCombobox", fieldbackground=[("readonly", C["panel2"])],
              foreground=[("readonly", C["fg"])], selectbackground=[("readonly", C["panel2"])],
              selectforeground=[("readonly", C["fg"])])
        self.root.option_add("*TCombobox*Listbox.background", C["panel2"])
        self.root.option_add("*TCombobox*Listbox.foreground", C["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
        s.configure("TProgressbar", background=C["accent"], troughcolor=C["panel2"])

    def _statusbar(self):
        bar = ttk.Frame(self.root, style="Panel.TFrame")
        bar.pack(fill="x", side="bottom")
        self.status_bar = bar
        self.status_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.status_var, style="PanelMuted.TLabel").pack(
            side="left", padx=12, pady=4)
        self.pbar = ttk.Progressbar(bar, mode="indeterminate", length=160)
        # แผงความคืบหน้าของงานนำเข้า/ส่งออก (แสดงเฉพาะตอนมีงาน)
        jp = ttk.Frame(self.root, style="Panel.TFrame", padding=(12, 8, 12, 6))
        self.job_panel = jp
        self.job_var = tk.DoubleVar(value=0.0)
        self.job_file_var = tk.DoubleVar(value=0.0)
        self.job_title = tk.StringVar(value="")
        self.job_text = tk.StringVar(value="")
        self.job_file = tk.StringVar(value="")
        r1 = ttk.Frame(jp, style="Panel.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, textvariable=self.job_title, style="Panel.TLabel",
                  font=(tkfont.nametofont("TkDefaultFont").actual("family"), 11, "bold")).pack(side="left")
        # ยกเลิก: หยุดที่ไฟล์ปัจจุบัน – ไฟล์ที่เสร็จแล้วคงไว้, ไฟล์ที่ค้างครึ่งทางถูกลบทิ้ง, ต้นฉบับที่ยังไม่ได้ทำไม่ถูกแตะ
        self.job_cancel = ttk.Button(r1, text="ยกเลิก", command=self._cancel_job)
        self.job_cancel.pack(side="right", padx=(10, 0))
        ttk.Label(r1, textvariable=self.job_text, style="PanelMuted.TLabel").pack(side="right")
        ttk.Progressbar(jp, mode="determinate", maximum=100.0, variable=self.job_var).pack(fill="x", pady=(6, 4))
        r2 = ttk.Frame(jp, style="Panel.TFrame")
        r2.pack(fill="x")
        ttk.Progressbar(r2, mode="determinate", maximum=100.0, length=140,
                        variable=self.job_file_var).pack(side="right")
        ttk.Label(r2, textvariable=self.job_file, style="PanelMuted.TLabel").pack(side="left", fill="x", expand=True)
        ttk.Label(jp, text="⚠ อย่าปิดโปรแกรมจนกว่าจะเสร็จ – ถ้าถูกขัดจังหวะ (ไฟดับ/แครช) ไฟล์ที่ทำเสร็จแล้วไม่เสียหาย "
                           "และไฟล์ที่ค้างครึ่งทางจะถูกเก็บกวาดให้อัตโนมัติ",
                  style="PanelMuted.TLabel", wraplength=900).pack(anchor="w", pady=(4, 0))

    def _on_copy(self, _e=None):
        self._clip_dirty = True

    def _secure_copy(self, e, cut=False):
        """คัดลอก/ตัดข้อความที่เลือก → คลิปบอร์ดแบบไม่เข้าประวัติ (Windows) และจำไว้ล้างตอนล็อค"""
        w = e.widget
        try:
            if isinstance(w, tk.Text):
                if not w.tag_ranges("sel"):
                    return "break"
                text = w.get("sel.first", "sel.last")
            else:                                            # tk.Entry / ttk.Entry
                if not w.selection_present() or str(w.cget("show")):
                    return "break"                           # ช่องรหัสผ่าน: ห้ามคัดลอก
                text = w.get()[w.index("sel.first"):w.index("sel.last")]
        except tk.TclError:
            return "break"
        if not win_set_private_clipboard(text):
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
        self._clip_dirty = True
        if cut:
            try:
                w.delete("sel.first", "sel.last")
            except tk.TclError:
                pass
        return "break"

    def _clear_clipboard(self, force=False):
        if self._clip_dirty or force:
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append("")
                self.root.update_idletasks()
            except tk.TclError:
                pass
            self._clip_dirty = False

    def _protect_toplevel(self, e):
        if not isinstance(e.widget, tk.Toplevel):
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(e.widget.winfo_id())
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)
        except Exception:  # noqa: BLE001
            pass

    def _blind(self, msg):
        """ปิดทับหน้าจอทันที (ใช้ตอนต้องล็อคแต่ยังล็อคไม่ได้ เช่น มีงานค้าง/มี dialog เปิดอยู่)"""
        if self._blind_frame is not None and self._blind_frame.winfo_exists():
            self._blind_lbl.config(text="🔒\n\n" + msg)
            return
        f = tk.Frame(self.root, bg=C["bg"])
        f.place(x=0, y=0, relwidth=1, relheight=1)
        f.lift()
        self._blind_lbl = tk.Label(f, text="🔒\n\n" + msg, bg=C["bg"], fg=C["muted"],
                                   justify="center", font=(self.font_family, 13))
        self._blind_lbl.place(relx=0.5, rely=0.42, anchor="center")
        if self.busy and self._prog is not None:
            # งานยังทำต่อ: แสดงความคืบหน้ารวม (ไม่มีชื่อไฟล์)
            ttk.Progressbar(f, mode="determinate", maximum=100.0, length=360,
                            variable=self.job_var).place(relx=0.5, rely=0.56, anchor="center")
            tk.Label(f, textvariable=self.job_text, bg=C["bg"], fg=C["muted"],
                     font=(self.font_family, 10)).place(relx=0.5, rely=0.61, anchor="center")
        self._blind_frame = f

    def _unblind(self):
        if self._blind_frame is not None:
            try:
                self._blind_frame.destroy()
            except tk.TclError:
                pass
            self._blind_frame = None

    def _retry_tmp(self):
        self._tmp_left = [p for p in self._tmp_left if os.path.lexists(p)]
        if self._tmp_left:
            self._tmp_left = wipe_dir(SESSION_TMP)

    def protect_window(self):
        """Windows 10 2004+: ซ่อนหน้าต่างจากการแคปหน้าจอ/อัดจอ/แชร์จอ"""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            pass

    def clear(self):
        for w in self.container.winfo_children():
            w.destroy()

    # ---------------------------------------------------------- auto-lock
    def touch(self, _e=None):
        self.last_activity = time.monotonic()

    def idle_check(self):
        # ตั้งรอบถัดไปก่อนเสมอ → ต่อให้รอบนี้เกิดข้อผิดพลาด ระบบล็อคอัตโนมัติก็ไม่หยุดทำงาน
        self.root.after(2000, self.idle_check)
        try:
            self._idle_check_once()
        except Exception:  # noqa: BLE001
            try:   # ผิดพลาดระหว่างตรวจ → เลือกทางปลอดภัย: ล็อค
                if self.vault.is_unlocked and not self.busy and not self.in_dialog:
                    self.lock("ล็อคแล้ว (ระบบตรวจพบข้อผิดพลาด)")
            except Exception:  # noqa: BLE001
                pass

    def _session_locked_now(self) -> bool:
        """ตรวจ Win+L: ล็อคเฉพาะตอน 'เปลี่ยนจากไม่ล็อค → ล็อค' และปิดตัวตรวจเองถ้าดูไม่น่าเชื่อถือ"""
        if not self._ws_ok:
            return False
        st = windows_session_locked()
        if st is None:
            self._ws_ok = False
            return False
        prev, self._ws_prev = self._ws_prev, st
        if prev is None and st:
            self._ws_ok = False     # แอปเพิ่งเปิดแต่ตัวตรวจบอกว่าล็อค = ใช้กับเครื่องนี้ไม่ได้
            return False
        return prev is False and st is True

    @staticmethod
    def _new_vault(path) -> Vault:
        v = Vault(path, key_dir=APP_DIR)
        v.key_locator = remembered_key_path
        v.device = device_id(_user_config_dir())
        v.journal = JOURNAL
        v.gen_store = GENS
        return v

    def _heartbeat(self):
        """ทุก ~1 นาทีขณะเปิดตู้: อัปเดตป้าย 'กำลังเปิด' + รับการเปลี่ยนแปลงจากเครื่องอื่น (คลาวด์/แฟลชไดรฟ์)"""
        if not self.vault.is_unlocked or self.in_dialog:
            return
        self.vault.session_touch()
        if self.busy:            # งานยาวกำลังเขียนดัชนีอยู่ – รับการเปลี่ยนแปลงจากเครื่องอื่นหลังงานเสร็จ
            return
        before = self.vault.external_merges
        try:
            gained = self.vault.sync_from_disk()
        except RemoteRekey as ex:
            self.dlg(messagebox.showwarning, APP, str(ex))
            self.lock("ล็อคแล้ว – ตู้ถูกเปลี่ยนรหัสจากเครื่องอื่น")
            return
        if self.vault.external_merges != before and self.canvas is not None and not self.viewer_open:
            self.refresh_list()
            self.status_var.set("🔄 รับการเปลี่ยนแปลงจากเครื่องอื่นแล้ว"
                                + (f" (+{gained} รายการ)" if gained else ""))

    def _idle_check_once(self):
        self._beat_n += 1
        if self._beat_n % 30 == 0:                 # 30 × 2 วินาที = 1 นาที
            self._heartbeat()
        now = time.time()
        gap, self._last_tick = now - self._last_tick, now
        session_locked = self._session_locked_now()
        if self.vault.is_unlocked and not self._lock_after_dialog and not self.pending_lock:
            if session_locked:
                self.lock("ล็อคแล้ว (ล็อคหน้าจอ Windows)")
            elif gap > 20 and not self.in_dialog:
                # นาฬิกากระโดด = เครื่องเพิ่งตื่นจาก sleep/hibernate
                self.lock("ล็อคแล้ว (เครื่องเข้าโหมดพัก)")
            elif self.busy:
                self.last_activity = time.monotonic()      # งานยาวกำลังทำ = ยังใช้งานอยู่ (เหมือนเล่นวิดีโอ)
            elif time.monotonic() - self.last_activity > IDLE_LOCK_SEC:
                self.lock("ล็อคอัตโนมัติเพราะไม่มีการใช้งาน")
        if not self.vault.is_unlocked and not self.busy and not self.in_dialog:
            if session_locked or gap > 20:
                self.back_to_notes(True)
            else:
                self.notes_idle(time.monotonic() - self.last_activity, IDLE_LOCK_SEC)
        if self._tmp_left:
            self._retry_tmp()
            if self._tmp_left and not self.vault.is_unlocked and not self.busy:
                self.status_var.set(f"⚠ ไฟล์ชั่วคราว {len(self._tmp_left)} ไฟล์ยังลบไม่ได้เพราะแอปอื่นเปิดอยู่ – "
                                    "ปิดแอปนั้นแล้วระบบจะลบให้อัตโนมัติ")

    def on_unmap(self, e):
        if (LOCK_ON_MINIMIZE and e.widget is self.root and self.root.state() == "iconic"):
            if not self.vault.is_unlocked and not self.busy:
                self.back_to_notes(True)          # หน้าใส่รหัสตู้/หน้าโน้ต → กลับหน้าโน้ต + ล็อค PIN โน้ต
            else:
                self.lock("ล็อคแล้ว (ย่อหน้าต่าง)")

    def on_focus_out(self, e):
        if LOCK_ON_FOCUS_LOSS and e.widget is self.root and not self.in_dialog:
            self.root.after(300, self._focus_lock_check)

    def _focus_lock_check(self):
        if self.root.focus_get() is None and not self.in_dialog:
            self.lock("ล็อคแล้ว (สลับไปแอปอื่น)")

    def lock(self, msg="ล็อคแล้ว", after=None):
        if self.busy:
            # งานเข้ารหัส/ถอดรหัสกำลังทำ: ปิดทับจอทันที แล้วล็อคเมื่องานเสร็จ
            self.pending_lock = True
            self._lock_msg = msg
            if self.vault.is_unlocked:
                self._blind("ล็อคแล้ว – รอให้งานที่ค้างอยู่เสร็จก่อน…")
            return
        if not self.vault.is_unlocked:
            return
        if self.in_dialog:
            # มี dialog เปิดอยู่: ปิดทับจอ + ปิด dialog ของแอปทั้งหมด แล้วล็อคทันทีที่ dialog ระบบปิด
            self._lock_after_dialog = True
            self._lock_msg = msg
            self._blind("ล็อคแล้ว – ปิดหน้าต่างที่ค้างอยู่เพื่อไปหน้าใส่รหัส")
            for w in list(self.root.winfo_children()):
                if isinstance(w, tk.Toplevel):
                    try:
                        w.destroy()
                    except tk.TclError:
                        pass
            return
        self._text_autosave()
        self._unblind()
        self._clear_clipboard()
        self._reset_view_state()
        self.vault.session_release()
        self.vault.lock()
        if self.fake_session:                  # กลับไปที่ตู้ที่เลือกไว้
            self.fake_session = False
            self.vault = self._new_vault(self._sel_root)
        self._tmp_left = wipe_dir(SESSION_TMP)
        self._clean_tmp_traces()
        # ทำลาย widget ของแกลเลอรีก่อน แล้วค่อยเขียนทับ – ล็อคแล้วกลับหน้าโน้ต (สลับตู้ = หน้าใส่รหัส)
        if after == "browse":
            self.show_unlock()
        else:
            self.back_to_notes(True)
        self.status_var.set(msg)
        self.root.after(30, self._scrub_memory)
        if RESTART_ON_LOCK and not self.pending_close:      # ปิดแอปอยู่แล้ว → ไม่ต้องเปิดใหม่
            self._restart_pending = True
            self.root.after(250, lambda: self._restart(msg, after))

    def _restart(self, msg, after=None):
        """ล็อคแล้ว "ปิดโปรแกรมแล้วเปิดใหม่": โปรเซสเดิมจบ → หน่วยความจำทั้งหมดคืนระบบ
        (เศษข้อความจากหน้าแก้ไข/ชื่อไฟล์ที่ Python/Tk ปล่อยไว้ ซึ่งเขียนทับเองไม่ได้ทั้งหมด)"""
        self._restart_pending = False
        if self.vault.is_unlocked or self.busy or self.in_dialog or self.pending_close:
            return                               # ปลดล็อคใหม่ไปแล้ว / มีงานหรือหน้าต่างค้าง → ไม่ปิด
        try:
            st = self.root.state()
            info = {"msg": msg or "", "geom": self.root.geometry(),
                    "state": st if st in ("zoomed", "iconic") else "normal", "after": after}
            env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEIPASS"))}
            env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"           # exe ของ PyInstaller: เริ่มใหม่ทั้งหมด
            env[_RESTART_ENV] = json.dumps(info, ensure_ascii=False)
            kw = dict(env=env, cwd=os.getcwd(), stdin=subprocess.DEVNULL,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            if os.name == "nt":
                kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kw["start_new_session"] = True
            subprocess.Popen(_self_cmd(), **kw)
        except Exception:  # noqa: BLE001 – เปิดใหม่ไม่ได้: อยู่ในโปรเซสเดิมต่อ (ล็อคแล้วตามปกติ)
            if after == "browse":
                self.browse_vault()
            return
        self.root.withdraw()
        self.root.destroy()                      # mainloop จบ → ลบไฟล์ชั่วคราว (atexit) แล้วโปรเซสนี้ปิด

    def _wipe_decoded(self):
        """เขียนทับภาพย่อ (bytearray) ที่ถอดรหัสไว้ และปิดรูปที่ decode แล้ว – เท่าที่ Python ทำได้"""
        for v in getattr(self, "thumb_cache", {}).values():
            try:
                wipe(v)
            except Exception:  # noqa: BLE001
                pass
        for attr in ("v_pil", "preview_pil"):
            img = getattr(self, attr, None)
            if img is not None:
                scrub_pil(img)
        for ph in list(getattr(self, "thumb_tk", {}).values()) + [getattr(self, "v_tk", None)]:
            if ph is not None:
                blank_photo(ph)
        self._name_cache = {}                 # แคชชื่อไฟล์สำหรับวาดแกลเลอรี (เดิมค้างหลังล็อค)
        self.snippet_cache = {}               # ข้อความต้นไฟล์ .txt ที่แสดงในช่องแกลเลอรี
        try:
            if getattr(self, "search_var", None) is not None:
                self.search_var.set("")
        except tk.TclError:
            pass

    def _clean_tmp_traces(self):
        """ภาพย่อ/ไฟล์ล่าสุดที่แอปภายนอกสร้างจากไฟล์ชั่วคราวของเรา (ทำในเบื้องหลัง)"""
        threading.Thread(target=lambda: traces.clean_traces_under(SESSION_TMP), daemon=True).start()

    def _scrub_tcl(self):
        """เขียนทับหน่วยความจำว่างของ Tcl/Tk (ข้อความใน Text/Canvas/Label เดิม)"""
        try:
            self.root.tk.eval(
                "set ::_bs_s {}; foreach sz {8 16 24 32 48 64 96 128 192 256 384 512 768 1024 "
                "2048 4096 8192 16384} { for {set i 0} {$i < 2500} {incr i} "
                "{ lappend ::_bs_s [string repeat \" \" [expr {$sz + $i % 8}]] } }; unset ::_bs_s")
        except tk.TclError:
            pass

    def _scrub_memory(self):
        """หลังล็อค: เขียนทับหน่วยความจำว่างทั้งของ Python และ Tcl/Tk"""
        if self.vault.is_unlocked:
            return
        gc.collect()
        self._scrub_tcl()
        scrub_heap()

    def _reset_view_state(self):
        """ล้างภาพย่อ/รูปที่ถอดรหัสแล้ว และหยุดตัวเล่นวิดีโอ"""
        self._stop_player()
        self._set_fullscreen(False)
        self.thumb_gen += 1          # หยุด thread สร้างภาพย่อ
        self._wipe_decoded()
        self.thumb_cache = {}
        self.thumb_failed = set()
        self.thumb_tk = {}
        self.v_pil = self.v_tk = None
        self.viewer_open = False
        self.canvas = None
        self.snippet_cache = {}      # หลัง canvas = None – กันวาดช่องไฟล์ข้อความซ้ำระหว่างล็อค
        self.main_frame = None
        self.sel = set()
        self.items = []
        self.cur_folder = None
        self.dir_info = {}
        self.cover_of = {}

    def on_close(self):
        if self.busy:
            now = time.monotonic()
            if self._prog is not None and now - self._close_armed > 4:
                # งานนำเข้า/ส่งออกกำลังทำ: ไม่ปิดทันที
                self._close_armed = now
                self.root.bell()
                self.status_var.set("⚠ กำลังทำงานอยู่ – ยังปิดโปรแกรมไม่ได้ "
                                    "(กดปิดอีกครั้งภายใน 4 วินาที = ปิดเองอัตโนมัติเมื่องานเสร็จ)")
                return
            # ปิดทับจอทันที แล้วล็อค+ปิดแอปเองเมื่องานเสร็จ
            self.pending_close = True
            self.lock("กำลังปิดแอป")
            self._blind("กำลังปิดแอป – รอให้งานที่ค้างอยู่เสร็จก่อน…")
            return
        if self.in_dialog:
            return
        self._text_autosave()
        self._unblind()
        self._clear_clipboard()
        self._reset_view_state()
        if self.vault.is_unlocked:
            self.vault.session_release()
        self.vault.lock()
        left = wipe_dir(SESSION_TMP)
        while left:
            names = "\n".join(p.name for p in left[:5])
            if not messagebox.askretrycancel(
                    APP, f"ไฟล์ชั่วคราวที่ถอดรหัสแล้ว {len(left)} ไฟล์ ยังลบไม่ได้ เพราะแอปอื่นเปิดอยู่:\n{names}\n\n"
                         "ปิดแอปที่เปิดไฟล์นั้นแล้วกด Retry\n(กด Cancel = ปิดเลย แล้วจะลบให้ตอนเปิดแอปครั้งหน้า)",
                    parent=self.root):
                break
            left = wipe_dir(SESSION_TMP)
        self.root.destroy()

    # ---------------------------------------------------------- dialogs
    def _begin_dialog(self):
        self._dialog_depth += 1
        self.in_dialog = True

    def _end_dialog(self) -> bool:
        """คืน True ถ้าระหว่างเปิด dialog มีคำสั่งล็อค (ผลของ dialog ต้องทิ้ง)"""
        self._dialog_depth = max(0, self._dialog_depth - 1)
        self.in_dialog = self._dialog_depth > 0
        self.touch()
        self._last_tick = time.time()
        if self._lock_after_dialog:
            if not self.in_dialog:
                self._lock_after_dialog = False
                self.lock(self._lock_msg)
            return True
        return False

    def dlg(self, fn, *a, **kw):
        """เรียก dialog; ถ้าระหว่างนั้นถึงเวลาล็อค (ไม่ใช้งาน/ย่อจอ) จะล็อคทันทีที่ dialog ปิด และทิ้งผลลัพธ์"""
        self._begin_dialog()
        res = None
        try:
            res = fn(*a, parent=self.root, **kw)
        finally:
            locked = self._end_dialog()
        return None if locked else res

    def ask_password(self, title, prompt, confirm=False):
        pw = self.dlg(simpledialog.askstring, title, prompt, show="•")
        if not pw:
            return None
        if confirm:
            if len(pw) < MIN_PASSWORD:
                self.dlg(messagebox.showerror, title, f"รหัสต้องยาวอย่างน้อย {MIN_PASSWORD} ตัวอักษร")
                return None
            pw2 = self.dlg(simpledialog.askstring, title, "ยืนยันรหัสอีกครั้ง", show="•")
            if pw != pw2:
                self.dlg(messagebox.showerror, title, "รหัสทั้งสองช่องไม่ตรงกัน")
                return None
        return pw

    # ---------------------------------------------------------- tasks
    def run_task(self, fn, on_ok=None, label="กำลังทำงาน…"):
        """รันงานหนัก (เข้ารหัส/ถอดรหัส) ใน thread แยก ไม่ให้หน้าจอค้าง"""
        self.busy = True
        self.status_var.set(label)
        self.pbar.pack(side="right", padx=12)
        self.pbar.start(12)
        self._set_enabled(False)
        q: queue.Queue = queue.Queue()
        prog = _Prog(q)
        self._prog = prog
        keep_awake(True)

        def worker():
            try:
                q.put(("ok", fn(prog)))
            except Exception as ex:  # noqa: BLE001
                q.put(("err", ex))

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                while True:
                    kind, val = q.get_nowait()
                    if kind == "prog":
                        self.status_var.set(val)
                        continue
                    self.busy = False
                    self._prog = None
                    self._show_job(None)
                    keep_awake(False)
                    self.last_activity = time.monotonic()
                    self.pbar.stop()
                    self.pbar.pack_forget()
                    self._set_enabled(True)
                    self.status_var.set("")
                    if self.pending_lock or self.pending_close:
                        self.pending_lock = False
                        self.lock(self._lock_msg or "ล็อคแล้ว")
                        if self.pending_close:
                            self.pending_close = False
                            self.on_close()
                        return
                    if kind == "ok":
                        if on_ok:
                            on_ok(val)
                    else:
                        self.show_error(val)
                    return
            except queue.Empty:
                pass
            if prog.job is not None:
                self._show_job(prog.job)
            self.root.after(80, poll)

        poll()

    def _show_job(self, job):
        """อัปเดต/ซ่อนแผงความคืบหน้า"""
        if job is None:
            if self._job_shown is not None:
                self.job_panel.pack_forget()
                self._job_shown = None
            return
        if self._job_shown is not job:
            self._job_shown = job
            self.job_cancel.configure(text="ยกเลิก")
            self.job_cancel.state(["!disabled"])
            self.job_panel.pack(side="bottom", fill="x", before=self.container)
            self.pbar.stop()
            self.pbar.pack_forget()
        self.job_title.set(job.title)
        self.job_var.set(job.frac() * 100)
        self.job_text.set(job.summary())
        self.job_file_var.set(job.file_frac() * 100)
        nm = job.name if len(job.name) <= 70 else job.name[:40] + "…" + job.name[-25:]
        self.job_file.set(f"{job.phase}  {nm}".strip())

    def _cancel_job(self):
        if self._prog is not None and self._prog.job is not None:
            self._prog.cancelled.set()
            self.job_cancel.configure(text="กำลังยกเลิก…")
            self.job_cancel.state(["disabled"])

    def _set_enabled(self, on: bool):
        for w in getattr(self, "action_buttons", []):
            try:
                w.state(["!disabled"] if on else ["disabled"])
            except tk.TclError:
                pass

    def show_error(self, ex: Exception):
        if isinstance(ex, RemoteRekey):
            self.dlg(messagebox.showwarning, APP, str(ex))
            self.lock("ล็อคแล้ว – ตู้ถูกเปลี่ยนรหัสจากเครื่องอื่น")
            return
        if isinstance(ex, (VaultError, OSError)):
            self.dlg(messagebox.showerror, APP, str(ex))
        else:
            self.dlg(messagebox.showerror, APP, f"เกิดข้อผิดพลาด: {ex!r}")

    # ---------------------------------------------------------- setup screen
    def show_setup(self):
        self.clear()
        f = ttk.Frame(self.container)
        f.place(relx=0.5, rely=0.45, anchor="center")
        ttk.Label(f, text="🔐 BestSpace", style="Title.TLabel").pack(pady=(0, 2))
        ttk.Label(f, text=CREDIT, style="Muted.TLabel").pack(pady=(0, 6))
        ttk.Label(f, text="สร้างตู้เซฟใหม่ – ตั้งรหัสผ่านหลัก", style="Muted.TLabel").pack()
        ttk.Label(f, text=f"ตำแหน่งตู้: {self.vault.root}", style="Muted.TLabel",
                  wraplength=460).pack(pady=(2, 16))
        p1 = ttk.Entry(f, show="•", width=34)
        p2 = ttk.Entry(f, show="•", width=34)
        ttk.Label(f, text="รหัสผ่าน").pack(anchor="w")
        p1.pack(pady=(2, 8))
        ttk.Label(f, text="ยืนยันรหัสผ่าน").pack(anchor="w")
        p2.pack(pady=(2, 8))
        err = ttk.Label(f, text="", style="Err.TLabel")
        err.pack()
        use_key = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="🔑 ใช้ไฟล์กุญแจประจำเครื่องด้วย (แนะนำ)", variable=use_key).pack(anchor="w", pady=(6, 0))
        ttk.Label(f, text="สร้าง bestspace.key ไว้ข้างโปรแกรม – คนที่ได้ไปแค่โฟลเดอร์ .bestspace\n"
                          "จะเดารหัสผ่านไม่ได้เลย (ต้องมีทั้งรหัสผ่าน + ไฟล์กุญแจ)",
                  style="Muted.TLabel", justify="left").pack(anchor="w", padx=(24, 0))
        ttk.Label(f, text="⚠ ลืมรหัส หรือไฟล์กุญแจหาย = เปิดไฟล์ไม่ได้อีกเลย ไม่มีทางกู้คืน",
                  style="Muted.TLabel").pack(pady=(8, 10))

        def go(_e=None):
            a, b = p1.get(), p2.get()
            if len(a) < MIN_PASSWORD:
                err.config(text=f"รหัสต้องยาวอย่างน้อย {MIN_PASSWORD} ตัวอักษร")
                return
            if a != b:
                err.config(text="รหัสทั้งสองช่องไม่ตรงกัน")
                return
            p1.delete(0, "end")
            p2.delete(0, "end")
            want_key = use_key.get()

            def created(new_key):
                save_vault_path(self.vault.root)
                Lockout(self.vault).succeeded()
                self.show_main()
                if new_key is not None:
                    self.root.after(200, lambda: self._prompt_key_backup(new_key, first=True))

            self.run_task(lambda _p: self.vault.create(a, use_keyfile=want_key), created, "กำลังสร้างตู้…")

        btn = ttk.Button(f, text="สร้างตู้เซฟ", style="Accent.TButton", command=go)
        btn.pack(fill="x")
        bb = ttk.Button(f, text="📂 เลือกตู้ที่มีอยู่ / สร้างที่อื่น…", command=self.browse_vault)
        bb.pack(fill="x", pady=(8, 0))
        self.action_buttons = [btn, bb]
        p2.bind("<Return>", go)
        p1.focus_set()

    # ---------------------------------------------------------- unlock screen
    def show_unlock(self):
        self._unblind()
        self.clear()
        f = ttk.Frame(self.container)
        f.place(relx=0.5, rely=0.45, anchor="center")
        ttk.Label(f, text="🔒", font=("TkDefaultFont", 48)).pack()
        ttk.Label(f, text="BestSpace", style="Title.TLabel").pack(pady=(0, 2))
        ttk.Label(f, text=CREDIT, style="Muted.TLabel").pack(pady=(0, 4))
        needs_key = self.vault.needs_keyfile()
        ttk.Label(f, text="ใส่รหัสผ่านเพื่อเปิดตู้" + ("  •  🔑 ใช้ไฟล์กุญแจ" if needs_key else ""),
                  style="Muted.TLabel").pack()
        ttk.Label(f, text=str(self.vault.root), style="Muted.TLabel",
                  wraplength=460).pack(pady=(2, 14))
        pw = ttk.Entry(f, show="•", width=34)
        pw.pack(pady=4)
        err = ttk.Label(f, text="", style="Err.TLabel", wraplength=420, justify="center")
        err.pack(pady=4)
        lockout = Lockout(self.vault)

        def tick():
            """นับถอยหลังเวลารอ (จำข้ามการปิดแอป)"""
            try:
                if not err.winfo_exists() or self.vault.is_unlocked:
                    return
            except tk.TclError:
                return
            left = lockout.wait_left()
            if left > 0:
                st = lockout.load()
                err.config(style="Err.TLabel", text=f"ใส่รหัสผิด {st['fails']} ครั้ง – รออีก {fmt_wait(left)}")
                btn.state(["disabled"])
                self.root.after(1000, tick)
            elif "disabled" in btn.state() and not self.busy:
                btn.state(["!disabled"])
                err.config(text="")

        def go(_e=None):
            if lockout.wait_left() > 0 or self.busy:
                return
            err.config(style="Err.TLabel")            # ข้อความสีเขียว (เลือกกุญแจสำเร็จ) → กลับเป็นสีแดงสำหรับข้อผิดพลาด
            p = pw.get()
            pw.delete(0, "end")
            if not p:
                return

            def task(_prog):
                # รหัสไม่ใช่ของตู้ที่เลือก (หรือไม่มีไฟล์กุญแจ) → ลองเป็นรหัสตู้หลอก
                try:
                    self.vault.unlock(p)
                except WrongPassword:
                    fv = self._open_fake(p)
                    return ("fake", fv) if fv else ("wrong", None)
                except KeyfileError as ex:
                    fv = self._open_fake(p)
                    return ("fake", fv) if fv else ("nokey", str(ex))
                _prog("ตรวจไฟล์ขัดแย้งจากคลาวด์…")
                try:
                    report = self.vault.merge_conflicts()
                except Exception as ex:  # noqa: BLE001
                    report = {"error": str(ex)}
                try:   # ไฟล์ที่เข้ารหัสค้างจากงานนำเข้าที่ถูกขัดจังหวะครั้งก่อน
                    report["recovered"] = self.vault.recover_interrupted()
                except Exception:  # noqa: BLE001
                    pass
                report["rollback"] = self.vault.rollback
                return ("ok", (self.vault.session_other(), report))

            def done(r):
                kind, msg = r
                if kind == "wrong":
                    st = lockout.failed()
                    if lockout.wait_left() > 0:
                        tick()
                    else:
                        left_free = LOCK_FREE_TRIES - st["fails"]
                        hint = ""
                        try:
                            if any(conflict_kind(n) == "vault" for n in os.listdir(self.vault.root)):
                                hint = ("\n(พบ vault.json อีกฉบับจากโปรแกรมซิงค์ – ถ้าเพิ่งเปลี่ยนรหัสจากเครื่องอื่น "
                                        "รอให้ซิงค์เสร็จ หรือใช้รหัสเดิม)")
                        except OSError:
                            pass
                        err.config(text="รหัสผ่านไม่ถูกต้อง" + (f" (เหลืออีก {left_free} ครั้งก่อนต้องรอ)"
                                                              if 0 < left_free < LOCK_FREE_TRIES else "") + hint)
                    pw.focus_set()
                elif kind == "nokey":
                    err.config(text=f"🔑 {msg}\nวางไฟล์กุญแจไว้ข้างโปรแกรม หรือกด “เลือกไฟล์กุญแจ…”")
                elif kind == "fake":
                    # ตู้หลอก: ไม่ล้างตัวนับรหัสผิดของตู้จริง (เจ้าของยังเห็นว่ามีคนพยายามเปิด)
                    self._sel_root = self.vault.root
                    self.vault = msg
                    self.fake_session = True
                    self.vault.session_touch(first=True)
                    self.touch()
                    self.show_main()
                else:
                    other, report = msg
                    if other is not None:
                        where = ("อีกหน้าต่างของ BestSpace บนเครื่องนี้" if other["same_device"]
                                 else "เครื่องอื่น (ผ่านคลาวด์/แฟลชไดรฟ์)")
                        mins = int(other["age"] // 60)
                        go_on = self.dlg(
                            messagebox.askyesno, "ตู้กำลังเปิดอยู่ที่อื่น",
                            f"ตู้นี้กำลังเปิดอยู่บน{where}\n(ยืนยันว่ายังเปิดอยู่เมื่อ "
                            f"{'ไม่ถึง 1 นาที' if mins < 1 else f'{mins} นาที'}ที่แล้ว)\n\n"
                            "เปิดพร้อมกันได้ – แอปจะรวมรายการไฟล์ให้อัตโนมัติ แต่ถ้าคลาวด์ยังซิงค์ไม่ทัน "
                            "อาจเกิดไฟล์ขัดแย้ง\nแนะนำ: ล็อคตู้ที่นั่นก่อน แล้วรอให้ซิงค์เสร็จ "
                            "(ถ้าเครื่องนั้นปิดไปแล้ว ป้ายนี้จะหมดอายุเองใน 5 นาที)\n\nเปิดต่อเลยไหม?",
                            icon="warning")
                        if not go_on:
                            if self.vault.is_unlocked:
                                self.vault.lock()
                            try:
                                err.config(text="ยังไม่ได้เปิดตู้ – ล็อคตู้ที่เครื่องอื่นก่อน แล้วลองใหม่")
                            except tk.TclError:
                                pass
                            return
                    st = lockout.succeeded()
                    self.vault.session_touch(first=True)
                    self.touch()
                    self.show_main()
                    self._report_conflicts(report)
                    if st["since_ok"]:
                        when = time.strftime("%d/%m/%Y %H:%M", time.localtime(st["last_fail"]))
                        self.root.after(300, lambda: self.dlg(
                            messagebox.showwarning, "มีคนพยายามเปิดตู้",
                            f"ตั้งแต่เปิดตู้ครั้งก่อน มีการใส่รหัสผ่านผิด {st['since_ok']} ครั้ง\n"
                            f"ครั้งล่าสุด: {when}\n\nถ้าไม่ใช่คุณ ควรเปลี่ยนรหัสผ่าน (เมนู ⚙)"))

            self.run_task(task, done, "กำลังปลดล็อค…")

        btn = ttk.Button(f, text="ปลดล็อค", style="Accent.TButton", command=go)
        btn.pack(fill="x", pady=(6, 0))
        bb = ttk.Button(f, text="📂 เลือกตู้อื่น…", command=self.browse_vault)
        bb.pack(fill="x", pady=(8, 0))
        self.action_buttons = [btn, bb]
        if needs_key:
            kb = ttk.Button(f, text="🔑 เลือกไฟล์กุญแจ… (ย้ายเครื่อง/กู้จากที่สำรอง)",
                            command=lambda: self._import_keyfile(err))
            kb.pack(fill="x", pady=(8, 0))
            self.action_buttons.append(kb)
        pw.bind("<Return>", go)
        pw.focus_set()
        tick()

    def _report_conflicts(self, report):
        if not report:
            return
        lines = []
        if report.get("gained"):
            lines.append(f"✓ รวมไฟล์ขัดแย้งจากคลาวด์ {report['merged']} ชุด – ได้รายการคืน {report['gained']} รายการ")
        elif report.get("merged"):
            lines.append(f"✓ ลบไฟล์ขัดแย้งจากคลาวด์ {report['merged']} ชุด (ไม่มีรายการตกหล่น)")
        if report.get("unmergeable"):
            lines.append("⚠ รวมไม่ได้ (เข้ารหัสด้วยรหัสผ่านอื่น – อาจเปลี่ยนรหัสจากอีกเครื่อง):\n   "
                         + "\n   ".join(report["unmergeable"][:5]))
        if report.get("vault_conflicts"):
            lines.append("⚠ พบ vault.json หลายฉบับ (เปลี่ยนรหัสพร้อมกันจาก 2 เครื่อง?):\n   "
                         + "\n   ".join(report["vault_conflicts"][:5])
                         + "\n   ไม่ได้ลบให้ – ถ้าทุกอย่างปกติ ลบไฟล์เหล่านี้เองได้")
        if report.get("error"):
            lines.append("⚠ ตรวจไฟล์ขัดแย้งไม่สำเร็จ: " + report["error"])
        if report.get("rollback"):
            lines.append("⚠ ตู้นี้เก่ากว่าที่เครื่องนี้เคยเปิดครั้งล่าสุด – อาจถูกย้อนกลับเป็นเวอร์ชันเก่า\n"
                         "   (จากคลาวด์ / ซิงก์ทับ / กู้จากไฟล์สำรอง) ไฟล์ที่ลบไปแล้วอาจกลับมา หรือไฟล์ที่เพิ่มล่าสุดอาจหายไป\n"
                         "   ถ้าเพิ่งกู้จากไฟล์สำรองเอง ไม่ต้องกังวล • ถ้าไม่ใช่ ตรวจรายการไฟล์ และดูประวัติเวอร์ชันในคลาวด์")
        if report.get("recovered"):
            lines.append(f"✓ เก็บกวาดไฟล์ที่เข้ารหัสค้างจากงานนำเข้าที่ถูกขัดจังหวะครั้งก่อน {report['recovered']} ไฟล์ "
                         "(ต้นฉบับยังอยู่ – นำเข้าใหม่ได้)")
        warn = any(x.startswith("⚠") for x in lines)
        if lines and warn:
            self.root.after(200, lambda: self.dlg(messagebox.showwarning, "ไฟล์ขัดแย้งจากคลาวด์", "\n\n".join(lines)))
        elif lines:
            self.root.after(800, lambda: self.status_var.set(lines[0]))

    # ---------------------------------------------------------- keyfile
    def _import_keyfile(self, err_label=None):
        """เลือกไฟล์กุญแจ แล้วจำตำแหน่งไว้ อ่านจากที่นั่นทุกครั้งที่ปลดล็อค (ไม่คัดลอก) จนกว่าจะเลือกใหม่"""
        path = self.dlg(filedialog.askopenfilename, title="เลือกไฟล์กุญแจ (.key)",
                        filetypes=[("BestSpace key", "*.key"), ("ทุกไฟล์", "*.*")])
        if not path:
            return
        sec = read_keyfile(path)
        if sec is None:
            self.dlg(messagebox.showerror, APP, "ไฟล์นี้ไม่ใช่ไฟล์กุญแจของ BestSpace")
            return
        want = (self.vault.meta().get("keyfile") or {}).get("fp")
        if want and keyfile_fp(sec) != want:
            self.dlg(messagebox.showerror, APP, f"ไฟล์กุญแจนี้ไม่ใช่ของตู้นี้\n"
                                                f"(ของตู้นี้: {want} • ไฟล์นี้: {keyfile_fp(sec)})")
            return
        # จำตำแหน่งที่เลือก แล้วอ่านจากที่นั่นทุกครั้งที่ปลดล็อค (ไม่คัดลอกกุญแจมาไว้ข้างตู้)
        # → กุญแจอยู่คนละที่กับตู้ (แฟลชไดรฟ์/โฟลเดอร์คลาวด์) ไม่มีที่นั่น = เปิดตู้ไม่ได้
        saved = remember_key_path(keyfile_fp(sec), Path(path))
        wipe(sec)
        local = find_keyfile(APP_DIR, want) if want else None
        msg = (f"✓ ใช้ไฟล์กุญแจจาก {Path(path).name} – จะอ่านจากตำแหน่งนี้ทุกครั้ง (ไม่คัดลอก) ใส่รหัสผ่านเพื่อเปิดตู้"
               + ("" if saved else "\n(บันทึกตำแหน่งไม่ได้ – ใช้ได้เฉพาะรอบนี้)")
               + ("\n⚠ ยังมีสำเนากุญแจข้างโปรแกรม – ลบเองถ้าต้องการให้กุญแจอยู่ที่เดียว" if local else ""))
        if err_label is not None:
            try:
                # สำเร็จ = สีเขียว (มีคำเตือนต่อท้ายก็ยังถือว่าเลือกกุญแจสำเร็จ)
                err_label.config(text=msg, style="Ok.TLabel")
                return
            except tk.TclError:
                pass
        self.dlg(messagebox.showinfo, APP, msg)

    def _prompt_key_backup(self, key_path, first=False):
        msg = ("สร้างไฟล์กุญแจประจำเครื่องแล้ว:\n" if first else "") + f"{key_path}\n\n" \
              "ถ้าไฟล์นี้หาย (ลบผิด / ลง Windows ใหม่ / เครื่องเสีย) จะเปิดตู้ไม่ได้อีกเลย แม้รู้รหัสผ่าน\n\n" \
              "สำรองไฟล์กุญแจไว้ที่อื่นตอนนี้เลยไหม? (แนะนำ: แฟลชไดรฟ์ หรือที่ปลอดภัย\n" \
              "ที่ไม่ใช่ที่เดียวกับโฟลเดอร์ .bestspace หรือไฟล์สำรองของตู้)"
        if self.dlg(messagebox.askyesno, "สำรองไฟล์กุญแจ", msg, icon="warning"):
            self.backup_keyfile()

    def backup_keyfile(self):
        if not self.vault.is_unlocked:
            return
        src = self.vault.keyfile_path()
        sec = read_keyfile(src) if src else None
        if sec is None:
            self.dlg(messagebox.showerror, APP, "ไม่พบไฟล์กุญแจของตู้นี้")
            return
        dest = self.dlg(filedialog.asksaveasfilename, title="บันทึกไฟล์กุญแจสำรอง",
                        initialfile=f"bestspace-{keyfile_fp(sec)}.key", defaultextension=".key",
                        filetypes=[("BestSpace key", "*.key")])
        if not dest:
            return
        dest = Path(dest)
        try:
            same = self.vault.root.resolve() in dest.resolve().parents
        except OSError:
            same = False
        if same:
            self.dlg(messagebox.showerror, APP, "ห้ามเก็บไฟล์กุญแจไว้ในโฟลเดอร์ .bestspace – เลือกที่อื่น")
            return
        try:
            if dest.exists():
                if not self.dlg(messagebox.askyesno, APP, f"{dest.name} มีอยู่แล้ว เขียนทับไหม?"):
                    return
                secure_delete(dest)
            write_keyfile(dest, sec)
        except OSError as ex:
            self.dlg(messagebox.showerror, APP, f"บันทึกไม่ได้: {ex}")
            return
        cloud = "\n\n⚠ ที่นี่เป็นโฟลเดอร์ซิงค์คลาวด์ – ถ้าตู้อยู่บนคลาวด์เดียวกัน คนที่เข้าบัญชีคลาวด์ได้จะมีทั้งสองอย่าง" \
            if in_cloud_folder(dest) else ""
        self.dlg(messagebox.showinfo, "สำรองไฟล์กุญแจ", f"บันทึกแล้ว:\n{dest}{cloud}")

    def add_keyfile_dialog(self):
        if self.vault.needs_keyfile():
            return
        if not self.dlg(messagebox.askyesno, "เพิ่มไฟล์กุญแจ",
                        "เพิ่มไฟล์กุญแจประจำเครื่อง (bestspace.key ข้างโปรแกรม) ให้ตู้นี้?\n\n"
                        "• หลังจากนี้ต้องมีทั้งรหัสผ่าน + ไฟล์กุญแจ จึงจะเปิดตู้ได้\n"
                        "• คนที่ได้ไปแค่โฟลเดอร์ .bestspace จะเดารหัสผ่านไม่ได้\n"
                        "• master key จะถูกเปลี่ยนใหม่ด้วย: สำเนาตู้ที่อาจหลุดไปก่อนหน้านี้ เปิดข้อมูลใหม่ไม่ได้"):
            return
        if self._lockout_blocked("เพิ่มไฟล์กุญแจ"):
            return
        pw = self.ask_password("ยืนยันรหัสผ่าน", "ใส่รหัสผ่านปัจจุบัน")
        if not pw or not self._guard():
            return

        def task(_p):
            try:
                return ("ok", self.vault.add_keyfile(pw))
            except WrongPassword:
                return ("wrong", None)

        def done(r):
            if r[0] == "wrong":
                self._wrong_in_session("เพิ่มไฟล์กุญแจ")
                return
            self.status_var.set("🔑 ตู้นี้ใช้ไฟล์กุญแจแล้ว")
            path = r[1] or self.vault.keyfile_path()
            self._prompt_key_backup(path, first=r[1] is not None)

        self.run_task(task, done, "กำลังเพิ่มไฟล์กุญแจ + เปลี่ยน master key…")

    # ---------------------------------------------------------- main screen (gallery)
    def show_main(self):
        self.clear()
        self.viewer_open = False
        self.sel = set()
        self.anchor = None
        self.items = []
        self.pos = {}
        self.thumb_tk = {}
        self.drawn = set()
        self.grid_geom = None
        self._layout_job = None
        self._vis_job = None
        self._last_w = 0

        self.main_frame = ttk.Frame(self.container)
        self.main_frame.pack(fill="both", expand=True)

        top = ttk.Frame(self.main_frame, style="Panel.TFrame")
        top.pack(fill="x")
        buttons = [
            ("＋ เพิ่มไฟล์", self.add_files, "Accent.TButton"),
            ("＋ นำเข้าโฟลเดอร์", self.add_folder, "TButton"),
            ("☁ แชร์แบบเข้ารหัส", self.share_encrypted, "TButton"),
            ("⇣ นำเข้า .bsx", self.import_share, "TButton"),
            ("⇡ ส่งออก (ถอดรหัส)", self.export_plain, "TButton"),
            ("🗑 ลบ", self.delete, "Danger.TButton"),
        ]
        self.action_buttons = []
        for text, cmd, st in buttons:
            b = ttk.Button(top, text=text, command=cmd, style=st)
            b.pack(side="left", padx=(8, 0), pady=8)
            self.action_buttons.append(b)
        lockb = ttk.Button(top, text="🔒 ล็อค", command=lambda: self.lock())
        lockb.pack(side="right", padx=8, pady=8)
        menub = ttk.Menubutton(top, text="⚙")
        menu = tk.Menu(menub, tearoff=0, bg=C["panel2"], fg=C["fg"])
        menu.add_command(label="สำรองทั้งตู้ (ยังเข้ารหัส) ไปยังโฟลเดอร์…", command=self.backup)
        menu.add_command(label="เปลี่ยนรหัสผ่านหลัก…", command=self.change_password)
        menu.add_separator()
        menu.add_command(label="🧹 ล้างแคชและร่องรอย…", command=self.clear_cache_dialog)
        menu.add_separator()
        if self.fake_session:
            pass                               # ตู้หลอก: ไม่มีเมนูไฟล์กุญแจ/ตู้หลอก
        elif self.vault.needs_keyfile():
            menu.add_command(label="🔑 สำรองไฟล์กุญแจ…", command=self.backup_keyfile)
        else:
            menu.add_command(label="🔑 เพิ่มไฟล์กุญแจให้ตู้นี้ (กันเดารหัสออฟไลน์)…", command=self.add_keyfile_dialog)
        if not self.fake_session:
            menu.add_command(label="🎭 ตู้หลอก…", command=self.fake_vault_menu)
        # ตู้หลอก: เปิดโฟลเดอร์ของตู้ที่เลือกไว้ (ไม่เผยที่เก็บตู้หลอก)
        menu.add_command(label="เปิดโฟลเดอร์ตู้ (.bestspace)",
                         command=lambda: open_with_system(self._sel_root if self.fake_session else self.vault.root))
        menu.add_separator()
        menu.add_command(label="📂 สลับไปตู้อื่น…", command=self.switch_vault)
        menub["menu"] = menu
        menub.pack(side="right", pady=8)
        self.action_buttons += [lockb, menub]

        # แถบกรอง / ค้นหา / ขนาดภาพย่อ
        bar = ttk.Frame(self.main_frame)
        bar.pack(fill="x", padx=10, pady=(10, 6))
        self.filter_var = tk.StringVar(value="all")
        self.filter_btns = {}
        for i, (key, label) in enumerate(KINDS):
            rb = ttk.Radiobutton(bar, text=label, value=key, variable=self.filter_var,
                                 style="Toolbutton", command=self.refresh_list)
            rb.pack(side="left", padx=(0 if i == 0 else 4, 0))
            self.filter_btns[key] = rb
        self.count_lbl = ttk.Label(bar, style="Muted.TLabel")
        self.count_lbl.pack(side="right")
        self.size_var = tk.DoubleVar(value=self.tile)
        ttk.Scale(bar, from_=100, to=300, variable=self.size_var, length=110,
                  command=self._on_size).pack(side="right", padx=(6, 14))
        ttk.Label(bar, text="⊞", style="Muted.TLabel").pack(side="right")
        self.sort_var = tk.StringVar(value=self.sort_mode)
        cb = ttk.Combobox(bar, textvariable=self.sort_var, values=SORTS, state="readonly", width=11)
        cb.bind("<<ComboboxSelected>>", self._on_sort)
        cb.pack(side="right", padx=(6, 14))
        self.search_var = tk.StringVar()
        se = ttk.Entry(bar, textvariable=self.search_var, width=22)
        se.pack(side="right", padx=(16, 0))
        ttk.Label(bar, text="🔍", style="Muted.TLabel").pack(side="right")

        # แถบตำแหน่งโฟลเดอร์ (breadcrumb) + ปุ่มโฟลเดอร์
        self.crumb = ttk.Frame(self.main_frame)
        self.crumb.pack(fill="x", padx=10, pady=(0, 6))
        self.crumb_path = ttk.Frame(self.crumb)
        self.crumb_path.pack(side="left")
        self._crumb_targets = {}
        mv = ttk.Button(self.crumb, text="⇢ ย้ายไปโฟลเดอร์…", command=self.move_dialog)
        mv.pack(side="right")
        nf = ttk.Button(self.crumb, text="＋ โฟลเดอร์ใหม่", command=self.new_folder)
        nf.pack(side="right", padx=(0, 6))
        nt = ttk.Button(self.crumb, text="📝 ข้อความใหม่", command=self.new_text)
        nt.pack(side="right", padx=(0, 6))
        self.action_buttons += [mv, nf, nt]

        body = ttk.Frame(self.main_frame)
        body.pack(fill="both", expand=True, padx=(10, 0), pady=(0, 4))
        self.canvas = tk.Canvas(body, bg=C["bg"], highlightthickness=0, yscrollincrement=40,
                                takefocus=1)
        self.vsb = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_yscroll)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        c = self.canvas
        c.bind("<Configure>", self._on_canvas_resize)
        self._press = None
        self._dragging = False
        self._defer = None
        c.bind("<Button-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_motion)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Control-Button-1>", lambda e: self.on_click(e, "toggle"))
        c.bind("<Shift-Button-1>", lambda e: self.on_click(e, "range"))
        c.bind("<Double-Button-1>", self.on_double)
        c.bind("<Button-3>", self.on_context)
        if sys.platform == "darwin":
            c.bind("<Command-Button-1>", lambda e: self.on_click(e, "toggle"))
            c.bind("<Button-2>", self.on_context)

        self.ctx = tk.Menu(self.root, tearoff=0, bg=C["panel2"], fg=C["fg"])
        self.ctx.add_command(label="เปิดดู", command=lambda: self.open_selected())
        self.ctx.add_command(label="เปิดด้วยแอปภายนอก (ชั่วคราว)", command=lambda: self.open_external())
        self.ctx.add_separator()
        self.ctx.add_command(label="✎ เปลี่ยนชื่อ", command=self.rename)
        self.ctx.add_command(label="⇢ ย้ายไปโฟลเดอร์…", command=self.move_dialog)
        self.ctx.add_command(label="📌 ปักหมุดไว้บนสุด", command=self.toggle_pin)
        self._ctx_pin = self.ctx.index("end")
        self.ctx.add_command(label="🖼 ตั้งเป็นภาพปกโฟลเดอร์นี้", command=self.set_folder_cover_to)
        self._ctx_cover = self.ctx.index("end")
        self.ctx.add_command(label="☁ แชร์แบบเข้ารหัส (.bsx)", command=self.share_encrypted)
        self.ctx.add_command(label="⇡ ส่งออก (ถอดรหัส)", command=self.export_plain)
        self.ctx.add_command(label="☑ เลือกทั้งหมด", command=self.select_all)
        self.ctx.add_separator()
        self.ctx.add_command(label="🗑 ลบ", command=self.delete)
        self.ctx_bg = tk.Menu(self.root, tearoff=0, bg=C["panel2"], fg=C["fg"])
        self.ctx_bg.add_command(label="＋ โฟลเดอร์ใหม่", command=self.new_folder)
        self.ctx_bg.add_command(label="＋ เพิ่มไฟล์ที่นี่", command=self.add_files)
        self.ctx_bg.add_command(label="📝 ไฟล์ข้อความใหม่ที่นี่", command=self.new_text)
        self.ctx_bg.add_command(label="⬆ ขึ้นไปโฟลเดอร์บน", command=self.go_up)
        self.ctx_bg.add_command(label="☑ เลือกทั้งหมด", command=self.select_all)

        self.search_var.trace_add("write", lambda *_: self.refresh_list())
        self.refresh_list()
        c.focus_set()

    # ---- data
    def refresh_list(self):
        if not self.vault.is_unlocked or self.canvas is None:
            return
        try:
            v = self.vault
            ents, dirs = v.entries(), v.folders()
            if self.cur_folder is not None and self.cur_folder not in dirs:
                self.cur_folder = None
            q = self.search_var.get().strip().lower()
            flt = self.filter_var.get()
            # สถิติโฟลเดอร์: จำนวนไฟล์ (รวมโฟลเดอร์ย่อย) + ภาพปก = รูป/วิดีโอล่าสุดข้างใน
            info = {d: {"n": 0, "cover": None, "t": -1.0} for d in dirs}
            for fid, e in ents.items():
                media = file_kind(e) in ("image", "video") and fid not in self.thumb_failed
                for d in v.folder_chain(v.parent_of(fid)):
                    i = info[d]
                    i["n"] += 1
                    if media and e["added"] > i["t"]:
                        i["cover"], i["t"] = fid, e["added"]
            for d, f in dirs.items():          # ภาพปกที่ผู้ใช้เลือกไว้ (ตั้งจากเครื่องไหนก็ได้) – ต้องยังอยู่ในโฟลเดอร์นี้
                c = f.get("cover")
                if (c in ents and file_kind(ents[c]) in ("image", "video") and c not in self.thumb_failed
                        and d in v.folder_chain(v.parent_of(c))):
                    info[d]["cover"] = c
            self.dir_info = info
            if q:      # ค้นหาทั้งตู้
                dir_items = [d for d in dirs if q in dirs[d]["name"].lower()]
                pool = [f for f, e in ents.items() if q in e["name"].lower()]
            else:
                dir_items = [d for d in dirs if v.parent_of(d) == self.cur_folder]
                pool = [f for f in ents if v.parent_of(f) == self.cur_folder]
            counts = {k: 0 for k, _ in KINDS}
            files = []
            for fid in pool:
                k = file_kind(ents[fid])
                counts["all"] += 1
                counts[k] += 1
                if flt in ("all", k):
                    files.append(fid)
            mode = self.sort_mode
            if mode == SORTS[1]:
                files.sort(key=lambda f: ents[f]["added"])
                dir_items.sort(key=lambda d: dirs[d]["created"])
            elif mode == SORTS[0]:
                files.sort(key=lambda f: -ents[f]["added"])
                dir_items.sort(key=lambda d: dirs[d]["name"].lower())
            else:
                if mode == SORTS[2]:
                    files.sort(key=lambda f: ents[f]["name"].lower())
                else:
                    files.sort(key=lambda f: -ents[f]["size"])
                dir_items.sort(key=lambda d: dirs[d]["name"].lower())
            dir_items.sort(key=lambda d: not dirs[d].get("pinned"))   # ปักหมุดอยู่บนสุด (ลำดับที่เหลือคงเดิม)
            for key, label in KINDS:
                self.filter_btns[key].config(text=f"{label}  {counts[key]}")
            items = dir_items + files
            self.items = items
            self.pos = {f: i for i, f in enumerate(items)}
            self.sel &= set(items)
            self.cover_of = {}
            for d in dir_items:
                cv = info[d]["cover"]
                if cv:
                    self.cover_of.setdefault(cv, []).append(d)
            total = sum(e["size"] for e in ents.values())
            self.count_lbl.config(text=f"{len(ents)} ไฟล์ • {len(dirs)} โฟลเดอร์ • {human_size(total)}")
            self._build_crumbs(q)
            self._layout()
            self._start_thumbs()
            self._update_sel_status()
        except tk.TclError:
            pass

    def _build_crumbs(self, q):
        for w in self.crumb_path.winfo_children():
            w.destroy()
        self._crumb_targets = {}
        if q:
            ttk.Label(self.crumb_path, text=f"🔍 ผลการค้นหาทั้งตู้: “{q}”",
                      style="Muted.TLabel").pack(side="left", padx=4)
            return
        dirs = self.vault.folders()
        chain = [None] + self.vault.folder_chain(self.cur_folder)
        if self.cur_folder is not None:
            ub = ttk.Button(self.crumb_path, text="⬆", width=3, style="Crumb.TButton", command=self.go_up)
            ub.pack(side="left", padx=(0, 4))
            self._crumb_targets[str(ub)] = self.vault.parent_of(self.cur_folder)
        for i, d in enumerate(chain):
            if i:
                ttk.Label(self.crumb_path, text="›", style="Muted.TLabel").pack(side="left")
            last = i == len(chain) - 1
            b = ttk.Button(self.crumb_path, text="🏠 ตู้ของฉัน" if d is None else dirs[d]["name"],
                           style="CrumbCur.TButton" if last else "Crumb.TButton",
                           command=lambda d=d: self.enter_folder(d))
            b.pack(side="left")
            self._crumb_targets[str(b)] = d      # ลากไฟล์มาวางบน breadcrumb = ย้ายขึ้นไป

    # ---- folders
    def _item_name(self, x):
        return self.vault.folders()[x]["name"] if is_dir(x) else self.vault.entries()[x]["name"]

    def _location(self, fid):
        names = [self.vault.folders()[d]["name"] for d in self.vault.folder_chain(self.vault.parent_of(fid))]
        return " / ".join(["ตู้ของฉัน"] + names)

    def enter_folder(self, d):
        if not self.vault.is_unlocked or self.canvas is None:
            return
        self.cur_folder = d if (d is None or d in self.vault.folders()) else None
        self.sel.clear()
        self.anchor = None
        self.canvas.yview_moveto(0)
        if self.search_var.get():
            self.search_var.set("")          # trace → refresh_list
        else:
            self.refresh_list()
        self.canvas.focus_set()

    def go_up(self):
        if self.cur_folder is None:
            return
        prev = self.cur_folder
        self.enter_folder(self.vault.parent_of(prev))
        if prev in self.pos:
            self.sel, self.anchor = {prev}, prev
            self._paint_sel()
            self.root.after(60, lambda: prev in self.pos and self._scroll_to(self.pos[prev]))

    def new_text(self):
        """สร้างไฟล์ข้อความใหม่ในตู้ (เข้ารหัสตั้งแต่แรก ไม่มีไฟล์ .txt ธรรมดาลงดิสก์) แล้วเปิดแก้ไขทันที"""
        if not self._guard():
            return
        default = "บันทึก " + time.strftime("%Y-%m-%d %H%M") + ".txt"   # Windows: strftime ห้ามมีตัวอักษรไทย
        name = self.dlg(simpledialog.askstring, "ไฟล์ข้อความใหม่",
                        "ชื่อไฟล์ (ชื่อถูกเข้ารหัสในตู้ ไม่มีใครเห็นจากภายนอก)", initialvalue=default)
        if not name or not name.strip() or not self._guard():
            return
        name = clean_name(name.strip())
        if Path(name).suffix.lower() not in TEXT_EXT:
            name += ".txt"
        folder = self.cur_folder if not self.search_var.get().strip() else None
        try:
            fid = self.vault.add_bytes(b"", name, folder)
        except VaultError as ex:
            self.dlg(messagebox.showerror, APP, str(ex))
            return
        if self.search_var.get():
            self.search_var.set("")
        self.refresh_list()
        self._t_focus_new = fid
        self.open_viewer(fid)

    def new_folder(self):
        if not self.vault.is_unlocked:
            return
        name = self.dlg(simpledialog.askstring, "โฟลเดอร์ใหม่",
                        "ชื่อโฟลเดอร์ (ชื่อถูกเข้ารหัสในตู้ ไม่มีใครเห็นจากภายนอก)")
        if not name or not name.strip() or not self._guard():
            return
        parent = self.cur_folder if not self.search_var.get().strip() else None
        try:
            d = self.vault.create_folder(name, parent)
        except VaultError as ex:
            self.dlg(messagebox.showerror, APP, str(ex))
            return
        if self.search_var.get():
            self.search_var.set("")
        self.refresh_list()
        if d in self.pos:
            self.sel, self.anchor = {d}, d
            self._paint_sel()
            self._scroll_to(self.pos[d])

    def move_selected(self, dest):
        sel = self.selected()
        files = [x for x in sel if not is_dir(x)]
        dirs = [x for x in sel if is_dir(x)]
        if not sel or not self._guard():
            return
        try:
            self.vault.move(files, dirs, dest)
        except VaultError as ex:
            self.dlg(messagebox.showerror, APP, str(ex))
            return
        name = "ตู้ของฉัน" if dest is None else self.vault.folders()[dest]["name"]
        self.sel.clear()
        self.refresh_list()
        self.status_var.set(f"✓ ย้าย {len(sel)} รายการไปที่ “{name}” แล้ว")

    def move_dialog(self):
        sel = self.selected()
        if not sel:
            self.dlg(messagebox.showinfo, APP, "เลือกไฟล์หรือโฟลเดอร์ที่จะย้ายก่อน")
            return
        excl = set()
        for x in sel:
            if is_dir(x):
                excl.update(self.vault.subfolders(x))
        top = tk.Toplevel(self.root)
        top.title("ย้ายไปโฟลเดอร์")
        top.configure(bg=C["bg"])
        top.transient(self.root)
        top.geometry("440x480")
        ttk.Label(top, text=f"ย้าย {len(sel)} รายการไปที่…").pack(anchor="w", padx=14, pady=(12, 6))
        box = ttk.Frame(top, style="Panel.TFrame")
        box.pack(fill="both", expand=True, padx=14)
        tv = ttk.Treeview(box, show="tree", selectmode="browse")
        sb = ttk.Scrollbar(box, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tv.pack(side="left", fill="both", expand=True)
        ROOT = "__root__"
        result = {}

        def fill(select=None):
            tv.delete(*tv.get_children())
            tv.insert("", "end", iid=ROOT, text="🏠 ตู้ของฉัน", open=True)
            dirs = self.vault.folders()
            kids = {}
            for d in dirs:
                if d not in excl:
                    kids.setdefault(self.vault.parent_of(d), []).append(d)

            def add(parent_iid, pid):
                for d in sorted(kids.get(pid, []), key=lambda k: dirs[k]["name"].lower()):
                    tv.insert(parent_iid, "end", iid=d, text="📁  " + dirs[d]["name"], open=True)
                    add(d, d)
            add(ROOT, None)
            target = select or (self.cur_folder if self.cur_folder and self.cur_folder not in excl else ROOT)
            if not tv.exists(target):
                target = ROOT
            tv.selection_set(target)
            tv.see(target)

        def new():
            cur = tv.selection()
            parent = None if not cur or cur[0] == ROOT else cur[0]
            name = simpledialog.askstring("โฟลเดอร์ใหม่", "ชื่อโฟลเดอร์", parent=top)
            if name and name.strip():
                try:
                    fill(self.vault.create_folder(name, parent))
                except VaultError as ex:
                    messagebox.showerror(APP, str(ex), parent=top)

        def ok(_e=None):
            cur = tv.selection()
            if cur:
                result["dest"] = None if cur[0] == ROOT else cur[0]
                top.destroy()

        fill()
        row = ttk.Frame(top)
        row.pack(fill="x", padx=14, pady=12)
        ttk.Button(row, text="＋ โฟลเดอร์ใหม่", command=new).pack(side="left")
        ttk.Button(row, text="ยกเลิก", command=top.destroy).pack(side="right")
        ttk.Button(row, text="ย้ายมาที่นี่", style="Accent.TButton", command=ok).pack(side="right", padx=6)
        tv.bind("<Double-1>", ok)
        tv.bind("<Return>", ok)
        top.bind("<Escape>", lambda _e: top.destroy())
        self._begin_dialog()
        try:
            top.wait_visibility()
            top.grab_set()
            tv.focus_set()
            self.root.wait_window(top)
        except tk.TclError:
            pass
        finally:
            locked = self._end_dialog()
        if locked:
            return
        if "dest" in result:
            self.move_selected(result["dest"])
        else:
            self.refresh_list()          # อาจมีโฟลเดอร์ใหม่ที่สร้างในหน้าต่างนี้

    def _expand(self, sel):
        """→ [(file_id, [ชื่อโฟลเดอร์สัมพัทธ์])] รวมไฟล์ทั้งหมดในโฟลเดอร์ที่เลือก"""
        out, seen = [], set()
        for x in sel:
            pairs = self.vault.walk(x) if is_dir(x) else [(x, [])]
            for fid, path in pairs:
                if fid not in seen:
                    seen.add(fid)
                    out.append((fid, path))
        return out

    def selected(self):
        return [f for f in self.items if f in self.sel] if self.vault.is_unlocked else []

    # ---- layout / drawing
    def _on_sort(self, _e=None):
        self.sort_mode = self.sort_var.get()
        self.refresh_list()
        self.canvas.focus_set()

    def _on_size(self, _v=None):
        s = int(self.size_var.get())
        if s != self.tile:
            self.tile = s
            self._schedule_layout()

    def _on_canvas_resize(self, e):
        if e.width != self._last_w:
            self._last_w = e.width
            self._schedule_layout()
        else:
            self._schedule_visible()

    def _schedule_layout(self):
        if self._layout_job:
            self.root.after_cancel(self._layout_job)
        self._layout_job = self.root.after(70, self._layout)

    def _schedule_visible(self):
        if not self._vis_job:
            self._vis_job = self.root.after(30, self._update_visible)

    def _on_yscroll(self, first, last):
        self.vsb.set(first, last)
        self._schedule_visible()

    def _tile_xy(self, i):
        cols, cw, ch, ox, gap = self.grid_geom
        r, col = divmod(i, cols)
        return ox + col * cw, gap + r * ch

    def _fit_name(self, name, width):
        key = (name, width)
        if key in self._name_cache:
            return self._name_cache[key]
        f = self.small_font
        out = name
        if f.measure(name) > width:
            lo, hi = 0, len(name)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if f.measure(name[:mid] + "…") <= width:
                    lo = mid
                else:
                    hi = mid - 1
            out = name[:lo] + "…"
        self._name_cache[key] = out
        return out

    def _layout(self):
        self._layout_job = None
        if not self.vault.is_unlocked or self.canvas is None:
            return
        c = self.canvas
        c.delete("all")
        self.drawn = set()
        self.thumb_tk = {}
        W = c.winfo_width()
        if W < 50:
            W = 1000
        S, gap = self.tile, 12
        cw, ch = S + gap, S + 34
        cols = max(1, (W - gap) // cw)
        ox = gap + ((W - gap) - cols * cw) // 2
        self.grid_geom = (cols, cw, ch, ox, gap)
        if not self.items:
            if self.search_var.get().strip():
                msg = "ไม่พบไฟล์หรือโฟลเดอร์ที่ค้นหา"
            elif not self.vault.entries() and not self.vault.folders():
                msg = "ตู้ยังว่างอยู่\n\nกด ＋ เพิ่มไฟล์ เพื่อเข้ารหัสไฟล์แรก\nหรือ ＋ โฟลเดอร์ใหม่ เพื่อแยกหมวดหมู่"
            elif self.filter_var.get() != "all":
                msg = "ไม่มีไฟล์ประเภทนี้ในโฟลเดอร์นี้"
            else:
                msg = ("โฟลเดอร์นี้ว่าง\n\nกด ＋ เพิ่มไฟล์ เพื่อเข้ารหัสไฟล์เข้าโฟลเดอร์นี้\n"
                       "หรือลากไฟล์ไปวางบนโฟลเดอร์ในหน้าก่อนหน้า")
            c.create_text(W // 2, 140, text=msg, fill=C["muted"], justify="center",
                          font=(self.font_family, 13))
        for i, fid in enumerate(self.items):
            x, y = self._tile_xy(i)
            c.create_rectangle(x, y, x + S, y + S, fill=C["panel2"], outline="",
                               tags=("tilebg", f"b_{fid}"))
            c.create_text(x + S / 2, y + S + 7, anchor="n", fill=C["fg"], font=self.small_font,
                          text=self._fit_name(self._item_name(fid), S - 4))
            st = "normal" if fid in self.sel else "hidden"
            tags = ("sel", f"s_{fid}")
            c.create_rectangle(x - 3, y - 3, x + S + 3, y + S + 3, outline=C["accent"], width=3,
                               state=st, tags=tags)
            c.create_oval(x + S - 30, y + 6, x + S - 6, y + 30, fill=C["accent"], outline="white",
                          width=2, state=st, tags=tags)
            c.create_line(x + S - 24, y + 18, x + S - 20, y + 23, x + S - 12, y + 13,
                          fill="white", width=2.5, capstyle="round", joinstyle="round",
                          state=st, tags=tags)
        rows = -(-len(self.items) // cols)
        c.configure(scrollregion=(0, 0, W, max(gap + rows * ch + gap, c.winfo_height())))
        self._update_visible()

    def _update_visible(self):
        """สร้างภาพย่อเฉพาะแถวที่มองเห็น ประหยัดหน่วยความจำเมื่อมีไฟล์เยอะ"""
        self._vis_job = None
        if not self.grid_geom or not self.vault.is_unlocked or self.canvas is None:
            return
        c = self.canvas
        cols, cw, ch, ox, gap = self.grid_geom
        top = c.canvasy(0)
        bot = top + max(c.winfo_height(), 400)
        r0 = max(0, int((top - gap) // ch) - 2)
        r1 = int((bot - gap) // ch) + 2
        want = set(self.items[r0 * cols:(r1 + 1) * cols])
        for fid in self.drawn - want:
            c.delete(f"c_{fid}")
            ph = self.thumb_tk.pop(fid, None)
            if ph is not None:
                blank_photo(ph)
        for fid in want - self.drawn:
            self._draw_content(fid)
        self.drawn = want
        c.tag_raise("sel")

    def _draw_content(self, fid):
        if is_dir(fid):
            return self._draw_dir(fid)
        e = self.vault.entries().get(fid)
        i = self.pos.get(fid)
        if e is None or i is None:
            return
        c, S = self.canvas, self.tile
        x, y = self._tile_xy(i)
        tags = ("content", f"c_{fid}")
        data = self.thumb_cache.get(fid)
        if data and PIL_OK:
            try:
                src = Image.open(io.BytesIO(data), formats=("JPEG",))
                info = src.info.get("comment", b"")
                img = ImageOps.fit(src, (S, S), Image.LANCZOS)
                ph = ImageTk.PhotoImage(img)
                scrub_pil(src)
                scrub_pil(img)
                self.thumb_tk[fid] = ph
                c.create_image(x, y, image=ph, anchor="nw", tags=tags)
                if file_kind(e) == "video":
                    self._draw_video_badge(x, y, S, info, tags)
                return
            except Exception:
                pass
        if is_text(e) and self._draw_text_preview(fid, e, x, y, S, tags):
            return
        c.create_text(x + S / 2, y + S / 2 - S * 0.06, text=file_icon(e), fill=C["muted"],
                      font=(self.font_family, max(20, S // 4)), tags=tags)
        ext = Path(e["name"]).suffix.upper().lstrip(".")[:6] or "FILE"
        c.create_text(x + S / 2, y + S * 0.74, text=ext, fill=C["muted"], tags=tags,
                      font=(self.font_family, 10, "bold"))
        if file_kind(e) == "video":
            c.create_text(x + 10, y + S - 10, anchor="sw", text=human_size(e["size"]),
                          fill=C["muted"], font=self.small_font, tags=tags)

    def _draw_text_preview(self, fid, e, x, y, S, tags) -> bool:
        """ไฟล์ข้อความ: แสดงข้อความต้นไฟล์เท่าที่ช่องพอใส่ (ถอดรหัสแค่ 1 KB แรกในหน่วยความจำ ล้างตอนล็อค)"""
        cache = self.__dict__.setdefault("snippet_cache", {})
        snip = cache.get(fid)
        if snip is None:
            try:
                snip = text_snippet(self.vault, fid)
            except Exception:  # noqa: BLE001
                snip = ""
            cache[fid] = snip
        if not snip.strip():
            return False
        c, pad = self.canvas, 6
        font = self.__dict__.get("tiny_font") or tkfont.Font(family=self.font_family, size=8)
        self.tiny_font = font
        item = c.create_text(x + pad, y + pad, anchor="nw", width=S - 2 * pad, text=snip, fill=C["fg"],
                             font=font, tags=tags)
        bottom = y + S - pad
        bb = c.bbox(item)
        if bb and bb[3] > bottom:             # ตัดข้อความให้พอดีช่อง
            lo, hi = 0, len(snip)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                c.itemconfigure(item, text=snip[:mid])
                b = c.bbox(item)
                if b and b[3] <= bottom:
                    lo = mid
                else:
                    hi = mid - 1
            c.itemconfigure(item, text=snip[:lo])
        ext = Path(e["name"]).suffix.upper().lstrip(".")[:6]
        if ext:
            t = c.create_text(x + S - 6, y + S - 5, anchor="se", text=ext, fill="white",
                              font=(self.font_family, 8, "bold"), tags=tags)
            b = c.bbox(t)
            if b:
                r = c.create_rectangle(b[0] - 3, b[1] - 1, b[2] + 3, b[3] + 1, fill="#000000",
                                       stipple="gray75", outline="", tags=tags)
                c.tag_lower(r, t)
        return True

    def _folder_glyph(self, x, y, w, tags):
        c, h, tab = self.canvas, w * 0.78, w * 0.42
        c.create_polygon(x, y, x + tab * 0.8, y, x + tab, y + h * 0.14, x + w, y + h * 0.14,
                         x + w, y + h, x, y + h, fill="#d39b2a", outline="", tags=tags)
        c.create_polygon(x, y + h * 0.28, x + w, y + h * 0.28, x + w, y + h, x, y + h,
                         fill="#f2c14e", outline="", tags=tags)

    def _draw_dir(self, d):
        i = self.pos.get(d)
        if i is None or d not in self.vault.folders():
            return
        c, S = self.canvas, self.tile
        x, y = self._tile_xy(i)
        tags = ("content", f"c_{d}")
        info = self.dir_info.get(d, {})
        n = info.get("n", 0)
        data = self.thumb_cache.get(info.get("cover")) if info.get("cover") else None
        if data and PIL_OK:
            try:
                src = Image.open(io.BytesIO(data), formats=("JPEG",))
                fit = ImageOps.fit(src, (S, S), Image.LANCZOS)
                img = ImageEnhance.Brightness(fit).enhance(0.85)
                ph = ImageTk.PhotoImage(img)
                for x_ in (src, fit, img):
                    scrub_pil(x_)
                self.thumb_tk[d] = ph
                c.create_image(x, y, image=ph, anchor="nw", tags=tags)
                c.create_rectangle(x, y + S - 32, x + S, y + S, fill="#101218", outline="", tags=tags)
                self._folder_glyph(x + 9, y + S - 26, 24, tags)
                c.create_text(x + 42, y + S - 16, anchor="w", text=f"{n} ไฟล์", fill="white",
                              font=self.small_font, tags=tags)
                self._pin_badge(d, x, y, tags)
                return
            except Exception:  # noqa: BLE001
                pass
        g = S * 0.44
        self._folder_glyph(x + S / 2 - g / 2, y + S / 2 - g * 0.5, g, tags)
        c.create_text(x + S / 2, y + S * 0.8, text=f"{n} ไฟล์" if n else "ว่าง",
                      fill=C["muted"], font=self.small_font, tags=tags)
        self._pin_badge(d, x, y, tags)

    def _pin_badge(self, d, x, y, tags):
        if self.vault.folders().get(d, {}).get("pinned"):
            self.canvas.create_text(x + 6, y + 4, anchor="nw", text="📌", font=self.small_font, tags=tags)

    def _draw_video_badge(self, x, y, S, info, tags):
        c = self.canvas
        cx, cy, r = x + S / 2, y + S / 2, max(16, S // 7)
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#101218", outline="white",
                      width=2, tags=tags)
        t = r * 0.45
        c.create_polygon(cx - t * 0.7, cy - t, cx - t * 0.7, cy + t, cx + t, cy,
                         fill="white", outline="", tags=tags)
        if isinstance(info, bytes):
            info = info.decode("ascii", "ignore")
        if "dur" in thumb_fields(info):
            label = fmt_duration(thumb_fields(info)["dur"])
            tw = self.small_font.measure(label) + 10
            c.create_rectangle(x + S - tw - 6, y + S - 24, x + S - 6, y + S - 6,
                               fill="#101218", outline="", tags=tags)
            c.create_text(x + S - 11, y + S - 15, text=label, anchor="e", fill="white",
                          font=self.small_font, tags=tags)

    # ---- selection
    def _paint_sel(self):
        c = self.canvas
        for fid in self.items:
            c.itemconfigure(f"s_{fid}", state="normal" if fid in self.sel else "hidden")
        self._update_sel_status()

    def _update_sel_status(self):
        if self.busy or not self.vault.is_unlocked:
            return
        sel = self.selected()
        ents = self.vault.entries()
        dsel = [x for x in sel if is_dir(x)]
        fsel = [x for x in sel if not is_dir(x)]
        if len(sel) == 1 and dsel:
            d = dsel[0]
            self.status_var.set(f"📁 {self.vault.folders()[d]['name']}  •  {self.dir_info.get(d, {}).get('n', 0)} ไฟล์"
                                "   (ดับเบิลคลิกเพื่อเปิด • ลากไฟล์มาวางเพื่อย้ายเข้า)")
        elif len(sel) == 1:
            e = ents[fsel[0]]
            loc = f"  •  📁 {self._location(fsel[0])}" if self.search_var.get().strip() else ""
            self.status_var.set(f"{e['name']}  •  {human_size(e['size'])}  •  "
                                + time.strftime("%d/%m/%Y %H:%M", time.localtime(e["added"]))
                                + loc + "   (ดับเบิลคลิกเพื่อเปิด • ลากไปวางบนโฟลเดอร์เพื่อย้าย)")
        elif sel:
            parts = []
            if dsel:
                parts.append(f"{len(dsel)} โฟลเดอร์")
            if fsel:
                parts.append(f"{len(fsel)} ไฟล์ ({human_size(sum(ents[f]['size'] for f in fsel))})")
            self.status_var.set("เลือก " + " + ".join(parts) + "   • ลากไปวางบนโฟลเดอร์เพื่อย้าย")
        else:
            up = "  •  Backspace ขึ้นโฟลเดอร์บน" if self.cur_folder is not None else ""
            self.status_var.set("ปลดล็อคแล้ว – ปิด/ย่อแอป หรือไม่ใช้งาน "
                                f"{IDLE_LOCK_SEC // 60} นาที จะล็อคทันที  •  Ctrl+คลิก เลือกหลายไฟล์{up}")

    def _hit(self, e):
        if not self.grid_geom:
            return None
        x, y = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        cols, cw, ch, ox, gap = self.grid_geom
        col, row = int((x - ox) // cw), int((y - gap) // ch)
        if not (0 <= col < cols) or row < 0:
            return None
        if x - ox - col * cw > self.tile or y - gap - row * ch > self.tile + 28:
            return None
        i = row * cols + col
        return self.items[i] if i < len(self.items) else None

    def on_press(self, e):
        self.canvas.focus_set()
        hit = self._hit(e)
        self._press, self._dragging, self._defer = (e.x, e.y, hit), False, None
        if hit is not None and hit in self.sel and len(self.sel) > 1:
            self._defer = hit           # อาจกำลังจะลากหลายไฟล์ ยังไม่ล้างการเลือก
            return
        self.on_click(e, "one")

    def on_motion(self, e):
        if not self._press or self._press[2] is None:
            return
        x0, y0, hit = self._press
        c = self.canvas
        if not self._dragging:
            if abs(e.x - x0) + abs(e.y - y0) < 10 or hit not in self.sel:
                return
            self._dragging = True
        c.delete("drag")
        c.delete("droptarget")
        cx, cy = c.canvasx(e.x), c.canvasy(e.y)
        label = f"ย้าย {len(self.sel)} รายการ"
        tw = self.small_font.measure(label) + 20
        c.create_rectangle(cx + 14, cy + 8, cx + 14 + tw, cy + 34, fill=C["accent"], outline="",
                           tags="drag")
        c.create_text(cx + 24, cy + 21, anchor="w", text=label, fill="white", font=self.small_font,
                      tags="drag")
        target = self._hit(e)
        if is_dir(target) and target not in self.sel:
            tx, ty = self._tile_xy(self.pos[target])
            S = self.tile
            c.create_rectangle(tx - 4, ty - 4, tx + S + 4, ty + S + 4, outline="#f2c14e", width=4,
                               tags="droptarget")
        if e.y < 24:
            c.yview_scroll(-1, "units")
        elif e.y > c.winfo_height() - 24:
            c.yview_scroll(1, "units")

    def on_release(self, e):
        press, self._press = self._press, None
        defer, self._defer = self._defer, None
        if self.canvas is None:
            return
        self.canvas.delete("drag")
        self.canvas.delete("droptarget")
        if self._dragging:
            self._dragging = False
            target = self._hit(e)
            if is_dir(target) and target not in self.sel:
                self.move_selected(target)
                return
            try:
                w = self.root.winfo_containing(e.x_root, e.y_root)
            except (tk.TclError, KeyError):
                w = None
            if w is not None and str(w) in self._crumb_targets:
                dest = self._crumb_targets[str(w)]
                if dest != self.cur_folder:
                    self.move_selected(dest)
            return
        if defer is not None and press is not None:
            self.sel, self.anchor = {defer}, defer
            self._paint_sel()

    def on_click(self, e, mode="one"):
        self.canvas.focus_set()
        fid = self._hit(e)
        if fid is None:
            if mode == "one" and self.sel:
                self.sel.clear()
                self._paint_sel()
            return
        if mode == "toggle":
            self.sel ^= {fid}
            self.anchor = fid
        elif mode == "range" and self.anchor in self.pos:
            a, b = sorted((self.pos[self.anchor], self.pos[fid]))
            self.sel = set(self.items[a:b + 1])
        else:
            self.sel = {fid}
            self.anchor = fid
        self._paint_sel()

    def on_double(self, e):
        fid = self._hit(e)
        if is_dir(fid):
            self.enter_folder(fid)
        elif fid:
            self.open_viewer(fid)

    def on_context(self, e):
        fid = self._hit(e)
        if fid is None:
            if self.sel:
                self.sel.clear()
                self._paint_sel()
            self._begin_dialog()
            try:
                self.ctx_bg.entryconfigure(2, state="normal" if self.cur_folder is not None else "disabled")
                self.ctx_bg.tk_popup(e.x_root, e.y_root)
            finally:
                self.ctx_bg.grab_release()
                self._end_dialog()
            return
        if fid not in self.sel:
            self.sel = {fid}
            self.anchor = fid
            self._paint_sel()
        dsel = [x for x in self.sel if is_dir(x)]
        pinned = bool(dsel) and all(self.vault.folders().get(d, {}).get("pinned") for d in dsel)
        one = next(iter(self.sel)) if len(self.sel) == 1 else None
        can_cover = (one is not None and not is_dir(one) and self.cur_folder is not None
                     and not self.search_var.get().strip()
                     and file_kind(self.vault.entries()[one]) in ("image", "video"))
        self.ctx.entryconfigure(self._ctx_cover, state="normal" if can_cover else "disabled")
        self.ctx.entryconfigure(self._ctx_pin, state="normal" if dsel and len(dsel) == len(self.sel) else "disabled",
                                label="📌 เลิกปักหมุด" if pinned else "📌 ปักหมุดไว้บนสุด")
        self._begin_dialog()
        try:
            self.ctx.tk_popup(e.x_root, e.y_root)
        finally:
            self.ctx.grab_release()
            self._end_dialog()

    def select_all(self):
        self.sel = set(self.items)
        self._paint_sel()

    def open_selected(self):
        sel = self.selected()
        if sel:
            x = self.anchor if self.anchor in sel else sel[0]
            if is_dir(x):
                self.enter_folder(x)
            else:
                self.open_viewer(x)

    def _scroll_to(self, i):
        c = self.canvas
        _x, y = self._tile_xy(i)
        ch = self.grid_geom[2]
        total = float(c.cget("scrollregion").split()[3] or 1)
        top, h = c.canvasy(0), c.winfo_height()
        if y < top:
            c.yview_moveto(max(0, y - 12) / total)
        elif y + ch > top + h:
            c.yview_moveto((y + ch - h + 12) / total)

    # ---- keyboard / mouse wheel
    def on_key(self, e):
        if (e.keysym == "Escape" and not self.vault.is_unlocked and not self.notes_mode
                and not self.busy and not self.in_dialog):
            self.back_to_notes(False)              # Esc ในหน้าใส่รหัสตู้/สร้างตู้ = กลับหน้าโน้ต
            return
        if not self.vault.is_unlocked or self.canvas is None:
            return
        k = e.keysym
        fw = self.root.focus_get()
        if isinstance(fw, (tk.Entry, ttk.Entry, tk.Text)) and k != "Escape":
            return
        if self.viewer_open:
            pl = self.player
            if k in ("plus", "equal", "KP_Add"):
                self.zoom_by(1.25)
            elif k in ("minus", "KP_Subtract"):
                self.zoom_by(1 / 1.25)
            elif k in ("0", "KP_0"):
                self.zoom_reset()
            elif k == "Escape" and self.zoom > 1:
                self.zoom_reset()
            elif k == "Escape":
                if self.fullscreen:
                    self._set_fullscreen(False)
                else:
                    self.close_viewer()
            elif k in ("f", "F", "F11"):
                self._set_fullscreen(not self.fullscreen)
            elif k == "Prior":
                self.viewer_step(-1)
            elif k == "Next":
                self.viewer_step(1)
            elif k == "Delete":
                self.delete()
            elif pl is None and k == "space" and getattr(self, "_poster_fid", None):
                self._poster_play()
            elif pl is not None:
                if k == "space":
                    self.player_toggle()
                elif k in ("Left", "Right"):
                    self.player_seek_rel(-5 if k == "Left" else 5)
                elif k in ("Up", "Down"):
                    self.player_volume(0.1 if k == "Up" else -0.1)
                elif k in ("m", "M"):
                    self.player_mute()
            elif self.zoom > 1 and k in ("Left", "Right", "Up", "Down"):
                self.zoom_pan_key(k)
            elif k in ("Left", "Up"):
                self.viewer_step(-1)
            elif k in ("Right", "Down", "space"):
                self.viewer_step(1)
            return "break"
        if k in ("Left", "Right", "Up", "Down") and self.items:
            cols = self.grid_geom[0]
            cur = self.pos.get(self.anchor, -1)
            d = {"Left": -1, "Right": 1, "Up": -cols, "Down": cols}[k]
            n = 0 if cur < 0 else min(max(cur + d, 0), len(self.items) - 1)
            self.sel, self.anchor = {self.items[n]}, self.items[n]
            self._paint_sel()
            self._scroll_to(n)
        elif k == "Return":
            self.open_selected()
        elif k == "BackSpace":
            self.go_up()
        elif k == "Delete":
            self.delete()
        elif k == "Escape" and self.sel:
            self.sel.clear()
            self._paint_sel()
        elif k in ("a", "A"):
            self.select_all()
        else:
            return
        return "break"

    def on_wheel(self, e):
        if self.notes_wheel(e):
            return
        c = self.canvas
        if self.viewer_open and self.vault.is_unlocked:
            self._viewer_wheel(e)
            return
        if c is None or not self.vault.is_unlocked:
            return
        try:
            if self.root.winfo_containing(e.x_root, e.y_root) is not c:
                return
        except (tk.TclError, KeyError):
            return
        if e.num == 4:
            n = -1
        elif e.num == 5:
            n = 1
        elif sys.platform == "darwin":
            n = -e.delta
        else:
            n = -int(e.delta / 120) or (-1 if e.delta > 0 else 1)
        c.yview_scroll(n, "units")

    # ---- thumbnails (สร้างใน thread แยก, เก็บเข้ารหัสในตู้, แคชใน RAM เท่านั้น)
    def _start_thumbs(self):
        if not PIL_OK or not self.vault.is_unlocked:
            return
        ents = self.vault.entries()
        cand = [f for f in self.items if not is_dir(f)]
        cand += [self.dir_info[d]["cover"] for d in self.items
                 if is_dir(d) and self.dir_info.get(d, {}).get("cover")]     # ภาพปกโฟลเดอร์
        todo = [f for f in dict.fromkeys(cand)
                if f in ents and f not in self.thumb_cache and f not in self.thumb_failed
                and (file_kind(ents[f]) == "image" or (AV_OK and file_kind(ents[f]) == "video"))]
        self.thumb_gen += 1
        if not todo:
            return
        gen, vault, q = self.thumb_gen, self.vault, queue.Queue()

        def worker():
            for fid in todo:
                if gen != self.thumb_gen:
                    return
                try:
                    data = make_thumb(vault, fid)
                except Exception:  # noqa: BLE001
                    data = None
                q.put((fid, data))
            q.put(None)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(60, lambda: self._poll_thumbs(gen, q, len(todo), 0))

    def _poll_thumbs(self, gen, q, total, done):
        if gen != self.thumb_gen or self.canvas is None:
            return
        changed = False
        try:
            while True:
                item = q.get_nowait()
                if item is None:
                    if changed:
                        self.canvas.tag_raise("sel")
                    self._update_sel_status()
                    return
                fid, data = item
                done += 1
                if data:
                    self.thumb_cache[fid] = bytearray(data)
                else:
                    self.thumb_failed.add(fid)
                for t in [fid] + self.cover_of.get(fid, []):
                    if t in self.drawn:
                        self.canvas.delete(f"c_{t}")
                        self._draw_content(t)
                        changed = True
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if changed:
            self.canvas.tag_raise("sel")
        if total > 4 and not self.busy and not self.viewer_open:
            self.status_var.set(f"กำลังสร้างภาพย่อ {done}/{total}…")
        self.root.after(60, lambda: self._poll_thumbs(gen, q, total, done))

    # ---------------------------------------------------------- full viewer
    def _viewable(self, e):
        return ((file_kind(e) == "image" and PIL_OK and e["size"] <= MAX_PREVIEW)
                or (is_text(e) and e["size"] <= 5 * 1024 * 1024)
                or is_media(e))

    def open_viewer(self, fid):
        if is_dir(fid):
            self.enter_folder(fid)
            return
        ents = self.vault.entries()
        e = ents.get(fid)
        if not e:
            return
        if not self._viewable(e):
            self.sel, self.anchor = {fid}, fid
            self._paint_sel()
            self.open_external(fid)
            return
        self.viewer_list = [f for f in self.items if not is_dir(f) and self._viewable(ents[f])]
        self.viewer_open = True
        self.v_pil = self.v_tk = None
        self._v_job = None
        self.zoom, self.zcx, self.zcy = 1.0, 0.5, 0.5
        self.v_full = None
        self._drag = None
        self._p_last = None
        self._p_refresh_job = None
        self.main_frame.pack_forget()
        vf = self.viewer_frame = tk.Frame(self.container, bg=VIEW_BG)
        vf.pack(fill="both", expand=True)
        bar = ttk.Frame(vf, style="Panel.TFrame")
        bar.pack(fill="x")
        ttk.Button(bar, text="← แกลเลอรี", command=self.close_viewer).pack(side="left", padx=8, pady=8)
        ttk.Button(bar, text="◀", width=3, command=lambda: self.viewer_step(-1)).pack(side="left", pady=8)
        self.v_count = ttk.Label(bar, style="PanelMuted.TLabel", width=9, anchor="center")
        self.v_count.pack(side="left")
        ttk.Button(bar, text="▶", width=3, command=lambda: self.viewer_step(1)).pack(side="left", pady=8)
        self.v_title = ttk.Label(bar, style="Panel.TLabel")
        self.v_title.pack(side="left", padx=14)
        ttk.Button(bar, text="🔒", width=3, command=lambda: self.lock()).pack(side="right", padx=8, pady=8)
        ttk.Button(bar, text="🗑", width=3, style="Danger.TButton",
                   command=self.delete).pack(side="right", pady=8)
        ttk.Button(bar, text="⇡ ส่งออก", command=self.export_plain).pack(side="right", padx=(0, 6), pady=8)
        ttk.Button(bar, text="☁ แชร์", command=self.share_encrypted).pack(side="right", padx=(0, 6), pady=8)
        ttk.Button(bar, text="เปิดภายนอก",
                   command=lambda: self.open_external(self.viewer_fid)).pack(side="right", padx=(0, 6), pady=8)
        zf = ttk.Frame(bar, style="Panel.TFrame")
        zf.pack(side="right", padx=(0, 14), pady=8)
        ttk.Button(zf, text="−", width=3, command=lambda: self.zoom_by(1 / 1.25)).pack(side="left")
        self.v_zoomlbl = ttk.Button(zf, text="พอดีจอ", width=7, command=self.zoom_reset)
        self.v_zoomlbl.pack(side="left", padx=2)
        ttk.Button(zf, text="+", width=3, command=lambda: self.zoom_by(1.25)).pack(side="left")
        self.v_body = tk.Frame(vf, bg=VIEW_BG)
        self.v_body.pack(fill="both", expand=True)
        self.v_body.bind("<Configure>", lambda _e: self._viewer_schedule_rescale())
        self._zoom_bind(self.v_body, self._viewer_click, self._viewer_dclick)
        self._viewer_go(fid)

    def _viewer_go(self, fid):
        self._stop_player()
        self.zoom, self.zcx, self.zcy = 1.0, 0.5, 0.5
        self.v_full = None
        self._drag = None
        self._zoom_ui()
        self.viewer_fid = fid
        self.sel, self.anchor = {fid}, fid
        e = self.vault.entries()[fid]
        idx = self.viewer_list.index(fid) if fid in self.viewer_list else 0
        self.v_title.config(text=e["name"])
        self.v_count.config(text=f"{idx + 1} / {len(self.viewer_list)}")
        if is_media(e):
            self._viewer_media(fid)
        elif not self.busy:
            self._viewer_load(fid)

    def _viewer_load(self, fid):
        e = self.vault.entries()[fid]
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()

        def task(_p):
            try:
                if file_kind(e) != "image":
                    raw = self.vault.read_bytes(fid)
                    try:
                        return ("text", decode_text(raw))
                    finally:
                        wipe(raw)
                if e["size"] > MAX_PREVIEW:
                    return ("err", "ไฟล์ใหญ่เกินกว่าจะแสดงในแอป")
                # JPEG: ถอดที่ความละเอียดจอ เร็วและกินแรมน้อย
                return ("img", decode_image(self.vault, fid, (sw, sh)))
            except Exception as ex:  # noqa: BLE001
                return ("err", str(ex))

        def done(r):
            if not self.viewer_open:
                return
            if self.viewer_fid != fid:
                if not is_media(self.vault.entries()[self.viewer_fid]):
                    self._viewer_load(self.viewer_fid)
                return
            self._viewer_render(fid, r)

        self.run_task(task, done, "กำลังถอดรหัสในหน่วยความจำ…")

    def _viewer_render(self, fid, r):
        self._text_discard()
        for w in self.v_body.winfo_children():
            w.destroy()
        if self.v_pil is not None:
            scrub_pil(self.v_pil)
        if self.v_tk is not None:
            blank_photo(self.v_tk)
        self.v_pil = self.v_tk = None
        kind, val = r
        e = self.vault.entries()[fid]
        if kind == "img":
            self.v_pil = val
            self.v_label = tk.Label(self.v_body, bg=VIEW_BG, bd=0)
            self.v_label.place(relx=0.5, rely=0.5, anchor="center")
            self._zoom_bind(self.v_label, self._viewer_click, self._viewer_dclick)
            self._viewer_rescale()
            extra = f"  •  {val.width}×{val.height}"
        elif kind == "text":
            text, enc, crlf, exact = val
            tb = tk.Frame(self.v_body, bg=VIEW_BG)
            tb.pack(fill="x", padx=40, pady=(10, 0))
            sv = ttk.Button(tb, text="💾 บันทึก (Ctrl+S)", style="Accent.TButton", command=self.text_save)
            sv.pack(side="left")
            info = tk.Label(tb, bg=VIEW_BG, fg=C["muted"], anchor="w")
            info.pack(side="left", padx=12)
            t = tk.Text(self.v_body, bg=C["panel"], fg=C["fg"], insertbackground=C["fg"], relief="flat",
                        wrap="word", padx=24, pady=20, takefocus=0, font=(self.font_family, 12),
                        undo=True, maxundo=-1, autoseparators=True,
                        exportselection=False)      # Linux/X11: ไม่แชร์ข้อความที่ลากเลือกให้แอปอื่น
            t.insert("1.0", text)
            t.edit_reset()
            t.edit_modified(False)
            t.pack(fill="both", expand=True, padx=40, pady=(8, 16))
            self.t_edit = {"fid": fid, "w": t, "enc": enc, "crlf": crlf, "dirty": False,
                           "info": info, "save": sv, "name": e["name"]}
            if exact:
                t.bind("<<Modified>>", self._text_modified)
                for seq in ("<Control-s>", "<Control-S>", "<Command-s>"):
                    try:
                        t.bind(seq, lambda _e: (self.text_save(), "break")[1])
                    except tk.TclError:
                        pass
                info.config(text=f"{enc.upper()}{' • CRLF' if crlf else ''}  •  "
                                 "แก้ไขได้ – บันทึกแบบเข้ารหัสลงตู้โดยตรง ไม่มีไฟล์ชั่วคราว")
            else:
                t.config(state="disabled")
                sv.state(["disabled"])
                info.config(text="อ่านอย่างเดียว – ไฟล์นี้ไม่ใช่ข้อความ UTF-8/ไทย (TIS-620) "
                                 "แก้ไขแล้วบันทึกอาจทำให้ข้อมูลเพี้ยน")
            if getattr(self, "_t_focus_new", None) == fid:
                self._t_focus_new = None
                t.focus_set()
            extra = "   •   Ctrl+S บันทึก  •  Ctrl+Z ย้อนกลับ" if exact else ""
        else:
            box = tk.Frame(self.v_body, bg=VIEW_BG)
            box.place(relx=0.5, rely=0.45, anchor="center")
            tk.Label(box, text=file_icon(e), bg=VIEW_BG, fg=C["muted"],
                     font=(self.font_family, 56)).pack()
            tk.Label(box, text=f"แสดงไฟล์นี้ในแอปไม่ได้\n{val[:200]}", bg=VIEW_BG, fg=C["muted"],
                     justify="center").pack(pady=10)
            ttk.Button(box, text="เปิดด้วยแอปภายนอก (ชั่วคราว)",
                       command=lambda: self.open_external(fid)).pack()
            extra = ""
        self.status_var.set(f"{human_size(e['size'])}{extra}  •  "
                            + time.strftime("%d/%m/%Y %H:%M", time.localtime(e["added"]))
                            + ("   •   ← → เลื่อน  •  ล้อเมาส์/+ − ซูม  •  ดับเบิลคลิกซูม  •  "
                               "ลากเพื่อเลื่อนภาพ  •  0 พอดีจอ  •  Esc กลับ" if kind == "img"
                               else "   •   ← → เลื่อน  •  คลิกขอบซ้าย/ขวา  •  Esc กลับแกลเลอรี"))

    def _viewer_schedule_rescale(self, delay=40):
        if self._v_job:
            self.root.after_cancel(self._v_job)
        self._v_job = self.root.after(delay, self._viewer_rescale)

    def _viewer_rescale(self):
        self._v_job = None
        if self.v_pil is None or not self.viewer_open or self.player is not None:
            return
        g = self._zoom_geom()
        if g is None:
            return
        img = self._zoom_crop(self.v_pil, g, fast=False)
        old, self.v_tk = self.v_tk, ImageTk.PhotoImage(img)
        self.v_label.config(image=self.v_tk)
        if old is not None:
            blank_photo(old)
        if img is not self.v_pil:
            scrub_pil(img)

    # ---------------------------------------------------------- ซูม (ใช้ร่วมกันทั้งรูปและวิดีโอ)
    ZOOM_MAX = 8.0

    def _zoom_widget(self):
        return self.p_stage if self.player is not None else self.v_body

    def _zoom_geom(self):
        """(กว้าง, สูง ของกรอบแสดงผล, กว้าง, สูง ของภาพเมื่อพอดีจอ) หรือ None"""
        try:
            if self.player is not None:
                d = self.player.disp_size
                if not d:
                    return None
                bw, bh = self._p_box
                cap = 2.0
            elif self.v_pil is not None:
                bw = max(self.v_body.winfo_width() - 24, 50)
                bh = max(self.v_body.winfo_height() - 24, 50)
                d = self.v_pil.size
                cap = 1.0
            else:
                return None
        except (tk.TclError, AttributeError):
            return None
        s0 = min(bw / d[0], bh / d[1], cap)
        return bw, bh, d[0] * s0, d[1] * s0

    def _zoom_clamp(self, g):
        bw, bh, fw, fh = g
        hx = min(0.5, bw / 2 / (fw * self.zoom))
        hy = min(0.5, bh / 2 / (fh * self.zoom))
        self.zcx = min(max(self.zcx, hx), 1 - hx)
        self.zcy = min(max(self.zcy, hy), 1 - hy)

    def _zoom_crop(self, img, g, fast):
        """ตัดเฉพาะส่วนที่มองเห็นแล้วย่อ/ขยายให้พอดีกรอบ (img = ภาพทั้งภาพ ความละเอียดใดก็ได้)"""
        bw, bh, fw, _fh = g
        self._zoom_clamp(g)
        W, H = img.size
        k = fw * self.zoom / W                      # จุดบนจอ ต่อ 1 พิกเซลของ img
        vw, vh = min(W, bw / k), min(H, bh / k)
        cx, cy = self.zcx * W, self.zcy * H
        box = (max(0.0, cx - vw / 2), max(0.0, cy - vh / 2), min(W, cx + vw / 2), min(H, cy + vh / 2))
        out = (max(1, round((box[2] - box[0]) * k)), max(1, round((box[3] - box[1]) * k)))
        if abs(k - 1) < 0.01:
            ib = tuple(int(round(v)) for v in box)
            return img if ib == (0, 0, W, H) else img.crop(ib)
        if fast:
            rs = Image.BILINEAR
        elif k < 1:
            rs = Image.LANCZOS if self.zoom == 1 else Image.BILINEAR
        else:
            rs = Image.NEAREST if k >= 4 else Image.BICUBIC   # ซูมลึก: เห็นพิกเซลชัด ไม่เบลอ
        return img.resize(out, rs, box=box)

    def _zoom_ui(self):
        try:
            self.v_zoomlbl.config(text="พอดีจอ" if self.zoom == 1 else f"{round(self.zoom * 100)}%")
            cur = "fleur" if self.zoom > 1 else ""
            for w in (self.v_body, getattr(self, "p_stage", None), getattr(self, "v_label", None)):
                if w is not None and w.winfo_exists():
                    w.config(cursor=cur)
        except (tk.TclError, AttributeError):
            pass

    def zoom_by(self, f, x_root=None, y_root=None):
        """ซูมเข้า/ออก – ถ้าให้ตำแหน่งเมาส์ จุดใต้เมาส์จะอยู่ที่เดิม"""
        if not self.viewer_open:
            return
        g = self._zoom_geom()
        if g is None:
            return
        nz = min(self.ZOOM_MAX, max(1.0, self.zoom * f))
        if nz < 1.03:
            nz = 1.0
        if nz == self.zoom:
            return
        if x_root is not None and nz > 1:
            w = self._zoom_widget()
            dx = x_root - (w.winfo_rootx() + w.winfo_width() / 2)
            dy = y_root - (w.winfo_rooty() + w.winfo_height() / 2)
            self._zoom_clamp(g)
            fx = self.zcx + dx / (g[2] * self.zoom)
            fy = self.zcy + dy / (g[3] * self.zoom)
            self.zcx, self.zcy = fx - dx / (g[2] * nz), fy - dy / (g[3] * nz)
        self.zoom = nz
        if nz == 1.0:
            self.zcx = self.zcy = 0.5
        self._zoom_changed(resized=True)

    def zoom_reset(self):
        if self.viewer_open and self.zoom != 1.0:
            self.zoom, self.zcx, self.zcy = 1.0, 0.5, 0.5
            self._zoom_changed(resized=True)

    def zoom_pan_key(self, k):
        g = self._zoom_geom()
        if g is None:
            return
        step = 0.15 / self.zoom
        self.zcx += {"Left": -step, "Right": step}.get(k, 0)
        self.zcy += {"Up": -step, "Down": step}.get(k, 0)
        self._zoom_changed(resized=False)

    def _zoom_changed(self, resized):
        g = self._zoom_geom()
        if g is not None:
            self._zoom_clamp(g)          # ไม่ให้เลื่อนเลยขอบ (ไม่งั้นลากกลับแล้วภาพไม่ขยับช่วงหนึ่ง)
        self._zoom_ui()
        if self.player is not None:
            if resized:
                self._p_apply_box()
            self._p_show(None)
            if resized and self.player.paused:
                self._p_refresh_later()
        elif self.v_pil is not None:
            self._viewer_schedule_rescale(10)
            if self.zoom > 1:
                self._viewer_want_full()

    def _zoom_bind(self, w, on_click, on_double):
        w.bind("<ButtonPress-1>", self._zoom_press)
        w.bind("<B1-Motion>", self._zoom_motion)
        w.bind("<ButtonRelease-1>", lambda e: self._zoom_release(e, on_click))
        w.bind("<Double-Button-1>", on_double)

    def _zoom_press(self, e):
        self._drag = (e.x_root, e.y_root, self.zcx, self.zcy, False)

    def _zoom_motion(self, e):
        d = self._drag
        if not d:
            return
        mx, my = e.x_root - d[0], e.y_root - d[1]
        moved = d[4] or abs(mx) > 4 or abs(my) > 4
        self._drag = (d[0], d[1], d[2], d[3], moved)
        if not moved or self.zoom <= 1:
            return
        g = self._zoom_geom()
        if g is None:
            return
        self.zcx = d[2] - mx / (g[2] * self.zoom)
        self.zcy = d[3] - my / (g[3] * self.zoom)
        self._zoom_changed(resized=False)

    def _zoom_release(self, e, on_click):
        d, self._drag = self._drag, None
        if d is not None and not d[4]:
            on_click(e)

    def _viewer_wheel(self, e):
        w = self._zoom_widget()
        try:
            under = self.root.winfo_containing(e.x_root, e.y_root)
        except (tk.TclError, KeyError):
            return
        if under is None or w is None or not str(under).startswith(str(w)):
            return
        up = e.num == 4 or (e.num != 5 and e.delta > 0)
        self.zoom_by(1.25 if up else 1 / 1.25, e.x_root, e.y_root)

    def _viewer_dclick(self, e):
        """ดับเบิลคลิกรูป: ซูม 2.5 เท่าตรงจุดที่คลิก / กลับพอดีจอ"""
        if self.zoom > 1:
            self.zoom_reset()
            return
        w = self.v_body.winfo_width()
        x = e.x_root - self.v_body.winfo_rootx()
        if w * 0.3 <= x <= w * 0.7:
            self.zoom_by(2.5, e.x_root, e.y_root)

    def _viewer_want_full(self):
        """ซูมลึกแล้วรูปถูกถอดแบบย่อไว้ → ถอดละเอียดเต็มใน thread แยก (ในหน่วยความจำเท่านั้น)"""
        fid = self.viewer_fid
        if self.v_full == fid or self.v_pil is None or not getattr(self.v_pil, "bs_reduced", False):
            return
        self.v_full = fid
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        box = (min(sw * 4, 8192), min(sh * 4, 8192))
        res = {}

        def work():
            try:
                res["img"] = decode_image(self.vault, fid, box)
            except Exception:  # noqa: BLE001
                res["img"] = None

        th = threading.Thread(target=work, daemon=True)
        th.start()

        def poll():
            if th.is_alive():
                self.root.after(60, poll)
                return
            img = res.pop("img", None)
            if img is None:
                return
            if (not self.viewer_open or self.viewer_fid != fid or self.player is not None
                    or self.v_pil is None or not self.vault.is_unlocked
                    or img.size[0] <= self.v_pil.size[0]):
                scrub_pil(img)
                return
            old, self.v_pil = self.v_pil, img
            scrub_pil(old)
            self._viewer_rescale()

        self.root.after(60, poll)

    def _viewer_click(self, e):
        if self.zoom > 1:
            return
        w = self.v_body.winfo_width()
        x = e.x_root - self.v_body.winfo_rootx()
        if x < w * 0.3:
            self.viewer_step(-1)
        elif x > w * 0.7:
            self.viewer_step(1)

    # ---------------------------------------------------------- แก้ไขไฟล์ข้อความในตู้
    def _text_modified(self, _e=None):
        te = getattr(self, "t_edit", None)
        if te is None:
            return
        try:
            dirty = bool(te["w"].edit_modified())
        except tk.TclError:
            return
        if dirty != te["dirty"]:
            te["dirty"] = dirty
            try:
                self.v_title.config(text=("● " if dirty else "") + te["name"])
            except tk.TclError:
                pass

    def text_save(self, quiet=False) -> bool:
        """เข้ารหัสเนื้อหาใหม่ลงตู้จากหน่วยความจำ (ไฟล์ใหม่ + คีย์ใหม่ แล้วเขียนทับ/ลบของเดิม)"""
        te = getattr(self, "t_edit", None)
        if te is None or not te["dirty"]:
            return True
        if not self.vault.is_unlocked:
            return False
        if self.busy:
            if not quiet:
                self.status_var.set("รอให้งานที่ทำอยู่เสร็จก่อน แล้วกดบันทึกอีกครั้ง")
            return False
        fid = te["fid"]
        if fid not in self.vault.entries():
            return True                        # ไฟล์ถูกลบไปแล้ว – ไม่มีอะไรให้บันทึก
        content = te["w"].get("1.0", "end-1c")
        if te["crlf"]:
            content = content.replace("\n", "\r\n")
        note = ""
        try:
            data = bytearray(content.encode(te["enc"]))
        except UnicodeEncodeError:
            data = bytearray(content.encode("utf-8"))
            te["enc"] = "utf-8"
            note = " (มีตัวอักษรที่ TIS-620 ไม่รองรับ – บันทึกเป็น UTF-8 แทน)"
        del content
        try:
            nid = self.vault.replace_bytes(fid, data)
        except Exception as ex:  # noqa: BLE001
            if not quiet:
                self.dlg(messagebox.showerror, APP, f"บันทึกไม่สำเร็จ: {ex}")
            return False
        finally:
            wipe(data)
        te["fid"] = nid
        if self.viewer_fid == fid:
            self.viewer_fid = nid
        self.viewer_list = [nid if f == fid else f for f in self.viewer_list]
        if fid in self.sel:
            self.sel = (self.sel - {fid}) | {nid}
        if self.anchor == fid:
            self.anchor = nid
        try:
            te["w"].edit_modified(False)
        except tk.TclError:
            pass
        te["dirty"] = False
        try:
            self.v_title.config(text=te["name"])
        except tk.TclError:
            pass
        self.status_var.set("✓ บันทึกแล้ว (เข้ารหัสในตู้) " + time.strftime("%H:%M:%S") + note)
        return True

    def _text_confirm_leave(self) -> bool:
        """ออกจากไฟล์ข้อความที่ยังไม่บันทึก → ถาม บันทึก / ไม่บันทึก / ยกเลิก"""
        te = getattr(self, "t_edit", None)
        if te is None or not te["dirty"] or not self.vault.is_unlocked:
            return True
        if te["fid"] not in self.vault.entries():
            return True
        r = self.dlg(messagebox.askyesnocancel, "ยังไม่ได้บันทึก",
                     f"\"{te['name']}\" มีการแก้ไขที่ยังไม่ได้บันทึก\n\nบันทึกก่อนออกไหม?")
        if not self.vault.is_unlocked or not self.viewer_open:
            return False
        if r is None:
            return False
        if r:
            return self.text_save()
        te["dirty"] = False
        return True

    def _text_autosave(self):
        """ล็อค/ปิดแอประหว่างแก้ข้อความ → บันทึกแบบเข้ารหัสให้อัตโนมัติ (ไม่ถาม เพื่อให้ล็อคได้ทันที)"""
        try:
            self.text_save(quiet=True)
        except Exception:  # noqa: BLE001
            pass
        self._text_discard()

    def _text_discard(self):
        """ล้างประวัติ undo (มีข้อความฉบับก่อนๆ) + เนื้อหาในช่องแก้ไข ก่อน widget ถูกทำลาย"""
        te = getattr(self, "t_edit", None)
        self.t_edit = None
        if te is not None:
            try:
                te["w"].edit_reset()
                te["w"].config(state="normal")
                te["w"].delete("1.0", "end")
            except tk.TclError:
                pass

    def viewer_step(self, d):
        if not self.viewer_open or not self.viewer_list:
            return
        if not self._text_confirm_leave():
            return
        i = self.viewer_list.index(self.viewer_fid) if self.viewer_fid in self.viewer_list else 0
        n = i + d
        if 0 <= n < len(self.viewer_list):
            self._viewer_go(self.viewer_list[n])

    # ---------------------------------------------------------- video / audio player
    def _viewer_media(self, fid, play=False):
        """เล่นวิดีโอ/เสียงในแอป: อ่านผ่าน DecryptedReader → PyAV → จอ/ลำโพง ไม่มีไฟล์ลงดิสก์"""
        for w in self.v_body.winfo_children():
            w.destroy()
        self.v_pil = self.v_tk = None
        self._poster_fid = None
        poster, self._poster_src = getattr(self, "_poster_src", None), None
        if poster is not None:
            scrub_pil(poster)
        e = self.vault.entries()[fid]
        if file_kind(e) == "video" and not play:
            self._viewer_poster(fid)
            return
        ctrl = tk.Frame(self.v_body, bg=C["panel"])
        ctrl.pack(side="bottom", fill="x")
        stage = self.p_stage = tk.Frame(self.v_body, bg=VIEW_BG)
        stage.pack(fill="both", expand=True)
        self.v_label = tk.Label(stage, bg=VIEW_BG, fg=C["muted"], bd=0)
        self.v_label.place(relx=0.5, rely=0.5, anchor="center")
        if file_kind(e) != "video":
            self.v_label.config(text=f"{file_icon(e)}\n\n{e['name']}", justify="center",
                                font=(self.font_family, 16))
        for w in (stage, self.v_label):
            self._zoom_bind(w, lambda _e: self.player_toggle(),
                            lambda _e: self._set_fullscreen(not self.fullscreen))
        stage.bind("<Configure>", self._p_stage_resize)

        self.p_btn = ttk.Button(ctrl, text="❚❚", width=3, command=self.player_toggle)
        self.p_btn.pack(side="left", padx=(10, 6), pady=8)
        self.p_time = ttk.Label(ctrl, style="PanelMuted.TLabel", text="0:00 / 0:00", width=15)
        self.p_time.pack(side="left")
        ttk.Button(ctrl, text="⛶", width=3,
                   command=lambda: self._set_fullscreen(not self.fullscreen)).pack(side="right", padx=(6, 10))
        self.p_volvar = tk.DoubleVar(value=self.p_volume)
        ttk.Scale(ctrl, from_=0, to=1, variable=self.p_volvar, length=90,
                  command=lambda v: self.player_volume(None, float(v))).pack(side="right", padx=4)
        self.p_mute = ttk.Button(ctrl, text="🔇" if self.p_muted else "🔊", width=3,
                                 command=self.player_mute)
        self.p_mute.pack(side="right")
        if file_kind(e) == "video":
            ttk.Button(ctrl, text="🖼 ตั้งเป็นภาพปก", command=self.set_video_cover).pack(
                side="right", padx=(0, 12))
        self.p_bar = tk.Canvas(ctrl, height=22, bg=C["panel"], highlightthickness=0, cursor="hand2")
        self.p_bar.pack(side="left", fill="x", expand=True, padx=10)
        self._p_drag = None
        self.p_bar.bind("<Button-1>", self._pbar_drag)
        self.p_bar.bind("<B1-Motion>", self._pbar_drag)
        self.p_bar.bind("<ButtonRelease-1>", self._pbar_release)

        self.root.update_idletasks()
        self.player = Player(lambda: self.vault.open_reader(fid), formats=SAFE_MEDIA_FORMATS)
        self.player.volume, self.player.muted = self.p_volume, self.p_muted
        self._p_box = (max(stage.winfo_width(), 320) - 16, max(stage.winfo_height(), 200) - 16)
        self._p_apply_box()
        self._p_fid = fid
        self._p_inited = False
        self._p_ui_t = 0.0
        self.status_var.set("Space เล่น/หยุด  •  ← → ข้าม 5 วิ  •  ↑ ↓ เสียง  •  M ปิดเสียง  •  "
                            "ล้อเมาส์/+ − ซูม (ลากเพื่อเลื่อน)  •  F เต็มจอ  •  PgUp/PgDn ไฟล์ก่อน/ถัดไป  •  Esc กลับ")
        self._player_job = self.root.after(15, self._player_tick)

    def _viewer_poster(self, fid):
        """วิดีโอ: แสดงภาพปก (ภาพย่อที่เข้ารหัสในตู้ ถอดในหน่วยความจำ) เต็มพื้นที่ + ปุ่มเล่นตรงกลาง
        ยังไม่เปิดตัวเล่น/ไม่ถอดรหัสตัววิดีโอจนกว่าจะกดเล่น"""
        self._poster_fid = fid
        cv = tk.Canvas(self.v_body, bg=VIEW_BG, highlightthickness=0, bd=0)
        cv.pack(fill="both", expand=True)
        src = None
        data = self.thumb_cache.get(fid)
        if data is None:
            try:
                data = self.vault.read_thumb(fid)
            except Exception:  # noqa: BLE001
                data = None
        if data and PIL_OK:
            try:
                src = Image.open(io.BytesIO(data), formats=("JPEG",))
                src.load()
            except Exception:  # noqa: BLE001
                src = None
        self._poster_src = src

        def draw(_ev=None):
            w, h = max(cv.winfo_width(), 1), max(cv.winfo_height(), 1)
            cv.delete("all")
            if src is not None:
                s = min(w / src.width, h / src.height)
                img = src.resize((max(1, round(src.width * s)), max(1, round(src.height * s))), Image.LANCZOS)
                self.v_tk = ImageTk.PhotoImage(img)
                scrub_pil(img)
                cv.create_image(w // 2, h // 2, image=self.v_tk, anchor="center")
            r = 44
            cv.create_oval(w // 2 - r, h // 2 - r, w // 2 + r, h // 2 + r, fill="#1b1d24",
                           outline="white", width=2, tags="play")
            cv.create_polygon(w // 2 - 14, h // 2 - 22, w // 2 - 14, h // 2 + 22, w // 2 + 24, h // 2,
                              fill="white", outline="", tags="play")

        cv.bind("<Configure>", draw)
        cv.tag_bind("play", "<Button-1>", lambda _e: self._poster_play())
        cv.tag_bind("play", "<Enter>", lambda _e: cv.config(cursor="hand2"))
        cv.tag_bind("play", "<Leave>", lambda _e: cv.config(cursor=""))
        self.status_var.set("กดปุ่ม ▶ ตรงกลาง หรือ Space เพื่อเล่นวิดีโอ  •  PgUp/PgDn ไฟล์ก่อน/ถัดไป  •  Esc กลับ")

    def _poster_play(self):
        fid = getattr(self, "_poster_fid", None)
        if fid is not None and self.viewer_open and self.viewer_fid == fid:
            self._viewer_media(fid, play=True)

    def _player_tick(self):
        self._player_job = None
        pl = self.player
        if pl is None or not self.viewer_open:
            return
        try:
            if pl.ready.is_set() and not self._p_inited:
                self._p_inited = True
                if pl.error and not (pl.has_video or pl.has_audio):
                    fid = self._p_fid
                    self._stop_player()
                    self._viewer_render(fid, ("err", pl.error))
                    return
                if pl.has_audio and not SD_OK:
                    self.status_var.set("🔇 เล่นได้แต่ไม่มีเสียง: ติดตั้ง sounddevice (pip install sounddevice)")
                elif pl.audio_error:
                    self.status_var.set(f"🔇 เล่นได้แต่ไม่มีเสียง: ไม่พบลำโพง ({pl.audio_error[:60]})")
            img = pl.take_frame()
            if img is not None:
                self._p_show(img)
            now = time.monotonic()
            if now - self._p_ui_t > 0.1:
                self._p_ui_t = now
                ended = pl.ended
                pos = self._p_drag if self._p_drag is not None else pl.position()
                self.p_time.config(text=f"{fmt_duration(pos)} / {fmt_duration(pl.duration)}")
                self._draw_pbar(pos, pl.duration)
                self.p_btn.config(text="↻" if ended else ("▶" if pl.paused else "❚❚"))
                if not pl.paused and not ended:
                    self.touch()          # กำลังดูอยู่ ไม่ต้องล็อคอัตโนมัติ
        except tk.TclError:
            return
        self._player_job = self.root.after(10, self._player_tick)

    def _p_show(self, img):
        """แสดงเฟรมวิดีโอ (img=None = วาดเฟรมล่าสุดใหม่ตามการซูม)"""
        if img is None:
            img = self._p_last
            if img is None:
                return
        else:
            self._p_last = img
        src = img
        if self.zoom > 1:
            g = self._zoom_geom()
            if g is not None:
                img = self._zoom_crop(img, g, fast=True)
        if self.v_tk is not None and (self.v_tk.width(), self.v_tk.height()) == img.size:
            self.v_tk.paste(img)
        else:
            self.v_tk = ImageTk.PhotoImage(img)
            self.v_label.config(image=self.v_tk, text="")
        if img is not src:
            scrub_pil(img)            # ภาพที่ตัด/ขยายตอนซูม – ทับทิ้งทันทีหลังแสดง

    def _p_stage_resize(self, ev):
        self._p_box = (max(16, ev.width - 16), max(16, ev.height - 16))
        self._p_apply_box()
        if self.zoom > 1:
            self._p_show(None)

    def _p_apply_box(self):
        """ซูมวิดีโอ: ขอเฟรมละเอียดขึ้นจากตัวถอด (ไม่เกินความละเอียดจริงของคลิป) แล้วตัดเฉพาะส่วนที่เห็น"""
        pl = self.player
        if pl is None:
            return
        bw, bh = self._p_box
        d = pl.disp_size
        if self.zoom > 1 and d:
            s0 = min(bw / d[0], bh / d[1], 2.0)
            s = max(s0, min(s0 * self.zoom, 1.0))
            pl.set_box(d[0] * s + 1, d[1] * s + 1)
        else:
            pl.set_box(bw, bh)

    def _p_refresh_later(self):
        """หยุดเล่นอยู่แล้วซูม: ถอดเฟรมปัจจุบันใหม่ที่ความละเอียดสูงขึ้น"""
        if self._p_refresh_job:
            self.root.after_cancel(self._p_refresh_job)

        def go():
            self._p_refresh_job = None
            pl = self.player
            if pl is not None and pl.paused and not pl.ended:
                pl.seek(pl.position())

        self._p_refresh_job = self.root.after(250, go)

    def _draw_pbar(self, pos, dur):
        c = self.p_bar
        w, y = c.winfo_width(), 11
        c.delete("all")
        c.create_line(8, y, w - 8, y, fill=C["panel2"], width=5, capstyle="round")
        if dur > 0:
            x = 8 + (w - 16) * max(0.0, min(1.0, pos / dur))
            c.create_line(8, y, x, y, fill=C["accent"], width=5, capstyle="round")
            c.create_oval(x - 7, y - 7, x + 7, y + 7, fill="white", outline="")

    def _pbar_pos(self, e):
        pl = self.player
        if pl is None or not pl.duration:
            return None
        w = max(1, self.p_bar.winfo_width() - 16)
        return max(0.0, min(1.0, (e.x - 8) / w)) * pl.duration

    def _pbar_drag(self, e):
        t = self._pbar_pos(e)
        if t is not None:
            self._p_drag = t
            self._draw_pbar(t, self.player.duration)
            self.p_time.config(text=f"{fmt_duration(t)} / {fmt_duration(self.player.duration)}")

    def _pbar_release(self, e):
        t = self._pbar_pos(e)
        self._p_drag = None
        if t is not None:
            self.player.seek(t)

    def set_video_cover(self):
        """ใช้เฟรม ณ เวลาที่กำลังเล่นเป็นภาพย่อ/ภาพปกของวิดีโอ (เก็บเข้ารหัสในตู้)"""
        pl, fid = self.player, getattr(self, "_p_fid", None)
        if pl is None or fid is None or not pl.has_video or self.busy:
            return
        t = pl.position()

        def task(_p):
            with _THUMB_LOCK:
                img, dur = video_frame(self.vault, fid, at=t)
                data = encode_thumb(img, thumb_comment(dur, round(t, 2)))
                self.vault.save_thumb(fid, data)
                self.vault.set_cover_at(fid, t)        # ให้เครื่องอื่นสร้างภาพปกเดียวกันได้
            return data

        def done(data):
            self.thumb_cache[fid] = data
            self.thumb_failed.discard(fid)
            self.status_var.set(f"✓ ตั้งภาพปกเป็นเฟรมที่ {fmt_duration(t)} แล้ว")

        self.run_task(task, done, "กำลังบันทึกภาพปก…")

    def player_toggle(self):
        pl = self.player
        if pl is not None and not pl.restart_if_ended():
            pl.toggle()

    def player_seek_rel(self, d):
        if self.player is not None:
            self.player.seek(self.player.position() + d)

    def player_volume(self, delta=None, value=None):
        v = value if value is not None else self.p_volume + (delta or 0)
        self.p_volume = max(0.0, min(1.0, v))
        if self.player is not None:
            self.player.volume = self.p_volume
        if value is None:
            try:
                self.p_volvar.set(self.p_volume)
            except (tk.TclError, AttributeError):
                pass
            self.status_var.set(f"เสียง {int(self.p_volume * 100)}%")

    def player_mute(self):
        self.p_muted = not self.p_muted
        if self.player is not None:
            self.player.muted = self.p_muted
        try:
            self.p_mute.config(text="🔇" if self.p_muted else "🔊")
        except (tk.TclError, AttributeError):
            pass

    def _stop_player(self):
        if self._player_job:
            try:
                self.root.after_cancel(self._player_job)
            except tk.TclError:
                pass
            self._player_job = None
        if getattr(self, "_p_refresh_job", None):
            try:
                self.root.after_cancel(self._p_refresh_job)
            except tk.TclError:
                pass
            self._p_refresh_job = None
        pl, self.player = self.player, None
        if pl is not None:
            pl.close()
        last, self._p_last = getattr(self, "_p_last", None), None
        if last is not None:
            scrub_pil(last)
        poster, self._poster_src = getattr(self, "_poster_src", None), None
        if poster is not None:
            scrub_pil(poster)
        self._poster_fid = None
        self.v_tk = None

    def _set_fullscreen(self, on: bool):
        if on == self.fullscreen:
            return
        self.fullscreen = on
        try:
            self.root.attributes("-fullscreen", on)
        except tk.TclError:
            pass

    def close_viewer(self):
        if not self.viewer_open:
            return
        if not self._text_confirm_leave():
            return
        self._text_discard()
        self._stop_player()
        self._set_fullscreen(False)
        self.viewer_open = False
        self.v_pil = self.v_tk = None
        self.viewer_frame.destroy()
        self.main_frame.pack(fill="both", expand=True)
        fid = self.viewer_fid
        self.refresh_list()
        self.canvas.focus_set()
        if fid in self.pos:
            self.root.after(120, lambda: self.canvas is not None and fid in self.pos
                            and self._scroll_to(self.pos[fid]))

    # ---------------------------------------------------------- actions
    def _guard(self) -> bool:
        return self.vault.is_unlocked and not self.busy

    def add_files(self):
        paths = self.dlg(filedialog.askopenfilenames, title="เลือกไฟล์ที่จะเข้ารหัส")
        if paths and self._guard():
            self._add_paths([Path(p) for p in paths])

    def add_folder(self):
        """นำเข้าโฟลเดอร์จากเครื่อง: สร้างโฟลเดอร์ในตู้ชื่อเดียวกัน พร้อมโครงสร้างโฟลเดอร์ย่อย"""
        d = self.dlg(filedialog.askdirectory, title="เลือกโฟลเดอร์ที่จะเข้ารหัส")
        if d and self._guard():
            base = Path(d)
            paths = [p for p in base.rglob("*") if p.is_file()]
            if not paths:
                self.dlg(messagebox.showinfo, APP, "โฟลเดอร์นี้ไม่มีไฟล์")
                return
            self._add_paths(paths, base=base)

    def _is_vault_own(self, p: Path) -> bool:
        """ไฟล์ของตู้เอง / ไฟล์กุญแจ / ไฟล์ของโปรแกรม – ห้ามนำเข้าแบบลบต้นฉบับ (ลบแล้วตู้เปิดไม่ได้อีก)"""
        try:
            rp = Path(p).resolve()
            root = self.vault.root.resolve()
            if rp == root or root in rp.parents:
                return True
            n = rp.name.lower()
            if n.startswith("bestspace") and n.endswith(".key"):
                return True
            return rp.parent == APP_DIR.resolve() and n.startswith("bestspace")
        except OSError:
            return True

    def _add_paths(self, paths, base=None):
        if not paths:
            return
        own = [p for p in paths if self._is_vault_own(p)]
        paths = [p for p in paths if not self._is_vault_own(p)]
        if own:
            self.dlg(messagebox.showwarning, APP,
                     f"ข้าม {len(own)} ไฟล์ที่เป็นไฟล์ของตู้เอง / ไฟล์กุญแจ / ไฟล์ของโปรแกรม\n"
                     "(นำเข้าไม่ได้ – ถ้าถูกลบ ตู้จะเปิดไม่ได้อีก)")
        if not paths:
            return
        dest = self.cur_folder
        cloud = any(in_cloud_folder(p) for p in paths[:500])
        warn = ("\n\n⚠ ไฟล์อยู่ในโฟลเดอร์ที่ซิงค์คลาวด์ (OneDrive/Dropbox/Google Drive ฯลฯ)\n"
                "ลบในเครื่องแล้ว ต้นฉบับยังอยู่ในถังขยะ/ประวัติเวอร์ชันบนคลาวด์ – ต้องลบบนเว็บของคลาวด์ด้วย"
                if cloud else "")
        notes = "\n".join("• " + n for n in wipe_reliability(paths[0]))
        wipe_src = self.dlg(messagebox.askyesnocancel, "ลบต้นฉบับ?",
                            f"เข้ารหัส {len(paths)} ไฟล์\n\nลบไฟล์ต้นฉบับ (ไม่เข้ารหัส) แบบเขียนทับหลังเข้ารหัสเสร็จไหม?\n"
                            "แนะนำ: ใช่ – เขียนทับเนื้อไฟล์ ทับชื่อไฟล์ แล้วลบ + ล้างภาพย่อ/ไฟล์ล่าสุดของระบบ\n"
                            "(Cancel = ยกเลิกการเพิ่มไฟล์)" + warn + "\n\nข้อจำกัดของดิสก์นี้:\n" + notes)
        if wipe_src is None or not self._guard():
            return

        def task(prog):
            errors = []
            made = {}
            wiped = []

            def folder_for(p):
                if base is None:
                    return dest
                parts = (base.name,) + p.parent.relative_to(base).parts
                key, parent = (), dest
                for part in parts:
                    key += (part,)
                    if key not in made:
                        made[key] = self.vault.find_or_create_folder(part, parent)
                    parent = made[key]
                return parent

            def size_of(p):
                try:
                    return os.path.getsize(p)
                except OSError:
                    return 0
            sizes = [size_of(p) for p in paths]
            factor = 2 if wipe_src else 1          # ลบต้นฉบับ = เข้ารหัส + ถอดกลับมาตรวจ
            job = prog.start("กำลังเข้ารหัสเข้าตู้", len(paths), sum(sizes) * factor, sum(sizes))
            # ลงดัชนีทีละชุด (บันทึกดัชนีครั้งเดียวต่อชุด แทนทุกไฟล์) แล้วค่อยลบต้นฉบับของชุดนั้น
            # ถูกขัดจังหวะก่อนลงดัชนี = ไฟล์ของชุดนั้นถูกเก็บกวาดตอนปลดล็อคครั้งหน้า ต้นฉบับยังอยู่ครบ
            batch = []
            state = {"added": 0, "last": time.monotonic()}

            def flush():
                if not batch:
                    return
                cur = list(batch)
                batch.clear()
                state["last"] = time.monotonic()
                try:
                    self.vault.commit_pending([pd for _, pd in cur])
                except Exception as ex:  # noqa: BLE001
                    errors.extend(f"{p.name}: บันทึกลงตู้ไม่สำเร็จ – {ex}" for p, _ in cur)
                    return
                state["added"] += len(cur)
                if not wipe_src:
                    return
                for p, _ in cur:
                    job.phase = "ลบต้นฉบับแบบเขียนทับ"
                    prog(f"ลบต้นฉบับแบบเขียนทับ  {p.name}")
                    try:
                        secure_delete(p)
                        wiped.append(p)
                    except Exception as ex:  # noqa: BLE001
                        if os.path.lexists(p):
                            errors.append(f"⚠ {p.name}: เข้ารหัสแล้ว แต่ลบต้นฉบับไม่ได้ ({ex}) – ต้นฉบับยังอยู่ในเครื่อง")
                        else:       # ลบได้ แต่เขียนทับไม่ได้ – บอกตามจริง
                            wiped.append(p)
                            errors.append(f"⚠ {p.name}: ลบต้นฉบับแล้ว แต่เขียนทับเนื้อไฟล์ไม่ได้ ({ex}) – "
                                          "ข้อมูลเดิมอาจกู้คืนได้ด้วยเครื่องมือพิเศษ")

            cancelled = False
            for i, p in enumerate(paths, 1):
                if prog.cancelled.is_set():
                    cancelled = True
                    break
                sz = sizes[i - 1]
                job.file(i, p.name, sz * factor, "เข้ารหัส")

                def on_bytes(phase, n, sz=sz):
                    prog.check()
                    if phase == "verify":
                        job.phase = "ตรวจสำเนาที่เข้ารหัส"
                        job.advance(sz + n)
                    else:
                        job.advance(n)
                try:
                    # ลบต้นฉบับ → ถอดสำเนาที่เข้ารหัสกลับมาเทียบกับต้นฉบับทุกไบต์ก่อน
                    pd = self.vault.add_file(p, lambda pct, i=i, p=p: prog(f"เข้ารหัส {i}/{len(paths)}  {p.name}  {pct}"),
                                             folder=folder_for(p), verify=bool(wipe_src), on_bytes=on_bytes,
                                             commit=False)
                except JobCancelled:
                    cancelled = True
                    break
                except Exception as ex:  # noqa: BLE001
                    errors.append(f"{p.name}: เข้ารหัสไม่สำเร็จ – {ex}")
                    continue
                batch.append((p, pd))
                job.advance(sz * factor)
                if len(batch) >= 100 or time.monotonic() - state["last"] > 3:
                    flush()
            flush()                                # ชุดสุดท้าย (รวมตอนกดยกเลิก: ไฟล์ที่เข้ารหัสเสร็จแล้วเก็บไว้)
            if cancelled:
                errors.insert(0, f"ยกเลิกแล้ว – เข้ารหัสเสร็จ {state['added']} จาก {len(paths)} ไฟล์ "
                                 "(ไฟล์ที่เหลือไม่ได้แตะ ต้นฉบับยังอยู่)")
            removed_dirs = []
            if wipe_src and base is not None:
                # ลบโฟลเดอร์ต้นทางที่ว่างแล้ว (ไม่ทิ้งชื่อโฟลเดอร์ไว้บนดิสก์)
                # แต่ไม่ลบโฟลเดอร์มาตรฐาน เช่น Pictures, Documents, Desktop หรือรากของไดรฟ์
                home = Path.home().resolve()
                rb = base.resolve()
                keep_base = rb == home or rb.parent == home or rb.parent == rb
                for d in sorted({q.parent for q in paths} | {base}, key=lambda x: -len(x.parts)):
                    for up in [d, *d.parents]:
                        if len(up.parts) < len(base.parts) or (keep_base and up == base):
                            break
                        try:
                            up.rmdir()
                            removed_dirs.append(up)
                        except OSError:
                            break
            if wiped:
                prog("กำลังล้างภาพย่อ/ไฟล์ล่าสุดของระบบที่ชี้ไปยังต้นฉบับ…")
                n = traces.clean_traces_of(wiped, removed_dirs)
                if n:
                    errors.append(f"✓ ล้างร่องรอยของต้นฉบับในระบบแล้ว {n} รายการ")
            return errors

        def done(errors):
            self.refresh_list()
            if any(not x.startswith("✓") for x in errors):
                self.dlg(messagebox.showwarning, APP, "บางรายการมีปัญหา:\n" + "\n".join(errors[:15]))
            elif errors:
                self.status_var.set(errors[-1])

        self.run_task(task, done, "กำลังเข้ารหัส…")

    def export_plain(self):
        items = self._expand(self.selected())
        if not items:
            return
        if not self.dlg(messagebox.askyesno, "ส่งออกแบบถอดรหัส",
                        f"ไฟล์ {len(items)} ไฟล์จะถูกบันทึกเป็นไฟล์ปกติที่ไม่มีการเข้ารหัส\n"
                        "(โฟลเดอร์ที่เลือกจะถูกสร้างตามโครงสร้างเดิม)\n"
                        "ใครเข้าถึงเครื่อง/โฟลเดอร์นั้นจะเปิดดูได้\n\nยืนยันส่งออก?", icon="warning"):
            return
        strip = self._ask_strip([f for f, _ in items])
        if strip is None:
            return
        d = self.dlg(filedialog.askdirectory, title="เลือกโฟลเดอร์ปลายทาง")
        if not d or not self._guard():
            return
        names = {f: self.vault.entries()[f]["name"] for f, _ in items}
        origin = {f: self.vault.entries()[f].get("origin") for f, _ in items}

        sizes = {f: int(self.vault.entries()[f].get("size", 0)) for f, _ in items}

        def task(prog):
            kept, ok, failed = 0, 0, []
            job = prog.start("กำลังส่งออก (ถอดรหัส)", len(items), sum(sizes[f] for f, _ in items))
            for i, (fid, path) in enumerate(items, 1):
                if prog.cancelled.is_set():
                    failed.insert(0, f"ยกเลิกแล้ว – ไฟล์ที่เหลือ {len(items) - i + 1} ไฟล์ไม่ได้ส่งออก")
                    break
                prog(f"ถอดรหัส {i}/{len(items)}  {names[fid]}")
                job.file(i, names[fid], sizes[fid], "ถอดรหัส + ตรวจอ่านกลับ")
                try:
                    folder = Path(d).joinpath(*[safe_name(x) for x in path])
                    folder.mkdir(parents=True, exist_ok=True)
                    res = strip_image_metadata(self.vault, fid) if strip and self._is_photo(fid) else None
                    if res is not None:
                        data, ext = res
                        stem = Path(safe_name(names[fid])).stem
                        out = write_new_file(unique_path(folder, stem + ext), data)
                    else:
                        kept += strip and self._is_photo(fid)
                        out = self.vault.decrypt_to(fid, unique_path(folder, safe_name(names[fid])),
                                                    progress=lambda n: (prog.check(), job.advance(n)))
                    if origin.get(fid) == "bsx":
                        mark_from_internet(out)
                    job.advance(sizes[fid])
                    ok += 1
                except JobCancelled:
                    failed.insert(0, f"ยกเลิกแล้ว – ไฟล์ที่เหลือ {len(items) - i + 1} ไฟล์ไม่ได้ส่งออก")
                    break
                except Exception as ex:  # noqa: BLE001  ไฟล์นี้ไม่สำเร็จ → ส่งออกไฟล์ที่เหลือต่อ
                    failed.append(f"{names[fid]}: {ex}")
            return kept, ok, failed

        def done(r):
            kept, ok, failed = r
            extra = f" ({kept} รูปลบข้อมูลไม่ได้ เช่น HEIC – ส่งออกแบบเดิม)" if kept else ""
            if not failed:
                self.status_var.set(f"✓ ส่งออกสำเร็จ {ok} ไฟล์ (ตรวจอ่านกลับแล้วตรงทุกไบต์){extra}")
                return
            self.status_var.set(f"⚠ ส่งออกสำเร็จ {ok} จาก {len(items)} ไฟล์")
            self.dlg(messagebox.showwarning, "ส่งออกไม่ครบ",
                     f"สำเร็จ {ok} จาก {len(items)} ไฟล์ (ไฟล์ที่สำเร็จตรวจอ่านกลับแล้วตรงทุกไบต์)\n\n"
                     f"ไม่สำเร็จ {len(failed)} ไฟล์ (ลบไฟล์ที่เขียนไม่ครบทิ้งแล้ว):\n" + "\n".join(failed[:15]) + extra)

        self.run_task(task, done)

    def share_encrypted(self):
        sel = [f for f, _ in self._expand(self.selected())]
        if not sel:
            self.dlg(messagebox.showinfo, APP, "เลือกไฟล์ที่จะแชร์ก่อน")
            return
        strip = self._ask_strip(sel)
        if strip is None:
            return
        pw = self.ask_password("รหัสแชร์",
                               "ตั้งรหัสสำหรับไฟล์ .bsx ที่จะแชร์/อัปคลาวด์\n(ใช้รหัสเดียวกับตู้ก็ได้)",
                               confirm=True)
        if not pw:
            return
        d = self.dlg(filedialog.askdirectory,
                     title="เลือกโฟลเดอร์ปลายทาง (เช่น โฟลเดอร์ Google Drive / Dropbox / OneDrive)")
        if not d or not self._guard():
            return
        def task(prog):
            sizes = [int(self.vault.entries().get(f, {}).get("size", 0)) for f in sel]
            job = prog.start("กำลังสร้างไฟล์แชร์ .bsx", len(sel), sum(sizes))
            ok, failed = 0, []
            for i, fid in enumerate(sel, 1):
                if prog.cancelled.is_set():
                    failed.insert(0, f"ยกเลิกแล้ว – ไฟล์ที่เหลือ {len(sel) - i + 1} ไฟล์ไม่ได้สร้าง")
                    break
                prog(f"สร้างไฟล์แชร์ {i}/{len(sel)}")
                e = self.vault.entries().get(fid)
                if e is None:
                    failed.append("(ไฟล์ถูกลบออกจากตู้ระหว่างสร้างไฟล์แชร์)")
                    continue
                job.file(i, e["name"], sizes[i - 1], "เข้ารหัสด้วยรหัสแชร์")
                # ชื่อไฟล์ .bsx เป็นเลขสุ่ม ไม่เปิดเผยชื่อจริงบนคลาวด์
                dest = Path(d) / f"{uuid.uuid4().hex[:12]}.bsx"
                # ไฟล์หนึ่งล้มเหลว = ข้ามไปทำไฟล์ที่เหลือต่อ แล้วรายงาน (เดิมทั้งงานหยุด ไฟล์ที่ทำไปแล้วค้างโดยไม่บอก)
                try:
                    res = strip_image_metadata(self.vault, fid) if strip and self._is_photo(fid) else None
                    if res is not None:
                        data, ext = res
                        name = Path(e["name"]).stem + ext
                        try:
                            self.vault.export_share_data(data, name, mimetypes.guess_type(name)[0] or "image/jpeg",
                                                         dest, pw)
                        finally:
                            wipe(data)
                    else:
                        self.vault.export_share(fid, dest, pw)
                    ok += 1
                except Exception as ex:  # noqa: BLE001
                    failed.append(f"{e['name']}: {ex}")
                job.advance(sizes[i - 1])
            return ok, failed

        def done(r):
            ok, failed = r
            if failed:
                self.dlg(messagebox.showwarning, "แชร์ไม่ครบ",
                         f"สร้างไฟล์ .bsx สำเร็จ {ok} จาก {len(sel)} ไฟล์\n\nไม่สำเร็จ:\n" + "\n".join(failed[:15]))
            else:
                self.dlg(messagebox.showinfo, "แชร์แบบเข้ารหัส",
                         f"สร้างไฟล์ .bsx {ok} ไฟล์แล้ว\n\nอัปขึ้นคลาวด์หรือส่งต่อได้เลย ไฟล์ยังเข้ารหัส AES-256 อยู่\n"
                         "เปิดได้ด้วย BestSpace → 'นำเข้า .bsx' + รหัสแชร์เท่านั้น")
            if ok:
                open_with_system(Path(d))

        self.run_task(task, done, "กำลังสร้างไฟล์แชร์…")

    def _is_photo(self, fid) -> bool:
        return file_kind(self.vault.entries()[fid]) == "image"

    def _ask_strip(self, fids):
        """ถามว่าจะลบตำแหน่ง GPS/ข้อมูลกล้องออกจากรูปไหม → True/False, None = ยกเลิก"""
        photos = [f for f in fids if self._is_photo(f)]
        vids = [f for f in fids if file_kind(self.vault.entries()[f]) == "video"]
        if not photos:
            return False
        note = ("\n\n(วิดีโอ " + str(len(vids)) + " ไฟล์ยังคงข้อมูลเดิม – ลบไม่ได้โดยไม่แปลงไฟล์)") if vids else ""
        return self.dlg(messagebox.askyesnocancel, "ข้อมูลแฝงในรูป",
                        f"รูป {len(photos)} ไฟล์อาจมี ตำแหน่ง GPS ที่ถ่าย, วันเวลา, รุ่นกล้อง/มือถือ แฝงอยู่\n\n"
                        "ลบข้อมูลเหล่านี้ออกก่อนไหม? (แนะนำ: ใช่)\n"
                        "• ใช่ = ลบ (บันทึกรูปใหม่คุณภาพสูง หมุนภาพให้ถูกทิศ)\n"
                        "• ไม่ = ส่งไฟล์ต้นฉบับตามเดิม\n• Cancel = ยกเลิก" + note)

    def import_share(self):
        paths = self.dlg(filedialog.askopenfilenames, title="เลือกไฟล์ .bsx",
                         filetypes=[("BestSpace share", "*.bsx"), ("ทุกไฟล์", "*.*")])
        if not paths:
            return
        pw = self.ask_password("รหัสแชร์", "ใส่รหัสแชร์ของไฟล์ .bsx")
        if not pw or not self._guard():
            return

        folder = self.cur_folder

        def task(prog):
            errors = []

            def size_of(p):
                try:
                    return os.path.getsize(p)
                except OSError:
                    return 0
            sizes = [size_of(p) for p in paths]
            job = prog.start("กำลังนำเข้า .bsx", len(paths), sum(sizes) * 2, sum(sizes))
            for i, p in enumerate(paths, 1):
                if prog.cancelled.is_set():
                    errors.insert(0, f"ยกเลิกแล้ว – ไฟล์ที่เหลือ {len(paths) - i + 1} ไฟล์ไม่ได้นำเข้า")
                    break
                prog(f"นำเข้า {i}/{len(paths)}")
                job.file(i, Path(p).name, sizes[i - 1] * 2, "คัดลอก + ตรวจความสมบูรณ์")
                try:
                    self.vault.import_share(p, pw, folder=folder, progress=lambda n: (prog.check(), job.advance(n)))
                except JobCancelled:
                    errors.insert(0, f"ยกเลิกแล้ว – ไฟล์ที่เหลือ {len(paths) - i + 1} ไฟล์ไม่ได้นำเข้า")
                    break
                except Exception as ex:  # noqa: BLE001
                    errors.append(str(ex))
            return errors

        def done(errors):
            self.refresh_list()
            if errors:
                self.dlg(messagebox.showwarning, APP, "\n".join(errors[:15]))

        self.run_task(task, done, "กำลังนำเข้า…")

    def set_folder_cover_to(self):
        """ตั้งรูป/วิดีโอที่เลือกเป็นภาพปกของโฟลเดอร์ที่เปิดอยู่"""
        sel = self.selected()
        if len(sel) != 1 or is_dir(sel[0]) or self.cur_folder is None or not self._guard():
            return
        try:
            self.vault.set_folder_cover(self.cur_folder, sel[0])
        except VaultError as ex:
            self.dlg(messagebox.showerror, APP, str(ex))
            return
        self.refresh_list()
        self.status_var.set("🖼 ตั้งเป็นภาพปกโฟลเดอร์แล้ว")

    def toggle_pin(self):
        """ปักหมุด / เลิกปักหมุดโฟลเดอร์ที่เลือก"""
        dsel = [x for x in self.selected() if is_dir(x)]
        if not dsel or len(dsel) != len(self.selected()) or not self._guard():
            return
        pin = not all(self.vault.folders().get(d, {}).get("pinned") for d in dsel)
        try:
            self.vault.set_folders_pinned(dsel, pin)
        except VaultError as ex:
            self.dlg(messagebox.showerror, APP, str(ex))
            return
        self.refresh_list()
        self.status_var.set("📌 ปักหมุดโฟลเดอร์ไว้บนสุดแล้ว" if pin else "เลิกปักหมุดแล้ว")

    def rename(self):
        sel = self.selected()
        if len(sel) != 1:
            return
        x = sel[0]
        old = self._item_name(x)
        new = self.dlg(simpledialog.askstring, "เปลี่ยนชื่อ", "ชื่อใหม่", initialvalue=old)
        if new and new.strip() and self._guard():
            try:
                if is_dir(x):
                    self.vault.rename_folder(x, new.strip())
                else:
                    self.vault.rename(x, new.strip())
            except VaultError as ex:
                self.dlg(messagebox.showerror, APP, str(ex))
                return
            self.refresh_list()

    def delete(self):
        sel = self.selected()
        if not sel:
            return
        dsel = [x for x in sel if is_dir(x)]
        fsel = [x for x in sel if not is_dir(x)]
        if dsel:
            total = len(self._expand(sel))
            msg = (f"ลบ {len(dsel)} โฟลเดอร์" + (f" และ {len(fsel)} ไฟล์" if fsel else "")
                   + f"\nรวมไฟล์ทั้งหมด {total} ไฟล์ (รวมทุกอย่างในโฟลเดอร์ย่อย)\n\nลบออกจากตู้ถาวร? กู้คืนไม่ได้")
        else:
            msg = f"ลบ {len(fsel)} ไฟล์ออกจากตู้ถาวร?\nกู้คืนไม่ได้"
        if not self.dlg(messagebox.askyesno, "ลบ", msg, icon="warning"):
            return
        if not self._guard():
            return
        self._stop_player()        # ปิดไฟล์ที่กำลังเล่นก่อนลบ

        def task(prog):
            return self.vault.delete_many(fsel, dsel, prog)

        def done(deleted):
            sel = set(deleted) | set(dsel)
            for f in sel:
                self.thumb_cache.pop(f, None)
                self.thumb_failed.discard(f)
            if self.viewer_open:
                i = self.viewer_list.index(self.viewer_fid) if self.viewer_fid in self.viewer_list else 0
                self.viewer_list = [f for f in self.viewer_list if f not in sel]
                if self.viewer_list:
                    self.items = [f for f in self.items if f not in sel]
                    self._viewer_go(self.viewer_list[min(i, len(self.viewer_list) - 1)])
                    return
                self.close_viewer()
                return
            self.sel.clear()
            self.refresh_list()

        self.run_task(task, done)

    def open_external(self, fid=None):
        if fid is None:
            sel = [x for x in self.selected() if not is_dir(x)]
            if len(sel) != 1:
                return
            fid = sel[0]
        e = self.vault.entries()[fid]
        if is_dangerous(e["name"]):
            self.dlg(messagebox.showwarning, "เปิดไม่ได้",
                     f"“{e['name']}” เป็นไฟล์โปรแกรม/สคริปต์ ซึ่งการ 'เปิด' คือการรันทันที\n"
                     "BestSpace ไม่เปิดไฟล์ประเภทนี้จากตู้ เพื่อกันโปรแกรมอันตรายที่แฝงมากับไฟล์ .bsx\n\n"
                     "ถ้ามั่นใจว่าปลอดภัย ใช้ ⇡ ส่งออก แล้วสแกนไวรัสก่อนเปิดเอง")
            return
        media_note = ("⚠ ไฟล์ประเภทนี้เปิดดูในแอปได้โดยไม่ทิ้งร่องรอย – แอปภายนอกมักสร้างภาพย่อ/"
                      "ประวัติไฟล์ล่าสุดของตัวเองไว้ในเครื่อง\n\n"
                      if file_kind(e) in ("image", "video") or is_audio(e) else "")
        if not self.dlg(messagebox.askyesno, "เปิดด้วยแอปภายนอก",
                        media_note +
                        "ไฟล์จะถูกถอดรหัสชั่วคราวในโฟลเดอร์ temp เพื่อให้แอปอื่นเปิดได้\n"
                        "และจะถูกเขียนทับ+ลบทันทีเมื่อล็อคหรือปิด BestSpace\n"
                        "(แก้ไขในแอปนั้นจะไม่ถูกบันทึกกลับเข้าตู้)\n\nดำเนินการต่อ?"):
            return
        if not self._guard():
            return
        # ชื่อไฟล์ชั่วคราวเป็นเลขสุ่ม (คงนามสกุลไว้ให้แอปเปิดถูก) → ชื่อจริงไม่ไปโผล่ใน
        # "ไฟล์ล่าสุด" ของแอปภายนอก และกันชื่อไฟล์อันตรายจากไฟล์ .bsx (path traversal)
        ext = "".join(ch for ch in Path(clean_name(e["name"])).suffix if ch.isalnum() or ch == ".")[:12]
        tmp_name = uuid.uuid4().hex[:12] + ext

        def task(_p):
            folder = Path(tempfile.mkdtemp(dir=ensure_private_dir(SESSION_TMP)))
            out = self.vault.decrypt_to(fid, folder / tmp_name)
            mark_from_internet(out)     # Office: Protected View + บล็อกมาโคร
            return out

        self.run_task(task, open_with_system, "กำลังถอดรหัสชั่วคราว…")

    def switch_vault(self):
        self.lock("ล็อคแล้ว – เลือกตู้ที่จะเปิด", after="browse")
        if not self.vault.is_unlocked and not self._restart_pending:   # เปิดใหม่แล้วค่อยเลือกตู้
            self.browse_vault()

    def browse_vault(self):
        """เลือกโฟลเดอร์ .bestspace (หรือโฟลเดอร์ที่มี .bestspace อยู่ข้างใน)"""
        if self.busy or self.vault.is_unlocked:
            return
        d = self.dlg(filedialog.askdirectory, title="เลือกโฟลเดอร์ .bestspace หรือโฟลเดอร์ที่มีตู้อยู่",
                     initialdir=str(self.vault.root.parent))
        if not d:
            return
        folder = Path(d)
        found = resolve_vault_dir(folder)
        if found is None:
            target = folder if folder.name == ".bestspace" else folder / ".bestspace"
            if target.exists() and any(target.iterdir()):
                self.dlg(messagebox.showerror, APP, f"{target}\nมีไฟล์อื่นอยู่และไม่ใช่ตู้ BestSpace")
                return
            if not self.dlg(messagebox.askyesno, "ไม่พบตู้",
                            f"ไม่พบตู้ BestSpace ในโฟลเดอร์นี้\n\nสร้างตู้ใหม่ที่\n{target}\nไหม?"):
                return
            found = target
        self.vault = self._new_vault(found)
        if self.vault.exists():
            save_vault_path(found)
            self.show_unlock()
        else:
            self.show_setup()

    def clear_cache(self):
        """ล้างภาพย่อ/รูปที่ถอดรหัสไว้ในหน่วยความจำ แล้วเขียนทับพื้นที่ว่าง (ตู้ยังเปิดอยู่)"""
        if self.busy:
            return
        self._wipe_decoded()
        self.thumb_cache = {}
        self.thumb_failed = set()
        self.thumb_tk = {}
        self.drawn = set()
        if self.viewer_open:
            self.close_viewer()

        def task(_p):
            gc.collect()
            scrub_heap()
            return True

        def done(_r):
            self._scrub_tcl()
            if self.canvas is not None:
                self.refresh_list()
            self.status_var.set("🧹 ล้างแคชและเขียนทับหน่วยความจำว่างแล้ว "
                                "(ภาพย่อจะถูกสร้างใหม่เมื่อเลื่อนดู)")

        self.run_task(task, done, "กำลังล้างแคช + เขียนทับหน่วยความจำ…")

    def clear_cache_dialog(self):
        """เลือกสิ่งที่จะล้าง: หน่วยความจำของแอป, ไฟล์ชั่วคราว, ร่องรอยในระบบ"""
        if self.busy:
            return
        top = tk.Toplevel(self.root)
        top.title("ล้างแคชและร่องรอย")
        top.configure(bg=C["bg"])
        top.transient(self.root)
        top.resizable(False, False)
        ttk.Label(top, text="🧹 ล้างแคชและร่องรอย", style="Title.TLabel",
                  font=("TkDefaultFont", 16, "bold")).pack(anchor="w", padx=18, pady=(14, 2))
        ttk.Label(top, text="ไฟล์ในตู้ไม่ถูกแตะต้อง – ล้างเฉพาะสำเนาที่ถอดรหัสแล้วและร่องรอยรอบๆ",
                  style="Muted.TLabel").pack(anchor="w", padx=18, pady=(0, 10))
        opts = []

        def opt(text, default, key, note=""):
            v = tk.BooleanVar(value=default)
            ttk.Checkbutton(top, text=text, variable=v).pack(anchor="w", padx=22, pady=2)
            if note:
                ttk.Label(top, text=note, style="Muted.TLabel", wraplength=470).pack(anchor="w", padx=46)
            opts.append((key, v))

        opt("ภาพย่อ/รูป/ข้อความที่ถอดรหัสค้างในหน่วยความจำ + เขียนทับหน่วยความจำว่าง", True, "mem")
        opt("ไฟล์ชั่วคราวที่ถอดรหัส (เปิดด้วยแอปภายนอก) + คลิปบอร์ด", True, "tmp")
        if sys.platform == "win32":
            opt("ประวัติหน้าต่าง 'เปิด/บันทึกไฟล์' ของ Windows", False, "win_dialog",
                "Windows จำชื่อไฟล์ที่เคยเลือก (รวมไฟล์ต้นฉบับที่นำเข้าตู้)")
            opt("รายการไฟล์ล่าสุด (Recent) และ Jump List ทั้งหมด", False, "win_recent",
                "ล้างของทุกโปรแกรม ไม่ใช่เฉพาะ BestSpace")
            opt("Thumbnail cache ของ Windows", False, "win_thumbs",
                "ภาพย่อของรูป/วิดีโอทุกไฟล์ที่เคยเห็นใน Explorer – แถบงานจะหายไปครู่หนึ่ง (รีสตาร์ท Explorer)")
        elif sys.platform == "darwin":
            opt("Quick Look cache ของ macOS", False, "mac_ql", "ภาพย่อของไฟล์ที่เคยดูใน Finder")
        else:
            opt("ภาพย่อทั้งหมดของระบบ (~/.cache/thumbnails)", False, "linux_thumbs",
                "รวมภาพย่อของไฟล์ต้นฉบับที่เคยเปิดดูก่อนนำเข้าตู้")
        opt("ล็อคและปิดแอปหลังล้าง", False, "quit",
            "ล้างหน่วยความจำได้หมดจดที่สุด – ระบบปฏิบัติการคืนหน่วยความจำทั้งหมดของแอป")
        res = {}

        def go():
            res.update({k: v.get() for k, v in opts})
            top.destroy()

        row = ttk.Frame(top)
        row.pack(fill="x", padx=18, pady=14)
        ttk.Button(row, text="ยกเลิก", command=top.destroy).pack(side="right")
        ttk.Button(row, text="ล้างเลย", style="Accent.TButton", command=go).pack(side="right", padx=6)
        top.bind("<Escape>", lambda _e: top.destroy())
        self._begin_dialog()
        try:
            top.wait_visibility()
            top.grab_set()
            self.root.wait_window(top)
        except tk.TclError:
            pass
        finally:
            locked = self._end_dialog()
        if locked or not res:
            return
        if res.get("win_thumbs"):
            if not self.dlg(messagebox.askyesno, "รีสตาร์ท Explorer",
                            "ต้องปิด Explorer ชั่วคราวเพื่อลบ thumbnail cache\n"
                            "(แถบงาน/หน้าต่างโฟลเดอร์จะหายไปแล้วกลับมาเอง)\n\nดำเนินการต่อ?"):
                res["win_thumbs"] = False
        self._run_clear(res)

    def _run_clear(self, res):
        if not self._guard():
            return
        if res.get("mem"):
            self._wipe_decoded()
            self.thumb_cache = {}
            self.thumb_failed = set()
            self.thumb_tk = {}
            self.drawn = set()
            if self.viewer_open:
                self.close_viewer()
        if res.get("tmp"):
            self._stop_player()
            self._clear_clipboard(force=True)

        def task(prog):
            report = []
            if res.get("tmp"):
                prog("ล้างไฟล์ชั่วคราว…")
                left = wipe_dir(SESSION_TMP)
                n = traces.clean_traces_under(SESSION_TMP)
                report.append("ไฟล์ชั่วคราว: ลบแล้ว" + (f" (ยังลบไม่ได้ {len(left)} ไฟล์ – แอปอื่นเปิดอยู่)" if left else "")
                              + (f", ร่องรอยในระบบ {n} รายการ" if n else ""))
                self._tmp_left = left
            if res.get("win_dialog"):
                report.append(f"ประวัติหน้าต่างเลือกไฟล์: ล้าง {traces.clear_win_dialog_history()} ชุด")
            if res.get("win_recent"):
                report.append(f"ไฟล์ล่าสุด/Jump List: ลบ {traces.clear_win_recent_all()} รายการ")
            if res.get("win_thumbs"):
                done_, locked_ = traces.clear_win_thumbcache(restart_explorer=True)
                report.append(f"Thumbnail cache: ลบ {done_} ไฟล์" + (f" (ลบไม่ได้ {locked_})" if locked_ else ""))
            if res.get("mac_ql"):
                report.append("Quick Look cache: " + ("ล้างแล้ว" if traces.clear_mac_quicklook() else "ล้างไม่สำเร็จ"))
            if res.get("linux_thumbs"):
                report.append(f"ภาพย่อของระบบ: ลบ {traces.clean_all_thumbnails()} ไฟล์")
            if res.get("mem"):
                prog("เขียนทับหน่วยความจำว่าง…")
                gc.collect()
                scrub_heap()
                report.append("หน่วยความจำ: ล้างภาพย่อ/รูปที่ถอดรหัส และเขียนทับพื้นที่ว่างแล้ว")
            return report

        def done(report):
            if res.get("mem"):
                self._scrub_tcl()
            if res.get("quit"):
                self.on_close()
                return
            if self.canvas is not None:
                self.refresh_list()
            self.dlg(messagebox.showinfo, "ล้างแคชและร่องรอย", "\n".join("✓ " + r for r in report) or "ไม่ได้เลือกอะไร")

        self.run_task(task, done, "กำลังล้าง…")

    def backup(self):
        d = self.dlg(filedialog.askdirectory,
                     title="เลือกที่สำรองตู้ (เช่น โฟลเดอร์คลาวด์) – ไฟล์ยังเข้ารหัสทั้งหมด")
        if not d or not self._guard():
            return
        def task(prog):
            def cb(i, n, done, total):
                prog.check()                       # ยกเลิก = ลบโฟลเดอร์สำรองที่ยังไม่เสร็จทิ้ง
                if prog.job is None:
                    prog.start("กำลังสำรองตู้ (+ ตรวจอ่านกลับ)", n, total)
                prog.job.absolute(i, done)
            return self.vault.backup(d, progress=cb)

        self.run_task(task,
                      lambda t: self.dlg(messagebox.showinfo, "สำรองข้อมูล",
                                         f"สำรองเสร็จ:\n{t}\n\nกู้คืน: เปลี่ยนชื่อโฟลเดอร์นี้เป็น .bestspace\n"
                                         "แล้วกด 📂 เลือกตู้ ชี้ไปที่โฟลเดอร์นั้น "
                                         "แล้วเปิดด้วยรหัสผ่านหลักตอนสำรอง"
                                         + ("\n\n🔑 ตู้นี้ใช้ไฟล์กุญแจ: ไฟล์สำรองนี้ไม่มีกุญแจอยู่ข้างใน "
                                            "(ตั้งใจ) – เก็บไฟล์กุญแจสำรองไว้คนละที่"
                                            if self.vault.needs_keyfile() else "")),
                      "กำลังสำรองตู้…")

    def _lockout_blocked(self, title) -> bool:
        """ใส่รหัสผิดถี่เกินไป (รวมการเดาผ่านหน้าเปลี่ยนรหัส/เพิ่มไฟล์กุญแจ) → ห้ามลองจนครบเวลา"""
        left = Lockout(self.vault).wait_left()
        if left > 0:
            self.dlg(messagebox.showerror, title, f"ใส่รหัสผ่านผิดหลายครั้ง – รออีก {fmt_wait(left)} แล้วลองใหม่")
            return True
        return False

    def _wrong_in_session(self, title):
        """รหัสผิดระหว่างเปิดตู้อยู่ = นับรวมกับหน้าปลดล็อค (กันคนที่เข้าถึงเครื่องตอนเปิดตู้ค้างไว้มาเดารหัส)"""
        lo = Lockout(self.vault)
        st = lo.failed()
        left = lo.wait_left()
        self.dlg(messagebox.showerror, title, "รหัสผ่านปัจจุบันไม่ถูกต้อง" +
                 (f"\nใส่ผิด {st['fails']} ครั้ง – ต้องรอ {fmt_wait(left)}" if left > 0
                  else "\n(นับรวมกับการใส่รหัสผิดที่หน้าปลดล็อค)"))

    # ---------------------------------------------------------- ตู้หลอก
    def _open_fake(self, pw):
        if not (FAKE_DIR / "vault.json").exists():
            return None
        fv = self._new_vault(FAKE_DIR)
        try:
            fv.unlock(pw)
        except Exception:  # noqa: BLE001
            return None
        return fv

    def fake_vault_menu(self):
        if self.fake_session or not self.vault.is_unlocked or self.busy:
            return
        intro = ("ตู้หลอกเป็นพื้นที่แยกต่างหาก เปิดได้จากหน้าใส่รหัสของทุกตู้ ด้วย \"รหัสตู้หลอก\"\n\n"
                 "• หน้าตาและการใช้งานเหมือนตู้จริง เพิ่ม/เปิด/ลบไฟล์ได้จริง (เข้ารหัสเหมือนกัน)\n"
                 f"• เก็บในโฟลเดอร์ข้อมูลโปรแกรมของผู้ใช้นี้ ({FAKE_DIR.parent.parent})\n"
                 "  ไม่อยู่ในโฟลเดอร์ตู้ จะไม่ถูกสำรอง/ซิงก์ไปกับตู้จริง\n"
                 "• ใช้ตอนถูกบังคับให้เปิดตู้ – ใส่รหัสตู้หลอกแทนรหัสจริง")
        if (FAKE_DIR / "vault.json").exists():
            c = self.dlg(messagebox.askyesnocancel, "🎭 ตู้หลอก",
                         intro + "\n\nมีตู้หลอกอยู่แล้ว\n\nYes = ตั้งรหัสใหม่ (ล้างข้อมูลตู้หลอกเดิม)\nNo = ลบตู้หลอก")
            if c is None:
                return
            if not c:
                if self.dlg(messagebox.askyesno, "ลบตู้หลอก", "ลบตู้หลอกและไฟล์ทั้งหมดในตู้หลอก (เขียนทับก่อนลบ)?",
                            icon="warning"):
                    self.run_task(lambda _p: wipe_dir(FAKE_DIR.parent),
                                  lambda _r: self.status_var.set("ลบตู้หลอกแล้ว"), "กำลังลบตู้หลอก…")
                return
        elif not self.dlg(messagebox.askokcancel, "🎭 ตู้หลอก", intro):
            return
        pw = self.ask_password("รหัสตู้หลอก", "รหัสตู้หลอก (ต้องไม่ใช่รหัสจริง)", confirm=True)
        if not pw or not self._guard():
            return
        real_root = self.vault.root

        def task(_p):
            v = self._new_vault(real_root)
            try:
                v.unlock(pw)
                return "same"
            except Exception:  # noqa: BLE001
                pass
            finally:
                v.lock()
            wipe_dir(FAKE_DIR.parent)
            fv = self._new_vault(FAKE_DIR)
            fv.create(pw)
            fv.lock()
            return "ok"

        def done(r):
            if r == "same":
                self.dlg(messagebox.showwarning, "รหัสตู้หลอก", "รหัสนี้เป็นรหัสของตู้นี้ – ตั้งรหัสตู้หลอกให้ต่างจากรหัสจริง")
                return
            self.dlg(messagebox.showinfo, "🎭 ตู้หลอก",
                     "ตั้งรหัสตู้หลอกแล้ว\n\nล็อคแล้วใส่รหัสตู้หลอกที่หน้าใส่รหัส (ตู้ไหนก็ได้) จะเข้าตู้หลอก\n"
                     "ถ้าตู้ที่เลือกอยู่ใช้รหัสเดียวกัน จะเปิดตู้จริงก่อน")

        self.run_task(task, done, "กำลังสร้างตู้หลอก…")

    def change_password(self):
        if self._lockout_blocked("เปลี่ยนรหัส"):
            return
        old = self.ask_password("เปลี่ยนรหัส", "รหัสผ่านปัจจุบัน")
        if not old:
            return
        new = self.ask_password("เปลี่ยนรหัส", "รหัสผ่านใหม่", confirm=True)
        if not new or not self._guard() or self._lockout_blocked("เปลี่ยนรหัส"):
            return

        def task(_p):
            try:
                self.vault.change_password(old, new)
            except WrongPassword:
                return False
            return True

        def done(ok):
            if not ok:
                self._wrong_in_session("เปลี่ยนรหัส")
                return
            self.dlg(messagebox.showinfo, "เปลี่ยนรหัส",
                     "เปลี่ยนรหัสผ่านแล้ว\n\n• master key ถูกเปลี่ยนใหม่ และ vault.json / index.enc เดิมถูกเขียนทับก่อนแทนที่\n"
                     "• สำเนาตู้ที่เคยสำรอง/ซิงก์ไว้ก่อนหน้านี้ ยังเปิดได้ด้วยรหัสเดิม – ถ้ารหัสเดิมรั่ว ให้ลบสำเนาเก่าเหล่านั้นด้วย\n"
                     "• ถ้าเปิดตู้นี้อยู่บนเครื่องอื่น เครื่องนั้นต้องล็อคแล้วเปิดใหม่ด้วยรหัสใหม่")

        self.run_task(task, done, "กำลังเปลี่ยนรหัส + หมุน master key…")


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
