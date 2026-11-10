"""
BestSpace core – ตู้เซฟไฟล์เข้ารหัส AES-256-GCM

โครงสร้างตู้ (ค่าเริ่มต้น ~/.bestspace):
    vault.json        พารามิเตอร์ KDF + master key ที่ถูกห่อ (wrap) ด้วยรหัสผ่าน
    index.enc         รายชื่อไฟล์/ชื่อจริง/คีย์ของแต่ละไฟล์ + โฟลเดอร์ (เข้ารหัสด้วย master key)
                      โฟลเดอร์เป็นข้อมูลในดัชนีเท่านั้น บนดิสก์ไม่มีโฟลเดอร์จริง ไม่รั่วชื่อ
    files/<id>.bsf    เนื้อไฟล์ที่เข้ารหัส ชื่อไฟล์เป็นเลขสุ่ม ไม่บอกอะไรเลย
    files/<id>.bst    ภาพย่อสำหรับแกลเลอรี (เข้ารหัสด้วยคีย์ของไฟล์นั้น)

คีย์ของแต่ละไฟล์ในดัชนีถูก "ห่อ" (เข้ารหัส) ด้วย master key อีกชั้น → ต่อให้ข้อความดัชนี
หลงเหลือในหน่วยความจำหลังล็อค ก็ไม่มีคีย์ไฟล์ตัวจริงอยู่ในนั้น (คลายห่อเฉพาะตอนใช้แล้วล้างทิ้ง)

การเข้ารหัส:
    - รหัสผ่าน -> scrypt (N=2^17, r=8, p=1) -> KEK 256 บิต
    - KEK ห่อ master key 256 บิตแบบสุ่ม (AES-256-GCM)
    - แต่ละไฟล์มีคีย์สุ่มของตัวเอง 256 บิต
    - เนื้อไฟล์เข้ารหัสเป็นก้อนละ 1 MiB ด้วย AES-256-GCM
      AAD ผูก file-id + ลำดับก้อน + ธงก้อนสุดท้าย กันสลับ/ตัด/ต่อก้อน
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import io
import json
import mimetypes
import os
import shutil
import stat
import struct
import sys
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FILE_MAGIC = b"BSF1"
INDEX_MAGIC = b"BSI1"
SHARE_MAGIC = b"BSX1"
THUMB_MAGIC = b"BST1"
CHUNK_SIZE = 1024 * 1024
TAG_LEN = 16
KDF_DEFAULT = {"name": "scrypt", "n": 2 ** 17, "r": 8, "p": 1}

Progress = Optional[Callable[[str], None]]


class VaultError(Exception):
    pass


class WrongPassword(VaultError):
    pass


class RemoteRekey(VaultError):
    """ตู้ถูกเปลี่ยนรหัสผ่านจากเครื่องอื่นระหว่างที่เครื่องนี้เปิดอยู่"""
    pass


class KeyfileError(VaultError):
    """ตู้นี้ต้องใช้ไฟล์กุญแจ แต่ไม่พบไฟล์ที่ตรงกัน"""
    pass


class CorruptData(VaultError):
    pass


# ---------------------------------------------------------------- helpers
def b64e(b) -> str:
    return base64.b64encode(bytes(b)).decode("ascii")


def b64d(s: str) -> bytes:
    return base64.b64decode(s)


def wipe(buf) -> None:
    """เขียนทับคีย์ในหน่วยความจำ (best effort – Python ไม่รับประกัน 100%)"""
    if isinstance(buf, bytearray):
        buf[:] = b"\x00" * len(buf)


def derive_key(password: str, salt: bytes, params: dict) -> bytearray:
    n, r, p = int(params["n"]), int(params["r"]), int(params["p"])
    # ตรวจพารามิเตอร์ กันไฟล์ .bsx ปลอมที่ตั้งค่าให้กินแรมจนเครื่องค้าง
    if params.get("name") != "scrypt" or n < 2 ** 14 or n > 2 ** 20 or n & (n - 1):
        raise CorruptData("พารามิเตอร์ KDF ไม่ถูกต้อง")
    if not (1 <= r <= 16 and 1 <= p <= 4) or len(salt) < 16:
        raise CorruptData("พารามิเตอร์ KDF ไม่ถูกต้อง")
    if 128 * n * r > 512 * 1024 * 1024:       # กันไฟล์ .bsx สั่งให้ใช้แรมหลาย GB จนเครื่องค้าง
        raise CorruptData("พารามิเตอร์ KDF ใช้หน่วยความจำมากเกินไป")
    kdf = Scrypt(salt=salt, length=32, n=n, r=r, p=p)
    return bytearray(kdf.derive(password.encode("utf-8")))


def fsync_dir(d) -> None:
    """ให้การ rename ถูกบันทึกถาวร (Linux/mac) – กันไฟดับแล้วดัชนีย้อนกลับไปเวอร์ชันเก่า"""
    if os.name != "posix":
        return
    try:
        fd = os.open(str(d), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)


_NAME_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"


def _random_name(n: int) -> str:
    return "".join(_NAME_CHARS[b % len(_NAME_CHARS)] for b in os.urandom(max(1, n)))


def secure_delete(path) -> None:
    """ลบแบบทำลายทิ้ง:
    1) เขียนทับเนื้อไฟล์ด้วยข้อมูลสุ่ม + fsync   2) ตัดขนาดเป็น 0
    3) เปลี่ยนชื่อเป็นชื่อสุ่มความยาวเท่าเดิม 3 รอบ (ลบชื่อจริงออกจาก directory entry / MFT)
    4) ลบ + fsync โฟลเดอร์
    ไม่ตาม symlink (กันถูกหลอกให้ไปเขียนทับไฟล์อื่น)
    ข้อจำกัด: SSD (wear-leveling), ระบบไฟล์ copy-on-write (APFS/btrfs/ZFS), snapshot/ประวัติเวอร์ชัน
    อาจยังเก็บข้อมูลเก่า – ดู wipe_reliability()"""
    path = Path(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode):          # symlink / อื่นๆ: ลบแค่ตัวลิงก์
        path.unlink(missing_ok=True)
        return
    cur = path
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "r+b") as f:
            left = os.fstat(f.fileno()).st_size
            while left > 0:
                n = min(left, CHUNK_SIZE)
                f.write(os.urandom(n))
                left -= n
            f.flush()
            os.fsync(f.fileno())
            f.truncate(0)
            f.flush()
            os.fsync(f.fileno())
        for _ in range(3):                     # ทับชื่อเดิมในโครงสร้างโฟลเดอร์
            nxt = cur.with_name(_random_name(len(path.name)))
            if os.path.lexists(nxt):
                continue
            try:
                os.rename(cur, nxt)
                cur = nxt
                fsync_dir(cur.parent)
            except OSError:
                break
    finally:
        cur.unlink(missing_ok=True)
        fsync_dir(cur.parent)


def overwrite_in_place(path) -> bool:
    """เขียนทับเนื้อไฟล์ทั้งไฟล์ด้วยข้อมูลสุ่ม + fsync (ไฟล์ยังอยู่ ขนาดเท่าเดิม) ไม่ตาม symlink"""
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        with os.fdopen(fd, "r+b") as f:
            left = os.fstat(f.fileno()).st_size
            while left > 0:
                n = min(left, CHUNK_SIZE)
                f.write(os.urandom(n))
                left -= n
            f.flush()
            os.fsync(f.fileno())
        return True
    except OSError:
        return False


def replace_secure(path: Path, data: bytes) -> None:
    """แทนที่ไฟล์สำคัญ (vault.json) แบบกันไฟดับ + เขียนทับของเดิมก่อน:
    เขียน .tmp → fsync → เขียนทับเนื้อไฟล์เดิมด้วยข้อมูลสุ่ม → rename .tmp ทับ
    (ถ้าไฟดับหลังเขียนทับ ก่อน rename → Vault.meta() กู้จาก .tmp ให้)"""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if path.exists():
        overwrite_in_place(path)
    os.replace(tmp, path)
    fsync_dir(path.parent)


def verify_file(path, digest: bytes, size: int) -> None:
    """อ่านไฟล์ที่เพิ่งเขียนกลับมาเทียบ SHA-256 + ขนาด – ไม่ตรง = CorruptData"""
    h = hashlib.sha256()
    m = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK_SIZE)
            if not b:
                break
            h.update(b)
            m += len(b)
    if m != size or not hmac.compare_digest(h.digest(), digest):
        raise CorruptData(f"ไฟล์ที่เขียนไม่ตรงกับต้นฉบับ (เขียน {size} ไบต์ อ่านกลับได้ {m} ไบต์)")


class _HashReader:
    """อ่านต่อจากไฟล์ต้นฉบับพร้อมคำนวณ SHA-256 (ไว้ตรวจสำเนาที่เข้ารหัสก่อนลบต้นฉบับ)"""

    def __init__(self, f):
        self._f = f
        self.h = hashlib.sha256()

    def read(self, n=-1) -> bytes:
        b = self._f.read(n)
        self.h.update(b)
        return b


class _CountReader:
    """อ่านต่อพร้อมนับไบต์ (แถบความคืบหน้าระดับไบต์)"""

    def __init__(self, f, cb):
        self._f = f
        self._cb = cb
        self.n = 0

    def read(self, n=-1) -> bytes:
        b = self._f.read(n)
        if b:
            self.n += len(b)
            self._cb(self.n)
        return b


def part_name() -> str:
    """ชื่อไฟล์ชั่วคราวระหว่างเขียน: ไม่บอกชื่อจริง ขึ้นต้นด้วยจุด (ซ่อนบน Linux/mac, แกลเลอรีไม่สแกน)"""
    return f".bestspace-{uuid.uuid4().hex[:12]}.part"


class Journal:
    """บันทึกงานที่กำลังเขียนไฟล์ (นำเข้า/ส่งออก/สำรอง) ลงดิสก์ก่อนเริ่มเขียน
    ถ้าถูกขัดจังหวะ (ปิดโปรแกรม/ไฟดับ/แครช) ครั้งหน้าจะเก็บกวาดไฟล์ที่เขียนไม่ครบให้:
      vfid   ไฟล์ใหม่ในตู้ที่ยังไม่ได้บันทึกลงดัชนี → ลบ (ตอนปลดล็อค)
      out    ไฟล์ส่งออกที่ยังเขียน/ตรวจไม่เสร็จ (ชื่อชั่วคราว) → เขียนทับ+ลบ (ตอนเปิดโปรแกรม)
      outdir โฟลเดอร์สำรองตู้ที่ยังไม่เสร็จ → ลบทั้งโฟลเดอร์
    เก็บเฉพาะ path ชั่วคราว/รหัสไฟล์ ไม่มีชื่อไฟล์จริง"""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = __import__("threading").Lock()

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text("utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path, json.dumps(d).encode())

    @staticmethod
    def other_running(e: dict) -> bool:
        """งานนี้เป็นของโปรแกรมอีกตัวที่ยังเปิดอยู่ (เปิดซ้อน 2 หน้าต่าง) → ห้ามเก็บกวาด"""
        pid = e.get("pid")
        if not isinstance(pid, int) or pid == os.getpid() or pid <= 0:
            return False
        try:
            if sys.platform == "win32":
                import ctypes
                k = ctypes.windll.kernel32
                h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
                if not h:
                    return False
                code = ctypes.c_ulong()
                ok = k.GetExitCodeProcess(h, ctypes.byref(code))
                k.CloseHandle(h)
                return bool(ok) and code.value == 259          # STILL_ACTIVE
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except Exception:  # noqa: BLE001
            return False

    def add(self, **entry) -> str:
        tok = uuid.uuid4().hex[:16]
        entry.setdefault("pid", os.getpid())
        with self._lock:
            d = self._load()
            d[tok] = entry
            self._save(d)
        return tok

    def remove(self, tok) -> None:
        if not tok:
            return
        with self._lock:
            d = self._load()
            if d.pop(tok, None) is not None:
                self._save(d)

    def entries(self) -> dict:
        with self._lock:
            return self._load()

    def cleanup_outputs(self) -> int:
        """ลบไฟล์/โฟลเดอร์ส่งออกที่ค้างจากงานที่ถูกขัดจังหวะ → จำนวนที่ลบได้ (ลบไม่ได้ = เก็บไว้ลองครั้งหน้า)"""
        n = 0
        for tok, e in self.entries().items():
            kind, p = e.get("k"), e.get("p")
            if kind not in ("out", "outdir") or not p or self.other_running(e):
                continue
            try:
                if kind == "out":
                    if os.path.lexists(p):
                        secure_delete(p)
                        n += 1
                elif os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p)          # สำรองตู้ = ข้อมูลเข้ารหัสอยู่แล้ว ลบธรรมดาพอ
                    n += 1
            except OSError:
                continue
            self.remove(tok)
        return n


def wipe_reliability(path) -> list:
    """คำเตือนว่าการเขียนทับบนดิสก์นี้อาจไม่ลบข้อมูลเก่าจริง"""
    notes = []
    p = os.path.abspath(str(path))
    if sys.platform == "darwin":
        notes.append("macOS (APFS) เขียนข้อมูลใหม่ลงตำแหน่งใหม่เสมอ และ Time Machine/snapshot อาจเก็บสำเนาไว้")
    elif sys.platform.startswith("linux"):
        best, fstype = "", ""
        try:
            with open("/proc/self/mounts") as m:
                for line in m:
                    parts = line.split()
                    mp = parts[1].replace("\\040", " ")
                    if (p == mp or p.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
                        best, fstype = mp, parts[2]
        except OSError:
            pass
        if fstype in ("btrfs", "zfs", "bcachefs", "f2fs", "nilfs2"):
            notes.append(f"ระบบไฟล์ {fstype} เป็นแบบ copy-on-write/log – การเขียนทับไม่ทับข้อมูลเดิม และ snapshot อาจเก็บสำเนาไว้")
    elif os.name == "nt":
        notes.append("Windows อาจเก็บสำเนาไว้ใน System Restore/Volume Shadow Copy และ File History")
    notes.append("ถ้าเป็น SSD: ตัวควบคุมดิสก์อาจเก็บข้อมูลเก่าไว้ (wear-leveling) – เปิด BitLocker/FileVault/LUKS ทั้งดิสก์คือทางที่แน่นอน")
    return notes


def clean_name(name) -> str:
    """ชื่อไฟล์ที่ปลอดภัย: ตัด path / ตัวอักษรควบคุม ออก (กัน path traversal จากไฟล์ .bsx)"""
    name = str(name).replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32 and ch not in '<>:"|?*').strip(" .")
    return name[:255] or "file"


class _MemReader:
    """อ่าน bytes/bytearray เป็น stream โดยไม่ก๊อปทั้งก้อน (ให้ encrypt_stream อ่านทีละก้อน)"""

    def __init__(self, buf):
        self._mv = memoryview(buf)
        self._pos = 0

    def read(self, n=-1) -> bytes:
        end = len(self._mv) if n is None or n < 0 else min(len(self._mv), self._pos + n)
        out = bytes(self._mv[self._pos:end])
        self._pos = end
        return out


# ---------------------------------------------------------- stream cipher
def _aad(file_id: bytes, idx: int, final: bool) -> bytes:
    return FILE_MAGIC + file_id + struct.pack(">IB", idx, 1 if final else 0)


def encrypt_stream(key, fin, fout, file_id: bytes, total: int = 0, progress: Progress = None) -> int:
    aes = AESGCM(bytes(key))
    prefix = os.urandom(8)
    fout.write(FILE_MAGIC + prefix)
    idx, done = 0, 0
    cur = fin.read(CHUNK_SIZE)
    while True:
        nxt = fin.read(CHUNK_SIZE)
        final = len(nxt) == 0
        if idx >= 0xFFFFFFFF:
            raise VaultError("ไฟล์ใหญ่เกินไป")
        ct = aes.encrypt(prefix + struct.pack(">I", idx), cur, _aad(file_id, idx, final))
        fout.write(struct.pack(">I", len(ct)))
        fout.write(ct)
        done += len(cur)
        if progress and total:
            progress(f"{min(100, done * 100 // total)}%")
        if final:
            return done                      # จำนวนไบต์ที่เข้ารหัสจริง
        cur, idx = nxt, idx + 1


def decrypt_stream(key, fin, file_id: bytes, write: Callable[[bytes], None]) -> None:
    """อ่านจากตำแหน่งปัจจุบันของ fin ไปจนจบไฟล์ ถ้าข้อมูลถูกแก้/ตัด จะ raise CorruptData"""
    aes = AESGCM(bytes(key))
    start = fin.tell()
    fin.seek(0, 2)
    end = fin.tell()
    fin.seek(start)
    hdr = fin.read(12)
    if len(hdr) != 12 or hdr[:4] != FILE_MAGIC:
        raise CorruptData("ไม่ใช่ไฟล์ BestSpace")
    prefix, idx = hdr[4:], 0
    while True:
        lb = fin.read(4)
        if len(lb) != 4:
            raise CorruptData("ไฟล์ถูกตัดหรือเสียหาย")
        (n,) = struct.unpack(">I", lb)
        if n < TAG_LEN or n > CHUNK_SIZE + TAG_LEN:
            raise CorruptData("ไฟล์เสียหาย")
        ct = fin.read(n)
        if len(ct) != n:
            raise CorruptData("ไฟล์ถูกตัดหรือเสียหาย")
        final = fin.tell() == end
        try:
            pt = aes.decrypt(prefix + struct.pack(">I", idx), ct, _aad(file_id, idx, final))
        except InvalidTag:
            raise CorruptData("ตรวจสอบความถูกต้องไม่ผ่าน (ไฟล์ถูกแก้ไขหรือเสียหาย)")
        write(pt)
        if final:
            return
        idx += 1


class DecryptedReader(io.RawIOBase):
    """อ่านไฟล์ในตู้แบบสุ่มตำแหน่งได้ (seek) โดยถอดรหัสทีละก้อน 1 MiB ในหน่วยความจำ
    ไม่ต้องถอดรหัสทั้งไฟล์ และไม่มีข้อมูลถอดรหัสลงดิสก์ – ใช้กับ ffmpeg/PyAV อ่านวิดีโอ"""
    REC = 4 + CHUNK_SIZE + TAG_LEN

    def __init__(self, path, key, file_id: bytes, size: int):
        super().__init__()
        self._f = open(path, "rb")
        hdr = self._f.read(12)
        if len(hdr) != 12 or hdr[:4] != FILE_MAGIC:
            self._f.close()
            raise CorruptData("ไม่ใช่ไฟล์ BestSpace")
        self._aes = AESGCM(bytes(key))
        self._prefix = hdr[4:]
        self._id = file_id
        self.size = size
        self._n = max(1, -(-size // CHUNK_SIZE))
        self._pos = 0
        self._ci = -1
        self._cd = b""

    def readable(self):
        return True

    def seekable(self):
        return True

    def _chunk(self, i: int) -> bytes:
        if i == self._ci:
            return self._cd
        self._f.seek(12 + i * self.REC)
        lb = self._f.read(4)
        want = min(CHUNK_SIZE, self.size - i * CHUNK_SIZE) + TAG_LEN
        if len(lb) != 4 or struct.unpack(">I", lb)[0] != want:
            raise CorruptData("ไฟล์ถูกตัดหรือเสียหาย")
        ct = self._f.read(want)
        try:
            pt = self._aes.decrypt(self._prefix + struct.pack(">I", i), ct,
                                   _aad(self._id, i, i == self._n - 1))
        except InvalidTag:
            raise CorruptData("ตรวจสอบความถูกต้องไม่ผ่าน (ไฟล์ถูกแก้ไขหรือเสียหาย)")
        self._ci, self._cd = i, pt
        return pt

    def readinto(self, b) -> int:
        mv = memoryview(b).cast("B")
        got = 0
        while got < len(mv) and self._pos < self.size:
            i, off = divmod(self._pos, CHUNK_SIZE)
            d = self._chunk(i)
            k = min(len(mv) - got, len(d) - off)
            mv[got:got + k] = d[off:off + k]
            got += k
            self._pos += k
        return got

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._pos, 2: self.size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def tell(self) -> int:
        return self._pos

    def close(self):
        if not self.closed:
            self._f.close()
            self._cd = b""
        super().close()


# ------------------------------------------------------------------ keyfile
# ไฟล์กุญแจประจำเครื่อง: ความลับสุ่ม 256 บิต ผสมกับรหัสผ่าน → ต้องมีทั้งสองอย่างจึงเปิดตู้ได้
# คนที่ได้ไปแค่โฟลเดอร์ .bestspace เดารหัสผ่านอย่างเดียวไม่ได้ (ต้องเดาอีก 2^256 แบบ)
KEYFILE_MAGIC = "BESTSPACE-KEY-v1"
KEYFILE_GLOB = "bestspace*.key"


def keyfile_fp(secret: bytes) -> str:
    """ลายนิ้วมือของกุญแจ (เก็บใน vault.json ไว้หาไฟล์ที่ตรง) – ย้อนกลับเป็นกุญแจไม่ได้"""
    import hashlib
    return hashlib.sha256(b"bestspace-keyfile-fp" + bytes(secret)).hexdigest()[:16]


def read_keyfile(path) -> Optional[bytes]:
    try:
        lines = [x.strip() for x in Path(path).read_text("utf-8").splitlines()
                 if x.strip() and not x.strip().startswith("#")]
        if len(lines) >= 2 and lines[0] == KEYFILE_MAGIC:
            secret = base64.b64decode(lines[1], validate=True)
            if len(secret) == 32:
                return secret
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return None


def write_keyfile(path, secret: bytes) -> Path:
    """เขียนไฟล์กุญแจใหม่ (ไม่ทับไฟล์เดิม, สิทธิ์เจ้าของเท่านั้น)"""
    path = Path(path)
    data = f"{KEYFILE_MAGIC}\n{b64e(secret)}\n# fingerprint {keyfile_fp(secret)}\n" \
           "# อย่าเก็บไฟล์นี้ไว้ที่เดียวกับโฟลเดอร์ .bestspace หรือไฟล์สำรองของตู้\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
        f.write(data.encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    fsync_dir(path.parent)
    return path


def find_keyfile(key_dir, fp: str) -> Optional[bytes]:
    """หาไฟล์กุญแจที่ลายนิ้วมือตรง ในโฟลเดอร์ key_dir (bestspace.key, bestspace-xxxx.key ...)"""
    if key_dir is None:
        return None
    try:
        cands = sorted(Path(key_dir).glob(KEYFILE_GLOB))
    except OSError:
        return None
    for p in cands:
        sec = read_keyfile(p)
        if sec is not None and keyfile_fp(sec) == fp:
            return sec
    return None


def install_keyfile(key_dir, secret: bytes) -> Path:
    """วางกุญแจลง key_dir โดยไม่ทับกุญแจอื่น (ชื่อ bestspace.key หรือ bestspace-<fp>.key)"""
    key_dir = Path(key_dir)
    fp = keyfile_fp(secret)
    if find_keyfile(key_dir, fp) is not None:
        for p in key_dir.glob(KEYFILE_GLOB):
            if read_keyfile(p) == bytes(secret):
                return p
    main = key_dir / "bestspace.key"
    target = main if not main.exists() else key_dir / f"bestspace-{fp}.key"
    return write_keyfile(target, secret)


def _mix_keyfile(kek: bytearray, secret: Optional[bytes]) -> bytearray:
    if secret is None:
        return kek
    out = bytearray(HKDF(algorithm=hashes.SHA256(), length=32, salt=b"bestspace-keyfile-v1",
                         info=b"kek").derive(bytes(kek) + bytes(secret)))
    wipe(kek)
    return out


# ------------------------------------------------------------------ ใช้หลายเครื่อง / คลาวด์
TOMBSTONE_KEEP = 20000             # จำรายการที่ถูกลบไว้กี่รายการ (กันไฟล์ที่ลบแล้วโผล่กลับตอนรวม)
SESSION_STALE = 300                # ป้าย "กำลังเปิด" เก่ากว่านี้ (วินาที) = ถือว่าเครื่องนั้นปิดไปแล้ว


def merge_index(mine: dict, other: dict):
    """รวมดัชนี 2 ชุด (ของเรา + ที่เครื่องอื่น/คลาวด์เขียนไว้)
    • รายการที่มีทั้งสองฝั่ง → ใช้ของเรา  • รายการที่อีกฝั่งเพิ่ม → รับเข้ามา
    • รายการที่ฝั่งใดฝั่งหนึ่งลบ (tombstone) → ลบ  คืน (ดัชนีใหม่, จำนวนรายการที่ได้เพิ่มมา)"""
    tomb = dict(other.get("tombstones", {}))
    for k, t in mine.get("tombstones", {}).items():
        tomb[k] = max(t, tomb.get(k, 0))
    files = {**other.get("files", {}), **mine.get("files", {})}
    dirs = {**other.get("folders", {}), **mine.get("folders", {})}
    files = {k: v for k, v in files.items() if k not in tomb}
    dirs = {k: v for k, v in dirs.items() if k not in tomb}
    gained = len(set(files) - set(mine.get("files", {}))) + len(set(dirs) - set(mine.get("folders", {})))
    if len(tomb) > TOMBSTONE_KEEP:
        tomb = dict(sorted(tomb.items(), key=lambda kv: -kv[1])[:TOMBSTONE_KEEP])
    out = dict(mine)
    out.update(files=files, folders=dirs, tombstones=tomb)
    _merge_gen(out, other)
    return out, gained


def _gen_of(index: dict) -> int:
    g = index.get("gen")
    return g if isinstance(g, int) and g >= 0 else 0


def _merge_gen(out: dict, other: dict) -> None:
    """เลขรุ่นดัชนีหลังรวม = ค่าที่สูงกว่า • รหัสตู้ (vid) เลือกแบบเดียวกันทุกเครื่อง"""
    out["gen"] = max(_gen_of(out), _gen_of(other))
    ov = other.get("vid")
    if isinstance(ov, str) and (not isinstance(out.get("vid"), str) or ov < out["vid"]):
        out["vid"] = ov


class GenStore:
    """เลขรุ่นดัชนีล่าสุดที่เครื่องนี้เคยเห็น (vid → gen) เก็บนอกตู้ ในเครื่อง
    ใช้ตรวจว่าคลาวด์/คนอื่นย้อนตู้กลับเป็นเวอร์ชันเก่าหรือไม่ – ไม่มีข้อมูลลับ (มีแค่รหัสสุ่ม + ตัวเลข)"""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text("utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, vid: str) -> Optional[int]:
        g = self._load().get(vid)
        return g if isinstance(g, int) else None

    def put(self, vid: str, gen: int) -> None:
        d = self._load()
        if d.get(vid) == gen:
            return
        d[vid] = gen
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path, json.dumps(d).encode())


_CANON_BLOB = re.compile(r"^[0-9a-f]{32}\.(bsf|bst)$")


def conflict_kind(name: str):
    """ชื่อไฟล์แบบที่โปรแกรมซิงค์สร้างตอนขัดแย้ง เช่น
    index (1).enc • index (PC's conflicted copy).enc • index-DESKTOP-AB12.enc • index.sync-conflict-….enc"""
    low = name.lower()
    if low.endswith((".tmp", ".next", ".bspart")):
        return None
    for base, ext, kind in (("index", ".enc", "index"), ("vault", ".json", "vault"),
                            ("lockout", ".json", "junk"), ("session", ".lock", "junk")):
        if low.startswith(base) and low.endswith(ext) and low != base + ext:
            return kind
    return None


def device_id(config_dir) -> str:
    """รหัสสุ่มประจำเครื่อง (ไม่ใช่ชื่อเครื่อง – ไม่เปิดเผยตัวตนเครื่องให้ผู้ให้บริการคลาวด์)"""
    p = Path(config_dir) / "device.id"
    try:
        v = p.read_text().strip()
        if re.fullmatch(r"[0-9a-f]{16}", v):
            return v
    except OSError:
        pass
    v = os.urandom(8).hex()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)
    except OSError:
        pass
    return v


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259                                     # STILL_ACTIVE
        except Exception:  # noqa: BLE001
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


# ------------------------------------------------------------------ vault
class Pending:
    """ไฟล์ที่เข้ารหัสลงตู้แล้วแต่ยังไม่ลงดัชนี (add_file(commit=False) → commit_pending)"""
    __slots__ = ("fid", "entry", "tok")

    def __init__(self, fid, entry, tok):
        self.fid, self.entry, self.tok = fid, entry, tok


class Vault:
    def __init__(self, root, key_dir=None):
        self.root = Path(root)
        self.key_dir = Path(key_dir) if key_dir else None     # ที่เก็บไฟล์กุญแจ (ข้างตัวโปรแกรม)
        # ตำแหน่งไฟล์กุญแจที่ผู้ใช้เลือกไว้ (เช่น แฟลชไดรฟ์/โฟลเดอร์คลาวด์) fp → Path – อ่านจากที่นั่นตรงๆ ไม่คัดลอก
        self.key_locator: Optional[Callable[[str], Optional[Path]]] = None
        # ตรวจตู้ถูกย้อนเวอร์ชัน (แอปตั้ง gen_store ให้) • rollback = (รุ่นบนดิสก์, รุ่นที่เคยเห็น) หลังปลดล็อค
        self.gen_store: Optional[GenStore] = None
        self.rollback: Optional[tuple] = None
        self.files_dir = self.root / "files"
        self.meta_path = self.root / "vault.json"
        self.index_path = self.root / "index.enc"
        self._master: Optional[bytearray] = None
        self.index: Optional[dict] = None
        self._disk_sig: Optional[str] = None        # ลายนิ้วมือ index.enc ล่าสุดที่เราอ่าน/เขียน
        self.external_merges = 0                    # จำนวนครั้งที่รวมการเปลี่ยนแปลงจากเครื่องอื่น
        self.device = None                          # รหัสเครื่อง (แอปตั้งให้) – ใช้กับป้าย session.lock
        self.journal: Optional[Journal] = None      # บันทึกงานที่ค้าง (แอปตั้งให้) – กู้คืนเมื่อถูกขัดจังหวะ

    # ---- state
    def exists(self) -> bool:
        return self.meta_path.exists()

    @property
    def is_unlocked(self) -> bool:
        return self._master is not None

    def _need(self):
        if self._master is None:
            raise VaultError("ตู้ถูกล็อคอยู่")

    # ---- create / unlock / lock
    def meta(self) -> dict:
        try:
            m = json.loads(self.meta_path.read_text("utf-8"))
            if isinstance(m, dict) and "master" in m:
                return m
            raise ValueError("vault.json เสียหาย")
        except (ValueError, UnicodeDecodeError):
            # ไฟดับระหว่างเปลี่ยนรหัส (เขียนทับ vault.json เดิมแล้ว แต่ยังไม่ได้ rename ไฟล์ใหม่) → กู้จาก .tmp
            tmp = self.meta_path.with_name("vault.json.tmp")
            try:
                m = json.loads(tmp.read_text("utf-8"))
            except (OSError, ValueError, UnicodeDecodeError):
                raise CorruptData("vault.json เสียหาย")
            if not (isinstance(m, dict) and "master" in m):
                raise CorruptData("vault.json เสียหาย")
            os.replace(tmp, self.meta_path)
            fsync_dir(self.root)
            return m

    def needs_keyfile(self) -> bool:
        try:
            return "keyfile" in self.meta()
        except (OSError, ValueError, VaultError):
            return False

    def _secret_for(self, meta: dict) -> Optional[bytes]:
        kf = meta.get("keyfile")
        if not kf:
            return None
        fp = kf.get("fp", "")
        sec = find_keyfile(self.key_dir, fp)
        if sec is None:
            p = self._located_key(fp)
            sec = read_keyfile(p) if p is not None else None
        if sec is None:
            raise KeyfileError(f"ไม่พบไฟล์กุญแจของตู้นี้ (ลายนิ้วมือ {kf.get('fp', '?')})")
        return sec

    def create(self, password: str, use_keyfile: bool = False) -> Optional[Path]:
        """สร้างตู้ใหม่ คืน path ไฟล์กุญแจ ถ้าเพิ่งสร้างกุญแจใหม่ (ต้องให้ผู้ใช้สำรองทันที)"""
        if self.exists():
            raise VaultError("มีตู้อยู่แล้ว")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.files_dir.mkdir(mode=0o700, exist_ok=True)
        if os.name == "posix":                    # โฟลเดอร์ที่มีอยู่แล้ว: บังคับให้ผู้ใช้อื่นเข้าไม่ได้
            os.chmod(self.root, 0o700)
            os.chmod(self.files_dir, 0o700)
        self._hide_folder()
        secret, new_key = None, None
        if use_keyfile:
            secret, new_key = self._get_or_make_secret()
        master = bytearray(os.urandom(32))
        self._write_meta(password, master, secret)
        self._master = master
        self.index = {"version": 1, "files": {}, "folders": {}}
        self._save_index()
        return new_key

    def _get_or_make_secret(self):
        """ใช้ bestspace.key ที่มีอยู่ หรือสุ่มกุญแจใหม่ → (secret, path ถ้าสร้างใหม่)"""
        if self.key_dir is None:
            raise KeyfileError("ไม่ได้กำหนดที่เก็บไฟล์กุญแจ")
        main = self.key_dir / "bestspace.key"
        sec = read_keyfile(main) if main.exists() else None
        if sec is not None:
            return sec, None
        sec = os.urandom(32)
        try:
            return sec, install_keyfile(self.key_dir, sec)
        except OSError as ex:
            raise KeyfileError(f"สร้างไฟล์กุญแจในโฟลเดอร์โปรแกรมไม่ได้ ({ex}) – "
                               "ย้ายโปรแกรมไปโฟลเดอร์ที่เขียนได้ก่อน")

    def _write_meta(self, password: str, master: bytearray, secret: Optional[bytes] = None,
                    secure_replace: bool = False) -> None:
        salt = os.urandom(16)
        params = dict(KDF_DEFAULT)
        kek = _mix_keyfile(derive_key(password, salt, params), secret)
        nonce = os.urandom(12)
        ct = AESGCM(bytes(kek)).encrypt(nonce, bytes(master), b"bestspace-master-v1")
        wipe(kek)
        meta = {
            "app": "BestSpace", "version": 1,
            "kdf": {**params, "salt": b64e(salt)},
            "master": {"nonce": b64e(nonce), "ct": b64e(ct)},
        }
        if secret is not None:
            meta["keyfile"] = {"fp": keyfile_fp(secret)}
        data = json.dumps(meta, indent=1).encode()
        if secure_replace:
            replace_secure(self.meta_path, data)
        else:
            atomic_write(self.meta_path, data)

    def _unwrap(self, password: str) -> bytearray:
        meta = self.meta()
        kdf = meta["kdf"]
        secret = self._secret_for(meta)               # ไม่มีไฟล์กุญแจ = หยุดก่อนเสียเวลา scrypt
        kek = _mix_keyfile(derive_key(password, b64d(kdf["salt"]), kdf), secret)
        try:
            m = AESGCM(bytes(kek)).decrypt(
                b64d(meta["master"]["nonce"]), b64d(meta["master"]["ct"]), b"bestspace-master-v1")
        except InvalidTag:
            raise WrongPassword("รหัสผ่านไม่ถูกต้อง")
        finally:
            wipe(kek)
        return bytearray(m)

    def unlock(self, password: str) -> None:
        master = self._unwrap(password)
        self._master = master
        try:
            self._load_index()
        except Exception:
            self.lock()
            raise

    def lock(self) -> None:
        if self._master is not None:
            wipe(self._master)
        self._master = None
        self.index = None

    def change_password(self, old: str, new: str) -> None:
        """เปลี่ยนรหัส + หมุน master key ใหม่ (สำเนา vault.json เก่า + รหัสเก่า เปิดตู้ปัจจุบันไม่ได้อีก)"""
        self._rekey(old, new, self._secret_for(self.meta()))

    def add_keyfile(self, password: str) -> Optional[Path]:
        """เพิ่มไฟล์กุญแจให้ตู้ที่มีอยู่ + หมุน master key ใหม่ (สำเนาตู้ที่หลุดไปก่อนหน้า ใช้กับข้อมูลใหม่ไม่ได้)
        คืน path ไฟล์กุญแจถ้าเพิ่งสร้างใหม่"""
        if self.needs_keyfile():
            raise VaultError("ตู้นี้ใช้ไฟล์กุญแจอยู่แล้ว")
        secret, new_key = self._get_or_make_secret()
        self._rekey(password, password, secret)
        return new_key

    def _located_key(self, fp: str) -> Optional[Path]:
        """ไฟล์กุญแจจากตำแหน่งที่ผู้ใช้เลือกไว้ (ตรวจลายนิ้วมือแล้ว) → None = ไม่ได้ตั้ง/อ่านไม่ได้"""
        if self.key_locator is None:
            return None
        try:
            p = self.key_locator(fp)
            sec = read_keyfile(p) if p is not None else None
        except OSError:
            return None
        return p if sec is not None and keyfile_fp(sec) == fp else None

    def keyfile_path(self) -> Optional[Path]:
        """ไฟล์กุญแจที่ตู้นี้ใช้อยู่ (ไว้สำรอง)"""
        kf = self.meta().get("keyfile")
        if not kf:
            return None
        if self.key_dir is not None:
            for p in sorted(self.key_dir.glob(KEYFILE_GLOB)):
                sec = read_keyfile(p)
                if sec is not None and keyfile_fp(sec) == kf["fp"]:
                    return p
        return self._located_key(kf["fp"])

    def _rekey(self, old: str, new: str, secret: Optional[bytes]) -> None:
        """ลำดับเขียนกันไฟดับ: index.enc.next → vault.json → index.enc"""
        old_master = self._unwrap(old)
        if self.index is None:                      # เรียกตอนล็อคอยู่
            self._master = old_master
            try:
                self._load_index()
            finally:
                self._master = None
        if self._master is not None:
            self.sync_from_disk()
        index = json.loads(json.dumps(self.index))        # สำเนา (ห่อคีย์ใหม่ก่อน แล้วค่อยสลับ)
        new_master = bytearray(os.urandom(32))
        for fid, e in index["files"].items():
            if "wkey" in e:
                k = self._unwrap_with(old_master, fid, e["wkey"])
            else:
                k = bytearray(b64d(e.pop("key")))
            e["wkey"] = self._wrap_with(new_master, fid, k)
            wipe(k)
        nxt = self.index_path.with_name("index.enc.next")
        sealed = self._seal_index(index, new_master)
        atomic_write(nxt, sealed)
        # vault.json เดิม (master เก่าห่อด้วยรหัสเก่า) ถูกเขียนทับก่อนแทนที่ – กันกู้จากพื้นที่ว่างของดิสก์
        self._write_meta(new, new_master, secret, secure_replace=True)
        # index.enc เดิม (คีย์ไฟล์ห่อด้วย master เก่า) เขียนทับก่อน rename – ถ้าไฟดับตรงนี้ เปิดใหม่กู้จาก .next ได้
        overwrite_in_place(self.index_path)
        os.replace(nxt, self.index_path)
        fsync_dir(self.root)
        self._disk_sig = self._sig(sealed)
        wipe(old_master)
        if self._master is not None:
            wipe(self._master)
            self._master = new_master
            self.index = index
        else:
            wipe(new_master)
            self.index = None

    # ---- คีย์ไฟล์แบบห่อ (เข้ารหัสด้วย master key)
    @staticmethod
    def _wrap_with(master, fid: str, fkey) -> str:
        nonce = os.urandom(12)
        ct = AESGCM(bytes(master)).encrypt(nonce, bytes(fkey), b"bestspace-fkey-v1" + bytes.fromhex(fid))
        return b64e(nonce + ct)

    @staticmethod
    def _unwrap_with(master, fid: str, wkey: str) -> bytearray:
        raw = b64d(wkey)
        try:
            return bytearray(AESGCM(bytes(master)).decrypt(raw[:12], raw[12:],
                                                           b"bestspace-fkey-v1" + bytes.fromhex(fid)))
        except InvalidTag:
            raise CorruptData("คีย์ของไฟล์เสียหาย")

    def _fkey(self, fid: str) -> bytearray:
        """คืนคีย์ไฟล์ (bytearray) – ผู้เรียกควร wipe() หลังใช้"""
        e = self._entry(fid)
        if "wkey" in e:
            return self._unwrap_with(self._master, fid, e["wkey"])
        return bytearray(b64d(e["key"]))           # ตู้รุ่นเก่า (ก่อนย้ายคีย์)

    def _migrate_keys(self) -> None:
        """ตู้รุ่นเก่าเก็บคีย์ไฟล์ตรงๆ ในดัชนี → ห่อด้วย master key แล้วลบของเดิม"""
        changed = False
        for fid, e in self.index["files"].items():
            if "key" in e and "wkey" not in e:
                k = bytearray(b64d(e["key"]))
                e["wkey"] = self._wrap_with(self._master, fid, k)
                wipe(k)
                del e["key"]
                changed = True
        if changed:
            self._save_index()

    def _hide_folder(self):
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(self.root), 0x02)  # HIDDEN
            except Exception:
                pass

    # ---- index
    @staticmethod
    def _seal_index(index: dict, master) -> bytes:
        nonce = os.urandom(12)
        data = json.dumps(index, ensure_ascii=False).encode("utf-8")
        return INDEX_MAGIC + nonce + AESGCM(bytes(master)).encrypt(nonce, data, b"bestspace-index-v1")

    def _open_index(self, raw: bytes) -> dict:
        if raw[:4] != INDEX_MAGIC:
            raise CorruptData("index เสียหาย")
        try:
            data = AESGCM(bytes(self._master)).decrypt(raw[4:16], raw[16:], b"bestspace-index-v1")
        except InvalidTag:
            raise CorruptData("index ถูกแก้ไขหรือเสียหาย")
        return json.loads(data.decode("utf-8"))

    @staticmethod
    def _sig(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def sync_from_disk(self) -> int:
        """ถ้า index.enc บนดิสก์ถูกเปลี่ยนโดยที่อื่น (เครื่องอื่นผ่านคลาวด์ / อีกหน้าต่าง) → รวมเข้ามา
        คืนจำนวนรายการที่ได้เพิ่ม (0 = ไม่มีอะไรเปลี่ยน)"""
        self._need()
        try:
            cur = self.index_path.read_bytes()
        except FileNotFoundError:
            return 0
        if self._disk_sig is None or self._sig(cur) == self._disk_sig:
            return 0
        try:
            other = self._open_index(cur)
        except CorruptData:
            raise RemoteRekey("ตู้นี้ถูกเปลี่ยนรหัสผ่านจากเครื่องอื่นระหว่างที่เปิดอยู่ – "
                             "ล็อคแล้วเปิดใหม่ด้วยรหัสใหม่ (การเปลี่ยนแปลงล่าสุดของเครื่องนี้ยังไม่ถูกบันทึก)")
        self.index, gained = merge_index(self.index, other)
        self._disk_sig = self._sig(cur)
        self.external_merges += 1
        return gained

    def _save_index(self) -> None:
        self._need()
        self.sync_from_disk()                      # อย่าเขียนทับของที่เครื่องอื่นเพิ่งบันทึก – รวมก่อน
        if not isinstance(self.index.get("vid"), str):
            self.index["vid"] = os.urandom(16).hex()
        self.index["gen"] = _gen_of(self.index) + 1
        data = self._seal_index(self.index, self._master)
        atomic_write(self.index_path, data)
        self._disk_sig = self._sig(data)
        self._note_gen(False)

    def _note_gen(self, check: bool) -> None:
        """จำเลขรุ่นดัชนี • check=True (ตอนเปิด): รุ่นบนดิสก์เก่ากว่าที่เคยเห็น = ถูกย้อนเวอร์ชัน → ตั้ง self.rollback
        ไม่ขัดขวางการเปิดตู้ และไม่ให้ความผิดพลาดของไฟล์บันทึกทำให้ตู้ใช้งานไม่ได้"""
        vid, store = self.index.get("vid"), self.gen_store
        if check:
            self.rollback = None
        if store is None or not isinstance(vid, str):
            return
        got = _gen_of(self.index)
        try:
            seen = store.get(vid)
            if check and seen is not None and got < seen:
                self.rollback = (got, seen)
            store.put(vid, got)                     # เตือนครั้งเดียว แล้วยอมรับรุ่นนี้
        except OSError:
            pass

    def _load_index(self) -> None:
        nxt = self.index_path.with_name("index.enc.next")
        self._disk_sig = None
        try:
            raw = self.index_path.read_bytes()
            self.index = self._open_index(raw)
            self._disk_sig = self._sig(raw)
            if nxt.exists():                        # เปลี่ยนรหัสค้างก่อนเขียน vault.json → ทิ้ง
                nxt.unlink()
        except CorruptData:
            if not nxt.exists():
                raise
            raw = nxt.read_bytes()
            self.index = self._open_index(raw)   # ไฟดับหลังเขียน vault.json → กู้ต่อ
            os.replace(nxt, self.index_path)
            self._disk_sig = self._sig(raw)
        self.index.setdefault("folders", {})
        self._note_gen(True)
        self._migrate_keys()

    # ---- ไฟล์ขัดแย้งจากโปรแกรมซิงค์คลาวด์
    def merge_conflicts(self) -> dict:
        """หา 'conflicted copy' ที่ Dropbox/Google Drive/OneDrive/Syncthing สร้าง แล้วรวมรายการไฟล์คืน
        คืนรายงาน: merged (ไฟล์ดัชนีที่รวมได้), gained (รายการที่ได้คืน), unmergeable, vault_conflicts, cleaned"""
        self._need()
        rep_ = {"merged": 0, "gained": 0, "unmergeable": [], "vault_conflicts": [], "cleaned": 0}
        changed = False
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return rep_
        for name in names:
            kind = conflict_kind(name)
            p = self.root / name
            if kind is None or not p.is_file():
                continue
            if kind == "index":
                try:
                    other = self._open_index(p.read_bytes())
                except (CorruptData, OSError, ValueError):
                    rep_["unmergeable"].append(name)       # เข้ารหัสด้วยรหัสอื่น (เปลี่ยนรหัสจากอีกเครื่อง)
                    continue
                self.index, g = merge_index(self.index, other)
                rep_["merged"] += 1
                rep_["gained"] += g
                changed = True
                secure_delete(p)
            elif kind == "vault":
                rep_["vault_conflicts"].append(name)      # ไม่ลบเอง – อาจเป็นรหัสผ่านใหม่จากอีกเครื่อง
            else:
                secure_delete(p)
                rep_["cleaned"] += 1
        # ไฟล์ซ้ำในโฟลเดอร์ files (เช่น 'abc… (1).bst') – ลบเฉพาะที่มีตัวจริงอยู่แล้ว
        try:
            for p in self.files_dir.iterdir():
                if p.is_file() and not _CANON_BLOB.match(p.name) and not p.name.endswith(".tmp"):
                    m = re.match(r"^([0-9a-f]{32})", p.name)
                    ext = p.suffix.lower()
                    if m and ext in (".bsf", ".bst") and (self.files_dir / (m.group(1) + ext)).exists():
                        secure_delete(p)
                        rep_["cleaned"] += 1
        except OSError:
            pass
        if changed:
            self._save_index()
        return rep_

    # ---- ป้าย "กำลังเปิดอยู่" (กันเปิดตู้เดียวกันพร้อมกันหลายเครื่อง/หลายหน้าต่าง)
    @property
    def _session_path(self) -> Path:
        return self.root / "session.lock"

    def session_other(self) -> Optional[dict]:
        """ข้อมูลของ "คนอื่น" ที่กำลังเปิดตู้นี้อยู่ (None = ไม่มี)"""
        try:
            d = json.loads(self._session_path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        age = time.time() - float(d.get("beat", 0))
        if age > SESSION_STALE or age < -SESSION_STALE:
            return None
        same_dev = d.get("device") == self.device
        pid = int(d.get("pid", 0))
        if same_dev and pid == os.getpid():
            return None                                    # ป้ายของเราเอง
        if same_dev and not _pid_alive(pid):
            return None                                    # หน้าต่างเดิมในเครื่องนี้ปิด/แครชไปแล้ว
        return {"same_device": same_dev, "age": max(0.0, age), "since": float(d.get("since", 0))}

    def session_touch(self, first: bool = False) -> None:
        """เขียน/อัปเดตป้าย (เรียกตอนเปิดตู้ และทุก ~1 นาที)"""
        now = time.time()
        since = now
        if not first:
            try:
                d = json.loads(self._session_path.read_text("utf-8"))
                if d.get("device") == self.device and int(d.get("pid", 0)) == os.getpid():
                    since = float(d.get("since", now))
            except (OSError, ValueError):
                pass
        try:
            atomic_write(self._session_path, json.dumps(
                {"device": self.device, "pid": os.getpid(), "since": since, "beat": now}).encode())
        except OSError:
            pass

    def session_release(self) -> None:
        try:
            d = json.loads(self._session_path.read_text("utf-8"))
            if d.get("device") == self.device and int(d.get("pid", 0)) == os.getpid():
                self._session_path.unlink()
        except (OSError, ValueError):
            pass

    # ---- file ops
    def entries(self) -> dict:
        self._need()
        return self.index["files"]

    def _entry(self, fid: str) -> dict:
        self._need()
        e = self.index["files"].get(fid)
        if not e:
            raise VaultError("ไม่พบไฟล์")
        return e

    def _blob(self, fid: str) -> Path:
        return self.files_dir / f"{fid}.bsf"

    def _thumb(self, fid: str) -> Path:
        return self.files_dir / f"{fid}.bst"

    def save_thumb(self, fid: str, data: bytes) -> None:
        """เก็บภาพย่อแบบเข้ารหัส (AES-256-GCM ด้วยคีย์ของไฟล์ + AAD ผูก file-id)"""
        k = self._fkey(fid)
        nonce = os.urandom(12)
        try:
            ct = AESGCM(bytes(k)).encrypt(nonce, bytes(data), THUMB_MAGIC + bytes.fromhex(fid))
        finally:
            wipe(k)
        atomic_write(self._thumb(fid), THUMB_MAGIC + nonce + ct)
        if self.index is None or fid not in self.index["files"]:   # ถูกลบระหว่างสร้าง
            secure_delete(self._thumb(fid))

    def read_thumb(self, fid: str) -> Optional[bytearray]:
        """คืนภาพย่อเป็น bytearray (ผู้เรียกเขียนทับทิ้งได้ตอนล็อค)"""
        self._entry(fid)
        p = self._thumb(fid)
        if not p.exists():
            return None
        raw = p.read_bytes()
        if raw[:4] != THUMB_MAGIC or len(raw) < 32:
            return None
        k = self._fkey(fid)
        try:
            return bytearray(AESGCM(bytes(k)).decrypt(raw[4:16], raw[16:], THUMB_MAGIC + bytes.fromhex(fid)))
        except InvalidTag:
            return None
        finally:
            wipe(k)

    # ---- folders (อยู่ในดัชนีที่เข้ารหัส)
    def folders(self) -> dict:
        self._need()
        return self.index["folders"]

    def parent_of(self, item_id: str):
        """โฟลเดอร์แม่ของไฟล์หรือโฟลเดอร์ (None = หน้าแรกของตู้)"""
        dirs = self.folders()
        rec = dirs.get(item_id) or self.index["files"].get(item_id) or {}
        p = rec.get("parent") if item_id in dirs else rec.get("folder")
        return p if p in dirs else None

    def folder_chain(self, did) -> list:
        """รายการ id จากบนสุดลงมาถึง did"""
        chain, seen = [], set()
        while did is not None and did not in seen:
            seen.add(did)
            chain.append(did)
            did = self.parent_of(did)
        return chain[::-1]

    def is_inside(self, did, ancestor) -> bool:
        return ancestor in self.folder_chain(did)

    def _check_folder_name(self, name: str, parent, skip=None) -> str:
        name = (name or "").strip()
        if not name or len(name) > 200:
            raise VaultError("ชื่อโฟลเดอร์ไม่ถูกต้อง")
        for d, f in self.folders().items():
            if d != skip and self.parent_of(d) == parent and f["name"].lower() == name.lower():
                raise VaultError(f"มีโฟลเดอร์ชื่อ \"{name}\" อยู่แล้ว")
        return name

    def create_folder(self, name: str, parent=None, save: bool = True) -> str:
        self._need()
        if parent is not None and parent not in self.folders():
            raise VaultError("ไม่พบโฟลเดอร์ปลายทาง")
        name = self._check_folder_name(name, parent)
        did = "dir-" + uuid.uuid4().hex[:16]
        self.folders()[did] = {"name": name, "parent": parent, "created": time.time()}
        if save:
            self._save_index()
        return did

    def find_or_create_folder(self, name: str, parent=None, save: bool = True) -> str:
        for d, f in self.folders().items():
            if self.parent_of(d) == parent and f["name"].lower() == name.strip().lower():
                return d
        return self.create_folder(name, parent, save)

    def rename_folder(self, did: str, name: str) -> None:
        f = self.folders().get(did)
        if not f:
            raise VaultError("ไม่พบโฟลเดอร์")
        f["name"] = self._check_folder_name(name, self.parent_of(did), skip=did)
        self._save_index()

    def set_cover_at(self, fid: str, at: float) -> None:
        """เวลาของเฟรมที่เลือกเป็นภาพปกวิดีโอ – เก็บในดัชนีที่เข้ารหัส (คีย์ 'cover_at' เหมือนแอป Android)
        ให้ทุกเครื่องสร้างภาพปกเดียวกันได้ แม้ไฟล์ภาพย่อ (.bst) ไม่ได้ถูกคัดลอก/ซิงก์ไปด้วย"""
        self._entry(fid)["cover_at"] = round(float(at), 2)
        self._save_index()

    def set_folder_cover(self, did: str, fid) -> None:
        """ภาพปกโฟลเดอร์ที่ผู้ใช้เลือก (fid=None = อัตโนมัติ) – คีย์ 'cover' ในดัชนีที่เข้ารหัส เหมือนแอป Android"""
        f = self.folders().get(did)
        if f is None:
            raise VaultError("ไม่พบโฟลเดอร์")
        if fid is None:
            f.pop("cover", None)
        else:
            if fid not in self.entries():
                raise VaultError("ไม่พบไฟล์")
            f["cover"] = fid
        self._save_index()

    def set_folders_pinned(self, dids, pinned: bool) -> None:
        """ปักหมุดโฟลเดอร์ไว้บนสุด (เก็บในดัชนีที่เข้ารหัส เหมือนภาพปก – ตรงกับแอป Android)"""
        dirs = self.folders()
        for d in dids:
            f = dirs.get(d)
            if f is None:
                continue
            if pinned:
                f["pinned"] = True
            else:
                f.pop("pinned", None)
        self._save_index()

    def move(self, file_ids, folder_ids, dest) -> None:
        """ย้ายไฟล์/โฟลเดอร์ไปไว้ใน dest (None = หน้าแรก)"""
        self._need()
        dirs = self.folders()
        if dest is not None and dest not in dirs:
            raise VaultError("ไม่พบโฟลเดอร์ปลายทาง")
        for d in folder_ids:
            if dest is not None and self.is_inside(dest, d):
                raise VaultError(f"ย้ายโฟลเดอร์ \"{dirs[d]['name']}\" เข้าไปในตัวเองไม่ได้")
            if self.parent_of(d) != dest:
                self._check_folder_name(dirs[d]["name"], dest, skip=d)
        for f in file_ids:
            self._entry(f)["folder"] = dest
        for d in folder_ids:
            dirs[d]["parent"] = dest
        self._save_index()

    def walk(self, did):
        """ไล่ไฟล์ทั้งหมดใต้โฟลเดอร์ (รวมโฟลเดอร์ย่อย) → (file_id, [ชื่อโฟลเดอร์จาก did ลงไป])"""
        dirs = self.folders()
        files_in, kids = {}, {}
        for fid in self.index["files"]:
            files_in.setdefault(self.parent_of(fid), []).append(fid)
        for d in dirs:
            kids.setdefault(self.parent_of(d), []).append(d)
        stack, seen = [(did, [dirs[did]["name"]])], set()
        while stack:
            d, path = stack.pop()
            if d in seen:
                continue
            seen.add(d)
            for fid in files_in.get(d, []):
                yield fid, path
            for k in kids.get(d, []):
                stack.append((k, path + [dirs[k]["name"]]))

    def subfolders(self, did) -> list:
        out, stack = [], [did]
        while stack:
            d = stack.pop()
            out.append(d)
            stack.extend(k for k in self.folders() if self.parent_of(k) == d and k not in out)
        return out

    def delete_many(self, file_ids, folder_ids, progress: Progress = None) -> list:
        """ลบไฟล์ + โฟลเดอร์ (พร้อมทุกอย่างข้างใน) บันทึกดัชนีครั้งเดียว แล้วลบเนื้อไฟล์แบบเขียนทับ"""
        self._need()
        files = set(file_ids)
        dirs = set()
        for d in folder_ids:
            if d in self.folders():
                files.update(fid for fid, _ in self.walk(d))
                dirs.update(self.subfolders(d))
        files &= set(self.index["files"])
        tomb = self.index.setdefault("tombstones", {})
        now = int(time.time())
        for fid in files:
            del self.index["files"][fid]
            tomb[fid] = now
        for d in dirs:
            self.folders().pop(d, None)
            tomb[d] = now
        self._save_index()
        for i, fid in enumerate(files, 1):
            if progress:
                progress(f"ลบ {i}/{len(files)}")
            secure_delete(self._blob(fid))
            secure_delete(self._thumb(fid))
        return list(files)

    # ---- งานค้างจากครั้งก่อน (ถูกขัดจังหวะ)
    def _jr_add(self, fid: str):
        j = self.journal
        if j is None:
            return None
        try:
            return j.add(k="vfid", vault=str(self.root.resolve()), fid=fid)
        except OSError:
            return None

    def _jr_done(self, tok) -> None:
        if tok and self.journal is not None:
            try:
                self.journal.remove(tok)
            except OSError:
                pass

    def recover_interrupted(self) -> int:
        """เรียกหลังปลดล็อค: ไฟล์ใหม่ที่เข้ารหัสค้างไว้แต่ยังไม่ได้ลงดัชนี (ถูกขัดจังหวะ) → ลบทิ้ง
        (ต้นฉบับยังอยู่ครบ เพราะลบต้นฉบับหลังบันทึกดัชนีเสร็จเท่านั้น) → จำนวนไฟล์ที่เก็บกวาด"""
        self._need()
        j = self.journal
        n = 0
        if j is not None:
            me = str(self.root.resolve())
            for tok, e in j.entries().items():
                if e.get("k") != "vfid" or e.get("vault") != me or j.other_running(e):
                    continue
                fid = str(e.get("fid", ""))
                if re.fullmatch(r"[0-9a-f]{32}", fid) and fid not in self.index["files"]:
                    for p in (self._blob(fid), self._thumb(fid), self._blob(fid).with_suffix(".tmp"),
                              self.files_dir / f"{fid}.in.tmp"):
                        if p.exists():
                            secure_delete(p)
                            n += 1
                j.remove(tok)
        # .tmp ที่ค้างนานแล้ว (ไม่มีใครเขียนต่อ) – เป็นข้อมูลเข้ารหัสครึ่งๆ กลางๆ
        cutoff = time.time() - 3600
        try:
            for p in self.files_dir.glob("*.tmp"):
                try:
                    if p.stat().st_mtime < cutoff:
                        secure_delete(p)
                        n += 1
                except OSError:
                    pass
        except OSError:
            pass
        return n

    def add_file(self, src, progress: Progress = None, folder=None, verify: bool = False,
                 on_bytes: Optional[Callable[[str, int], None]] = None, commit: bool = True):
        """verify=True: ถอดสำเนาที่เข้ารหัสกลับมาเทียบ SHA-256 กับต้นฉบับทุกไบต์ (ใช้ก่อนลบต้นฉบับ)
        on_bytes(phase, n): ความคืบหน้าเป็นไบต์ phase = "enc" (เข้ารหัส) / "verify" (ตรวจสำเนา)
        commit=False: ยังไม่ลงดัชนี → คืน Pending ให้ commit_pending() ทีละชุด (นำเข้าจำนวนมาก)"""
        self._need()
        src = Path(src)
        fid_b = uuid.uuid4().bytes
        fid = fid_b.hex()
        tok = self._jr_add(fid)                 # บันทึกก่อนเริ่มเขียน → ถ้าดับกลางทาง ครั้งหน้าเก็บกวาดให้
        keep_tok = False
        try:
            with open(src, "rb") as fi:
                hr = _HashReader(_CountReader(fi, lambda n: on_bytes("enc", n)) if on_bytes else fi)
                fid, entry = self._encrypt_new(hr, src.name, folder, src.stat().st_size, progress, fid_b)
            if verify:
                got = hashlib.sha256()
                k = self._unwrap_with(self._master, fid, entry["wkey"])
                cnt = [0]

                def upd(b):
                    got.update(b)
                    if on_bytes:
                        cnt[0] += len(b)
                        on_bytes("verify", cnt[0])
                try:
                    with open(self._blob(fid), "rb") as fb:
                        decrypt_stream(k, fb, bytes.fromhex(fid), upd)
                    ok = hmac.compare_digest(got.digest(), hr.h.digest())
                except CorruptData:
                    ok = False
                finally:
                    wipe(k)
                if not ok:
                    secure_delete(self._blob(fid))
                    raise CorruptData(f"{src.name}: ตรวจสำเนาที่เข้ารหัสไม่ผ่าน – ไม่ได้ลบต้นฉบับ")
            if not commit:
                keep_tok = True                 # ยังไม่ลงดัชนี – journal ยังอยู่จนกว่าจะ commit_pending
                return Pending(fid, entry, tok)
            self.index["files"][fid] = entry
            self._save_index()                  # ลงดัชนีบนดิสก์แล้ว (fsync) → ค่อยลบต้นฉบับได้
        except BaseException:
            if fid not in self.index["files"]:
                for p in (self._blob(fid), self._blob(fid).with_suffix(".tmp")):
                    try:
                        if p.exists():
                            secure_delete(p)
                    except OSError:
                        pass
            raise
        finally:
            if not keep_tok:
                self._jr_done(tok)
        return fid

    def commit_pending(self, batch) -> None:
        """ลงดัชนีทั้งชุด บันทึกครั้งเดียว (fsync) → ผู้เรียกลบต้นฉบับได้
        (ดัชนีใหญ่ขึ้นเรื่อยๆ การบันทึกทุกไฟล์ทำให้นำเข้าหลายพันไฟล์ช้าแบบกำลังสอง)
        ล้มเหลว = ไม่มีไฟล์ไหนของชุดนี้ลงดัชนี และไฟล์ที่เข้ารหัสไว้ถูกลบทิ้ง (ต้นฉบับยังอยู่ครบ)"""
        if not batch:
            return
        self._need()
        try:
            for p in batch:
                if p.entry.get("folder") not in self.index["folders"]:
                    p.entry["folder"] = None
                self.index["files"][p.fid] = p.entry
            try:
                self._save_index()
            except BaseException:
                for p in batch:
                    self.index["files"].pop(p.fid, None)
                raise
        except BaseException:
            for p in batch:
                try:
                    secure_delete(self._blob(p.fid))
                except OSError:
                    pass
            raise
        finally:
            for p in batch:
                self._jr_done(p.tok)

    def discard_pending(self, p) -> None:
        """ทิ้งไฟล์ที่เข้ารหัสไว้แต่ยังไม่ลงดัชนี (เช่น ยกเลิกงาน)"""
        try:
            secure_delete(self._blob(p.fid))
        finally:
            self._jr_done(p.tok)

    def _encrypt_new(self, fin, name, folder, total=0, progress: Progress = None, fid_b: bytes = None):
        """เข้ารหัสจาก stream เป็นไฟล์ใหม่ในตู้ → (fid, entry) – ผู้เรียกใส่ entry ลงดัชนีเอง"""
        fid_b = fid_b or uuid.uuid4().bytes
        fid = fid_b.hex()
        fkey = bytearray(os.urandom(32))
        dest = self._blob(fid)
        tmp = dest.with_suffix(".tmp")
        try:
            with open(tmp, "wb") as fo:
                size = encrypt_stream(fkey, fin, fo, fid_b, total, progress)   # ขนาดจริงที่อ่านได้
                fo.flush()
                os.fsync(fo.fileno())
            os.replace(tmp, dest)
            fsync_dir(self.files_dir)
            entry = {
                "name": name,
                "size": size,
                "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
                "added": time.time(),
                "wkey": self._wrap_with(self._master, fid, fkey),
                "folder": folder if folder in self.index["folders"] else None,
            }
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        finally:
            wipe(fkey)
        return fid, entry

    def add_bytes(self, data, name: str, folder=None) -> str:
        """เข้ารหัสข้อมูลจากหน่วยความจำเป็นไฟล์ใหม่ในตู้ (ไม่มีไฟล์ข้อความธรรมดาลงดิสก์เลย)"""
        self._need()
        fid_b = uuid.uuid4().bytes
        tok = self._jr_add(fid_b.hex())
        try:
            fid, entry = self._encrypt_new(_MemReader(data), clean_name(name), folder, len(data), None, fid_b)
            if entry["mime"] == "application/octet-stream" and Path(entry["name"]).suffix.lower() == ".txt":
                entry["mime"] = "text/plain"
            self.index["files"][fid] = entry
            self._save_index()
        finally:
            self._jr_done(tok)
        return fid

    def replace_bytes(self, fid: str, data) -> str:
        """บันทึกเนื้อหาใหม่ของไฟล์ (เช่น แก้ไฟล์ข้อความ) → คืน id ใหม่
        เข้ารหัสเป็นไฟล์ใหม่ด้วยคีย์ใหม่ แล้วลบของเก่าแบบมี tombstone – ปลอดภัยเมื่อซิงก์หลายเครื่อง
        (เครื่องอื่นจะเห็นเป็น "ลบอันเก่า + เพิ่มอันใหม่" ไม่มีทางได้คีย์เก่าคู่กับเนื้อไฟล์ใหม่)"""
        self._need()
        old = dict(self._entry(fid))
        nid_b = uuid.uuid4().bytes
        tok = self._jr_add(nid_b.hex())
        try:
            nid, entry = self._encrypt_new(_MemReader(data), old["name"], old.get("folder"), len(data), None, nid_b)
        except BaseException:
            self._jr_done(tok)
            raise
        entry["mime"] = old.get("mime") or entry["mime"]
        entry["added"] = old.get("added", entry["added"])      # คงตำแหน่งเดิมในแกลเลอรี
        entry["modified"] = time.time()
        if "origin" in old:
            entry["origin"] = old["origin"]
        self.index["files"][nid] = entry
        self.index["files"].pop(fid, None)
        self.index.setdefault("tombstones", {})[fid] = int(time.time())
        try:
            self._save_index()
        finally:
            self._jr_done(tok)
        secure_delete(self._blob(fid))
        secure_delete(self._thumb(fid))
        return nid

    def read_bytes(self, fid: str, limit: int = 0) -> bytearray:
        """ถอดรหัสเข้าหน่วยความจำเท่านั้น ไม่แตะดิสก์"""
        e = self._entry(fid)
        if limit and e["size"] > limit:
            raise VaultError("ไฟล์ใหญ่เกินกว่าจะแสดงในแอป")
        out = bytearray(int(e["size"]))
        with self.open_reader(fid) as r:          # ถอดทีละก้อนลง bytearray เดียว (ล้างทิ้งได้)
            n = r.readinto(out)
        if n != len(out):
            wipe(out)
            raise CorruptData("ไฟล์สั้นกว่าที่ควร")
        return out

    def open_reader(self, fid: str) -> DecryptedReader:
        e = self._entry(fid)
        k = self._fkey(fid)
        try:
            return DecryptedReader(self._blob(fid), k, bytes.fromhex(fid), int(e["size"]))
        finally:
            wipe(k)

    def _jr_out(self, p, kind="out"):
        if self.journal is None:
            return None
        try:
            return self.journal.add(k=kind, p=str(Path(p).absolute()))
        except OSError:
            return None

    def decrypt_to(self, fid: str, out_path, progress: Optional[Callable[[int], None]] = None) -> Path:
        """ถอดรหัสลงไฟล์: เขียนชื่อชั่วคราว (.bestspace-xxxx.part) → fsync → อ่านกลับเทียบ → ค่อยตั้งชื่อจริง
        ถูกขัดจังหวะ = ไม่มีไฟล์ชื่อจริงที่เขียนไม่ครบ และไฟล์ชั่วคราวถูกเก็บกวาดครั้งหน้า (journal)"""
        self._entry(fid)
        out_path = Path(out_path)
        tmp = out_path.with_name(part_name())
        tok = self._jr_out(tmp)
        # สร้างไฟล์ใหม่เท่านั้น (O_EXCL) และไม่ตาม symlink – กันถูกดักในโฟลเดอร์ที่คนอื่นเขียนได้
        flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0))
        fo = os.fdopen(os.open(tmp, flags, 0o600), "wb")
        try:
            k = self._fkey(fid)
            wrote = hashlib.sha256()
            n = [0]

            def put(b):
                fo.write(b)
                wrote.update(b)
                n[0] += len(b)
                if progress:
                    progress(n[0])
            try:
                with fo, open(self._blob(fid), "rb") as fi:
                    decrypt_stream(k, fi, bytes.fromhex(fid), put)
                    fo.flush()
                    os.fsync(fo.fileno())          # ลงดิสก์จริงก่อนตั้งชื่อจริง (ไฟดับแล้วไม่ได้ไฟล์ว่าง)
            finally:
                wipe(k)
            verify_file(tmp, wrote.digest(), n[0])  # อ่านกลับมาเทียบทุกไบต์
            os.replace(tmp, out_path)
            fsync_dir(out_path.parent)
        except BaseException:
            try:
                secure_delete(tmp)
            except Exception:
                pass
            raise
        finally:
            if not os.path.lexists(tmp) and self.journal is not None:
                try:
                    self.journal.remove(tok)
                except OSError:
                    pass
        return out_path

    def rename(self, fid: str, new_name: str) -> None:
        self._entry(fid)["name"] = clean_name(new_name)
        self._save_index()

    def delete(self, fid: str) -> None:
        self._entry(fid)
        del self.index["files"][fid]
        self.index.setdefault("tombstones", {})[fid] = int(time.time())
        self._save_index()
        secure_delete(self._blob(fid))
        secure_delete(self._thumb(fid))

    # ---- share (.bsx) : ไฟล์เข้ารหัสเดี่ยว ส่งขึ้นคลาวด์/ส่งต่อได้ ใช้รหัสแชร์แยก
    def export_share(self, fid: str, dest, password: str) -> Path:
        e = self._entry(fid)
        fid_b = bytes.fromhex(fid)
        fkey = bytes(self._fkey(fid))
        salt = os.urandom(16)
        params = dict(KDF_DEFAULT)
        kek = derive_key(password, salt, params)
        kn = os.urandom(12)
        wk = AESGCM(bytes(kek)).encrypt(kn, fkey, SHARE_MAGIC + b"key" + fid_b)
        wipe(kek)
        mn = os.urandom(12)
        meta = json.dumps({k: e[k] for k in ("name", "size", "mime")}, ensure_ascii=False).encode()
        em = AESGCM(fkey).encrypt(mn, meta, SHARE_MAGIC + b"meta" + fid_b)
        header = json.dumps({
            "v": 1, "id": fid,
            "kdf": {**params, "salt": b64e(salt)},
            "key": {"nonce": b64e(kn), "ct": b64e(wk)},
            "meta": {"nonce": b64e(mn), "ct": b64e(em)},
        }).encode()
        dest = Path(dest)
        tmp = dest.with_name(part_name())
        tok = self._jr_out(tmp)
        try:
            with open(tmp, "wb") as fo, open(self._blob(fid), "rb") as fi:
                fo.write(SHARE_MAGIC + struct.pack(">I", len(header)) + header)
                shutil.copyfileobj(fi, fo, CHUNK_SIZE)
                fo.flush()
                os.fsync(fo.fileno())
            os.replace(tmp, dest)
            fsync_dir(dest.parent)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            finally:
                if self.journal is not None and not tmp.exists():
                    self.journal.remove(tok)
        return dest

    def export_share_data(self, data, name: str, mime: str, dest, password: str) -> Path:
        """สร้าง .bsx จากข้อมูลในหน่วยความจำ (เช่น รูปที่ลบ GPS แล้ว) ด้วยคีย์/ID ใหม่"""
        fid_b = uuid.uuid4().bytes
        fkey = bytearray(os.urandom(32))
        salt = os.urandom(16)
        params = dict(KDF_DEFAULT)
        kek = derive_key(password, salt, params)
        kn = os.urandom(12)
        wk = AESGCM(bytes(kek)).encrypt(kn, bytes(fkey), SHARE_MAGIC + b"key" + fid_b)
        wipe(kek)
        mn = os.urandom(12)
        meta = json.dumps({"name": name, "size": len(data), "mime": mime}, ensure_ascii=False).encode()
        em = AESGCM(bytes(fkey)).encrypt(mn, meta, SHARE_MAGIC + b"meta" + fid_b)
        header = json.dumps({
            "v": 1, "id": fid_b.hex(),
            "kdf": {**params, "salt": b64e(salt)},
            "key": {"nonce": b64e(kn), "ct": b64e(wk)},
            "meta": {"nonce": b64e(mn), "ct": b64e(em)},
        }).encode()
        dest = Path(dest)
        tmp = dest.with_name(part_name())
        tok = self._jr_out(tmp)
        try:
            with open(tmp, "wb") as fo:
                fo.write(SHARE_MAGIC + struct.pack(">I", len(header)) + header)
                encrypt_stream(fkey, io.BytesIO(bytes(data)), fo, fid_b)
                fo.flush()
                os.fsync(fo.fileno())
            os.replace(tmp, dest)
            fsync_dir(dest.parent)
        finally:
            wipe(fkey)
            tmp.unlink(missing_ok=True)
            if self.journal is not None and not tmp.exists():
                self.journal.remove(tok)
        return dest

    def _has_share(self, src: str) -> bool:
        """มีไฟล์จาก .bsx รหัสนี้อยู่แล้ว (รุ่นเก่าใช้รหัสของผู้ส่งเป็นรหัสไฟล์ในตู้ตรงๆ)"""
        files = self.index["files"]
        return src in files or any(isinstance(e, dict) and e.get("bsx") == src for e in files.values())

    def import_share(self, path, password: str, folder=None,
                     progress: Optional[Callable[[int], None]] = None) -> str:
        """progress(n): ไบต์ที่อ่านจากไฟล์ .bsx แล้ว (ช่วงคัดลอก) + ไบต์ที่ตรวจแล้ว (ช่วงตรวจ)
        เข้ารหัสใหม่ด้วยคีย์ + รหัสไฟล์ใหม่ของตู้นี้: ผู้ส่งไม่มีคีย์ของไฟล์ในตู้ และไม่ชนกับรหัสไฟล์ที่เคยลบไปแล้ว
        (เดิมใช้รหัสไฟล์ของผู้ส่ง → นำเข้าไฟล์เดิมซ้ำหลังลบ แล้วไฟล์หายเองตอนรวมดัชนีกับเครื่องอื่น เพราะติด tombstone)"""
        self._need()
        path = Path(path)
        with open(path, "rb") as f:
            if f.read(4) != SHARE_MAGIC:
                raise CorruptData(f"{path.name} ไม่ใช่ไฟล์ .bsx")
            hlb = f.read(4)
            if len(hlb) != 4:
                raise CorruptData("header เสียหาย")
            (hl,) = struct.unpack(">I", hlb)
            if hl < 2 or hl > 65536:
                raise CorruptData("header เสียหาย")
            try:
                h = json.loads(f.read(hl))
                src_b = bytes.fromhex(str(h["id"]))
                kdf, hk, hm = h["kdf"], h["key"], h["meta"]
                salt = b64d(kdf["salt"])
            except (ValueError, KeyError, TypeError):
                raise CorruptData("header เสียหาย")
            if len(src_b) != 16:
                raise CorruptData("header เสียหาย")
            src = src_b.hex()                       # ใช้รูปแบบมาตรฐานเท่านั้น
            if self._has_share(src):
                raise VaultError(f"{path.name} มีอยู่ในตู้แล้ว")
            kek = derive_key(password, salt, kdf)
            try:
                fkey = bytearray(AESGCM(bytes(kek)).decrypt(
                    b64d(hk["nonce"]), b64d(hk["ct"]), SHARE_MAGIC + b"key" + src_b))
            except InvalidTag:
                raise WrongPassword(f"รหัสแชร์ของ {path.name} ไม่ถูกต้อง")
            finally:
                wipe(kek)
            try:
                try:
                    meta = json.loads(AESGCM(bytes(fkey)).decrypt(
                        b64d(hm["nonce"]), b64d(hm["ct"]), SHARE_MAGIC + b"meta" + src_b))
                except InvalidTag:
                    raise CorruptData(f"{path.name} เสียหาย")
                nid_b = uuid.uuid4().bytes
                nid = nid_b.hex()
                tok = self._jr_add(nid)             # ถูกขัดจังหวะ → ครั้งหน้าลบทั้งไฟล์คัดลอกและไฟล์ที่เข้ารหัสค้าง
                tmp = self.files_dir / f"{nid}.in.tmp"
                try:
                    copied = 0
                    with open(tmp, "wb") as fo:
                        while True:
                            b = f.read(CHUNK_SIZE)
                            if not b:
                                break
                            fo.write(b)
                            copied += len(b)
                            if progress:
                                progress(copied)
                        fo.flush()
                        os.fsync(fo.fileno())
                    # ตรวจความสมบูรณ์ทั้งไฟล์ก่อนรับเข้าตู้ + นับขนาดจริง (ไม่เชื่อขนาดใน header)
                    real = [0]

                    def cnt(b):
                        real[0] += len(b)
                        if progress:
                            progress(copied + real[0])
                    with open(tmp, "rb") as fv:
                        decrypt_stream(fkey, fv, src_b, cnt)
                    name = clean_name(meta.get("name", "file") if isinstance(meta, dict) else "file")
                    with DecryptedReader(tmp, fkey, src_b, real[0]) as r:
                        fid, entry = self._encrypt_new(r, name, folder, real[0], None, nid_b)
                    entry["origin"] = "bsx"         # มาจากคนอื่น → เปิด/ส่งออกพร้อมป้าย "มาจากอินเทอร์เน็ต" (Windows)
                    entry["bsx"] = src              # กันนำเข้าไฟล์เดียวกันซ้ำ
                    self.commit_pending([Pending(fid, entry, tok)])
                    return fid
                except BaseException:
                    try:
                        secure_delete(self._blob(nid))
                    except OSError:
                        pass
                    self._jr_done(tok)
                    raise
                finally:
                    tmp.unlink(missing_ok=True)
            finally:
                wipe(fkey)

    # ---- backup (ทั้งตู้ ยังเข้ารหัสอยู่ทั้งหมด)
    def backup(self, dest_dir, progress: Optional[Callable[[int, int, int, int], None]] = None) -> Path:
        """สำรองทั้งตู้ลงโฟลเดอร์ชั่วคราว (<ชื่อ>.part) → อ่านกลับเทียบทุกไฟล์ → ค่อยเปลี่ยนเป็นชื่อจริง
        ถูกขัดจังหวะ = ไม่มีโฟลเดอร์สำรองที่ดูเหมือนครบแต่จริงๆ ขาด (โฟลเดอร์ .part ถูกเก็บกวาดครั้งหน้า)
        progress(i, n, bytes_done, bytes_total)"""
        self._need()
        target = Path(dest_dir) / time.strftime("bestspace-backup-%Y%m%d-%H%M%S")
        if target.exists():
            raise VaultError(f"มีโฟลเดอร์ {target.name} อยู่แล้ว")
        tmp = target.with_name(target.name + ".part")
        tmp.mkdir(parents=True)
        tok = self._jr_out(tmp, "outdir")
        try:
            (tmp / "files").mkdir()
            idx = self.index_path.read_bytes()
            jobs = [(self.meta_path, tmp / "vault.json", None), (None, tmp / "index.enc", idx)]
            for p in sorted(self.files_dir.iterdir()):
                if p.is_file() and p.suffix in (".bsf", ".bst"):
                    jobs.append((p, tmp / "files" / p.name, None))
            total = sum(len(d) if d is not None else s.stat().st_size for s, _, d in jobs)
            done = 0
            for i, (src, dst, data) in enumerate(jobs, 1):
                h = hashlib.sha256()
                n = 0
                with open(dst, "xb") as fo:
                    if data is not None:
                        fo.write(data)
                        h.update(data)
                        n = len(data)
                    else:
                        with open(src, "rb") as fi:
                            while True:
                                b = fi.read(CHUNK_SIZE)
                                if not b:
                                    break
                                fo.write(b)
                                h.update(b)
                                n += len(b)
                                if progress:
                                    progress(i, len(jobs), done + n, total)
                    fo.flush()
                    os.fsync(fo.fileno())
                verify_file(dst, h.digest(), n)       # อ่านกลับเทียบ
                done += n
                if progress:
                    progress(i, len(jobs), done, total)
            fsync_dir(tmp / "files")
            os.rename(tmp, target)
            fsync_dir(target.parent)
        except BaseException:
            try:
                shutil.rmtree(tmp)
            except OSError:
                pass
            raise
        finally:
            if self.journal is not None and not tmp.exists():
                self.journal.remove(tok)
        return target
