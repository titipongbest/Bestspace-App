"""
หน้าพราง (แอปโน้ต) + รหัส PIN ล็อคโน้ต – BestSpace บนคอม (เหมือนแอป Android)

• เปิดโปรแกรมมาเจอแอปจดโน้ต/สิ่งที่ต้องทำธรรมดา โทนสว่าง (หน้าต่างชื่อ "โน้ต")
• คลิกปุ่ม + = เพิ่มโน้ต • กดปุ่ม + ค้างไว้ 2 วินาที = ไปหน้าใส่รหัสตู้ (ลากเมาส์ออกนอกปุ่ม = ยกเลิก)
• Esc / ย่อหน้าต่าง ในหน้าใส่รหัสตู้ = กลับหน้าโน้ต • ล็อคตู้ = กลับหน้าโน้ต
• โน้ตเก็บแยกจากตู้ ไม่เข้ารหัส (อย่าจดของลับในนี้) – โฟลเดอร์ข้อมูลของผู้ใช้ (เช่น %APPDATA%/BestSpace/notes.json)
• รหัสล็อคโน้ต (ไม่บังคับ): ตัวเลข 4–8 หลัก เก็บเฉพาะ salt + scrypt (N=2^14, r=8) ไม่มีรหัสจริง
  ผิดเกิน 5 ครั้งต้องรอ 30 วิ → เพิ่มเป็นเท่าตัว สูงสุด 15 นาที (ตัวนับเก็บลงดิสก์)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

HOLD_MS = 2000
PIN_MIN, PIN_MAX = 4, 8
FREE_TRIES = 5
MAX_WAIT = 15 * 60
_N, _R = 1 << 14, 8

# โทนสว่างสดใส – ไม่เหมือนหน้าตู้ (โทนมืด) เลย
NC = {
    "bg": "#FFF8E6",        # ครีมเหลืองอ่อน
    "card": "#FFFFFF",
    "card_hover": "#FFF1CC",
    "line": "#F0E4C4",
    "fg": "#2E2B33",
    "muted": "#8D8796",
    "accent": "#FFC83D",    # เหลืองทานตะวัน
    "accent_hover": "#FFB914",
    "on_accent": "#3B2A00",
    "ink": "#F08A24",       # ส้มสด
    "danger": "#E5484D",
}


# ------------------------------------------------------------------ storage
def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class NotesStore:
    def __init__(self, folder: Path):
        self.path = folder / "notes.json"

    def load(self) -> list:
        raw = _read_json(self.path, [])
        out = []
        if isinstance(raw, list):
            for n in raw:
                if isinstance(n, dict) and isinstance(n.get("t"), str):
                    out.append({"id": int(n.get("id") or 0), "t": n["t"], "d": bool(n.get("d"))})
        return out

    def save(self, notes: list) -> None:
        _write_json(self.path, notes)


def pin_hash(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode("ascii"), salt=salt, n=_N, r=_R, p=1, maxmem=64 * 1024 * 1024, dklen=32)


def pin_valid(pin: str) -> bool:
    return PIN_MIN <= len(pin) <= PIN_MAX and pin.isascii() and pin.isdigit()


def wait_for(fails: int) -> int:
    """วินาทีที่ต้องรอหลังผิดครั้งที่ fails (0 = ลองได้ทันที)"""
    if fails < FREE_TRIES:
        return 0
    return min(30 * (2 ** min(fails - FREE_TRIES, 10)), MAX_WAIT)


class PinStore:
    """รหัสล็อคโน้ต – ไฟล์ notes_lock.json: salt + hash (base64) + ตัวนับรหัสผิด"""

    def __init__(self, folder: Path):
        self.path = folder / "notes_lock.json"

    def _d(self) -> dict:
        d = _read_json(self.path, {})
        return d if isinstance(d, dict) else {}

    def is_set(self) -> bool:
        d = self._d()
        return isinstance(d.get("salt"), str) and isinstance(d.get("hash"), str)

    def set_pin(self, pin: str) -> None:
        if not pin_valid(pin):
            raise ValueError("รหัสต้องเป็นตัวเลข 4–8 หลัก")
        salt = secrets.token_bytes(16)
        _write_json(self.path, {"v": 1, "kdf": {"name": "scrypt", "n": _N, "r": _R, "p": 1},
                                "salt": base64.b64encode(salt).decode(),
                                "hash": base64.b64encode(pin_hash(pin, salt)).decode()})

    def clear(self) -> None:
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass

    def wait_left(self) -> int:
        return max(0, int(self._d().get("until", 0) - time.time() + 0.999))

    def fails(self) -> int:
        return int(self._d().get("fails", 0))

    def verify(self, pin: str) -> bool:
        d = self._d()
        try:
            salt = base64.b64decode(d["salt"])
            want = base64.b64decode(d["hash"])
        except (KeyError, ValueError, TypeError):
            return True                       # ไม่มีรหัส = ไม่ล็อค
        ok = 0 < len(pin) <= PIN_MAX and pin.isascii() and pin.isdigit() and \
            hmac.compare_digest(pin_hash(pin, salt), want)
        if ok:
            d.pop("fails", None)
            d.pop("until", None)
        else:
            f = int(d.get("fails", 0)) + 1
            d["fails"] = f
            d["until"] = time.time() + wait_for(f)
        _write_json(self.path, d)
        return ok


# ------------------------------------------------------------------ UI
def _fmt_wait(sec: int) -> str:
    return f"{sec // 60} นาที {sec % 60} วินาที" if sec >= 60 else f"{sec} วินาที"


class NotesUI:
    """mixin ของ App (bestspace.py) – ใช้ self.root, self.container, self.clear(), self.vault, self.busy, self.dlg()"""

    # ---------------------------------------------------------- state
    def notes_init(self, folder: Path):
        self.notes_store = NotesStore(folder)
        self.pin_store = PinStore(folder)
        self.notes_open = False         # ใส่รหัสโน้ตแล้ว (เฉพาะโปรเซสนี้)
        self.notes_mode = False         # กำลังแสดงหน้าโน้ต/หน้า PIN/หน้าตั้งค่าโน้ต
        self._notes_canvas = None
        self._hold_job = None
        self._pin_keyhandler = None
        self._pin_tick = None
        self.root.bind_all("<Key>", self._pin_key_dispatch, add="+")

    def _enter_notes_mode(self):
        if not self.notes_mode:
            self.notes_mode = True
            try:
                self.status_bar.pack_forget()
            except (AttributeError, tk.TclError):
                pass
        self.root.title("โน้ต")
        self.root.configure(bg=NC["bg"])

    def reveal_vault(self):
        """กดปุ่ม + ค้าง 2 วิ → หน้าใส่รหัสตู้ / สร้างตู้"""
        self._cancel_hold()
        self.notes_mode = False
        self._notes_canvas = None
        self._pin_keyhandler = None
        self.root.title(f"{self.APP_NAME} v{self.APP_VERSION}")
        self.root.configure(bg=self.APP_BG)
        try:
            self.status_bar.pack(fill="x", side="bottom", before=self.container)
        except (AttributeError, tk.TclError):
            pass
        if self.vault.exists():
            self.show_unlock()
        else:
            self.show_setup()

    def back_to_notes(self, relock: bool):
        """ออกจากหน้าใส่รหัสตู้ (Esc/ย่อหน้าต่าง/ล็อค) → หน้าโน้ต; relock = ต้องใส่ PIN ใหม่"""
        if self.vault.is_unlocked or self.busy:
            return
        if relock:
            self.notes_open = False
        if self.notes_mode and not relock:
            return
        self.show_notes()

    def notes_idle(self, idle_sec: float, limit: float):
        """ไม่มีการใช้งานนาน: หน้าใส่รหัสตู้ → กลับหน้าโน้ต, หน้าโน้ตที่มี PIN → ล็อคโน้ต"""
        if self.vault.is_unlocked or self.busy or idle_sec <= limit:
            return
        if not self.notes_mode or (self.notes_open and self.pin_store.is_set()):
            self.back_to_notes(True)

    def notes_wheel(self, e) -> bool:
        c = self._notes_canvas
        if not self.notes_mode or c is None:
            return False
        try:
            if not c.winfo_exists():
                return True
            if e.num == 4:
                n = -1
            elif e.num == 5:
                n = 1
            elif sys.platform == "darwin":
                n = -e.delta
            else:
                n = -int(e.delta / 120) or (-1 if e.delta > 0 else 1)
            c.yview_scroll(n * 2, "units")
        except tk.TclError:
            pass
        return True

    # ---------------------------------------------------------- screens
    def show_notes(self):
        self._enter_notes_mode()
        if self.pin_store.is_set() and not self.notes_open:
            self._show_pin_unlock()
        else:
            self._show_notes_list()

    def _page(self) -> tk.Frame:
        self._cancel_hold()
        self._pin_keyhandler = None
        if self._pin_tick is not None:
            try:
                self.root.after_cancel(self._pin_tick)
            except tk.TclError:
                pass
            self._pin_tick = None
        self._notes_canvas = None
        self.clear()
        f = tk.Frame(self.container, bg=NC["bg"])
        f.pack(fill="both", expand=True)
        return f

    def _icon_btn(self, parent, text, cmd, tip=None, fg=None):
        b = tk.Label(parent, text=text, bg=NC["bg"], fg=fg or NC["muted"], cursor="hand2",
                     font=(self.font_family, 15), padx=8, pady=2)
        b.bind("<Button-1>", lambda _e: cmd())
        b.bind("<Enter>", lambda _e: b.config(bg=NC["card_hover"]))
        b.bind("<Leave>", lambda _e: b.config(bg=NC["bg"]))
        return b

    def _show_notes_list(self):
        page = self._page()
        notes = self.notes_store.load()
        ff = self.font_family

        head = tk.Frame(page, bg=NC["bg"])
        head.pack(fill="x", padx=(28, 16), pady=(18, 6))
        tcol = tk.Frame(head, bg=NC["bg"])
        tcol.pack(side="left", fill="x", expand=True)
        tk.Label(tcol, text="โน้ต", bg=NC["bg"], fg=NC["fg"], font=(ff, 24, "bold")).pack(anchor="w")
        sub = tk.Label(tcol, bg=NC["bg"], fg=NC["muted"], font=(ff, 11))
        sub.pack(anchor="w")
        btns = tk.Frame(head, bg=NC["bg"])
        btns.pack(side="right")

        add_bar = tk.Frame(page, bg=NC["bg"])
        entry = tk.Entry(add_bar, bg=NC["card"], fg=NC["fg"], insertbackground=NC["fg"], relief="flat",
                         font=(ff, 13), highlightthickness=2, highlightbackground=NC["line"],
                         highlightcolor=NC["ink"])

        body = tk.Frame(page, bg=NC["bg"])
        body.pack(fill="both", expand=True, padx=(16, 8))
        cv = tk.Canvas(body, bg=NC["bg"], highlightthickness=0, bd=0)
        sb = tk.Scrollbar(body, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        cv.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(cv, bg=NC["bg"])
        win = cv.create_window(0, 0, window=inner, anchor="nw")
        self._notes_canvas = cv

        def on_inner(_e=None):
            cv.configure(scrollregion=cv.bbox("all"))
            need = inner.winfo_reqheight() > cv.winfo_height()
            if need and not sb.winfo_ismapped():
                sb.pack(side="right", fill="y")
            elif not need and sb.winfo_ismapped():
                sb.pack_forget()
        inner.bind("<Configure>", on_inner)
        cv.bind("<Configure>", lambda e: (cv.itemconfigure(win, width=e.width), on_inner()))

        def persist():
            try:
                self.notes_store.save(notes)
            except OSError as ex:
                messagebox.showerror("โน้ต", f"บันทึกโน้ตไม่ได้: {ex}", parent=self.root)

        def render():
            for w in inner.winfo_children():
                w.destroy()
            left = sum(1 for n in notes if not n["d"])
            sub.config(text="ยังไม่มีรายการ" if not notes else f"เหลือ {left} จาก {len(notes)} รายการ")
            for w in btns.winfo_children():
                w.destroy()
            if any(n["d"] for n in notes):
                self._icon_btn(btns, "🧹", clear_done).pack(side="left")
            if self.pin_store.is_set():
                self._icon_btn(btns, "🔒", self.notes_lock_now).pack(side="left")
            self._icon_btn(btns, "⚙", self._show_notes_settings).pack(side="left")
            if not notes:
                tk.Label(inner, text="คลิก + เพื่อเพิ่มสิ่งที่ต้องทำ", bg=NC["bg"], fg=NC["muted"],
                         font=(ff, 12)).pack(pady=80)
                return
            for n in notes:
                row(n)
            tk.Frame(inner, bg=NC["bg"], height=90).pack()          # เว้นที่ให้ปุ่ม +

        def row(n):
            card = tk.Frame(inner, bg=NC["card"], highlightthickness=1, highlightbackground=NC["line"])
            card.pack(fill="x", pady=4, padx=(0, 8))
            box = tk.Label(card, text="☑" if n["d"] else "☐", bg=NC["card"],
                           fg=NC["ink"] if n["d"] else NC["muted"], font=(ff, 16), cursor="hand2", padx=10)
            box.pack(side="left")
            txt = tk.Label(card, text=n["t"], bg=NC["card"], fg=NC["muted"] if n["d"] else NC["fg"],
                           font=(ff, 12, "overstrike") if n["d"] else (ff, 12), anchor="w", justify="left",
                           cursor="hand2", pady=10)
            txt.pack(side="left", fill="x", expand=True)
            card.bind("<Configure>", lambda e: txt.config(wraplength=max(100, e.width - 110)))
            x = tk.Label(card, text="✕", bg=NC["card"], fg=NC["muted"], font=(ff, 12), cursor="hand2", padx=12)
            x.pack(side="right")

            def toggle(_e=None):
                n["d"] = not n["d"]
                persist()
                render()

            def delete(_e=None):
                notes.remove(n)
                persist()
                render()
            box.bind("<Button-1>", toggle)
            txt.bind("<Button-1>", toggle)
            x.bind("<Button-1>", delete)
            x.bind("<Enter>", lambda _e: x.config(fg=NC["danger"]))
            x.bind("<Leave>", lambda _e: x.config(fg=NC["muted"]))

        def clear_done():
            notes[:] = [n for n in notes if not n["d"]]
            persist()
            render()

        def open_add():
            if add_bar.winfo_ismapped():
                entry.focus_set()
                return
            add_bar.pack(fill="x", padx=24, pady=(0, 8), before=body)
            entry.delete(0, "end")
            entry.focus_set()

        def close_add(_e=None):
            entry.delete(0, "end")
            add_bar.pack_forget()
            return "break"

        def add(_e=None):
            t = entry.get().strip()
            if t:
                notes.insert(0, {"id": int(time.time() * 1000), "t": t[:2000], "d": False})
                persist()
                render()
            close_add()
            return "break"

        entry.pack(side="left", fill="x", expand=True, ipady=6)
        ok = tk.Label(add_bar, text="เพิ่ม", bg=NC["accent"], fg=NC["on_accent"], font=(ff, 12, "bold"),
                      padx=16, pady=6, cursor="hand2")
        ok.pack(side="left", padx=(8, 0))
        ok.bind("<Button-1>", add)
        cancel = tk.Label(add_bar, text="ยกเลิก", bg=NC["bg"], fg=NC["muted"], font=(ff, 12), padx=10, cursor="hand2")
        cancel.pack(side="left")
        cancel.bind("<Button-1>", close_add)
        entry.bind("<Return>", add)
        entry.bind("<Escape>", close_add)

        # ปุ่ม + : คลิก = เพิ่มโน้ต, กดค้าง 2 วิ = หน้าใส่รหัสตู้ (ไม่มีอะไรบอกใบ้)
        fab = tk.Canvas(page, width=64, height=64, bg=NC["bg"], highlightthickness=0, bd=0, cursor="hand2")
        fab.create_oval(3, 5, 61, 63, fill="#EADFC2", outline="")            # เงา
        circle = fab.create_oval(2, 2, 60, 60, fill=NC["accent"], outline="")
        fab.create_text(31, 30, text="+", fill=NC["on_accent"], font=(ff, 26, "bold"))
        fab.place(relx=1.0, rely=1.0, x=-28, y=-24, anchor="se")
        st = {"down": False, "fired": False}

        def press(_e):
            st["down"], st["fired"] = True, False
            self._cancel_hold()

            def fire():
                self._hold_job = None
                if st["down"]:
                    st["fired"] = True
                    self.reveal_vault()
            self._hold_job = self.root.after(HOLD_MS, fire)

        def release(e):
            was = st["down"]
            st["down"] = False
            self._cancel_hold()
            inside = 0 <= e.x < fab.winfo_width() and 0 <= e.y < fab.winfo_height()
            if was and not st["fired"] and inside:
                open_add()

        def leave(_e):
            fab.itemconfigure(circle, fill=NC["accent"])
            if st["down"]:                       # ลากออกนอกปุ่ม = ยกเลิก
                st["down"] = False
                self._cancel_hold()
        fab.bind("<ButtonPress-1>", press)
        fab.bind("<ButtonRelease-1>", release)
        fab.bind("<Enter>", lambda _e: fab.itemconfigure(circle, fill=NC["accent_hover"]))
        fab.bind("<Leave>", leave)
        render()

    def _cancel_hold(self):
        if getattr(self, "_hold_job", None) is not None:
            try:
                self.root.after_cancel(self._hold_job)
            except tk.TclError:
                pass
            self._hold_job = None

    def notes_lock_now(self):
        self.notes_open = False
        self.show_notes()

    # ---------------------------------------------------------- PIN pad page
    def _pin_page(self, title, sub, on_done, back=None, forgot=None, uses_lockout=False):
        """หน้าใส่ PIN: on_done(pin) คืนข้อความผิดพลาด (str) หรือ None ถ้าสำเร็จ (on_done พาไปหน้าต่อเอง)"""
        page = self._page()
        ff = self.font_family
        val = []
        top = tk.Frame(page, bg=NC["bg"], height=44)
        top.pack(fill="x", padx=12, pady=(10, 0))
        if back is not None:
            self._icon_btn(top, "←", back, fg=NC["fg"]).pack(side="left")
        f = tk.Frame(page, bg=NC["bg"])
        f.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(f, text="🔒", bg=NC["bg"], fg=NC["ink"], font=(ff, 30)).pack()
        tk.Label(f, text=title, bg=NC["bg"], fg=NC["fg"], font=(ff, 20, "bold")).pack(pady=(4, 0))
        tk.Label(f, text=sub, bg=NC["bg"], fg=NC["muted"], font=(ff, 11)).pack()
        dots = tk.Canvas(f, width=8 * 26, height=26, bg=NC["bg"], highlightthickness=0)
        dots.pack(pady=(14, 4))
        msg = tk.Label(f, text=" ", bg=NC["bg"], fg=NC["danger"], font=(ff, 11))
        msg.pack(pady=(0, 10))
        pad = tk.Frame(f, bg=NC["bg"])
        pad.pack()
        keys = {}
        state = {"busy": False}

        def blocked() -> int:
            return self.pin_store.wait_left() if uses_lockout else 0

        def draw():
            dots.delete("all")
            n = max(PIN_MIN, len(val))
            x0 = (8 * 26 - n * 26) // 2 + 6
            for i in range(n):
                on = i < len(val)
                dots.create_oval(x0 + i * 26, 6, x0 + i * 26 + 14, 20,
                                 fill=NC["accent"] if on else NC["bg"], outline=NC["accent"] if on else NC["muted"],
                                 width=1.5)
            wl = blocked()
            dis = state["busy"] or wl > 0
            for k, b in keys.items():
                en = not dis and (len(val) > 0 if k == "⌫" else len(val) >= PIN_MIN if k == "✓"
                                  else len(val) < PIN_MAX)
                b.config(fg=(NC["on_accent"] if k == "✓" else NC["fg"]) if en else "#C9C3B5",
                         bg=NC["accent"] if (k == "✓" and en) else NC["card"])
                b.enabled = en

        def tick():
            self._pin_tick = None
            wl = blocked()
            if wl > 0:
                msg.config(text=f"ใส่รหัสผิดหลายครั้ง – รออีก {_fmt_wait(wl)}")
                self._pin_tick = self.root.after(500, tick)
            elif msg.cget("text").startswith("ใส่รหัสผิดหลายครั้ง"):
                msg.config(text=" ")
            draw()

        def press(k):
            if state["busy"] or blocked() > 0:
                return
            if k == "⌫":
                if val:
                    val.pop()
            elif k == "C":
                val.clear()
            elif k == "✓":
                if len(val) < PIN_MIN:
                    return
                pin = "".join(val)
                val.clear()
                state["busy"] = True
                msg.config(text="กำลังตรวจรหัส…", fg=NC["muted"])
                draw()
                self.root.update_idletasks()
                try:
                    err = on_done(pin)
                finally:
                    state["busy"] = False
                if err is None:
                    return                         # on_done เปลี่ยนหน้าไปแล้ว
                try:
                    msg.config(text=err, fg=NC["danger"])
                except tk.TclError:
                    return
                tick()
                return
            elif len(val) < PIN_MAX:
                val.append(k)
            if msg.cget("text") and not msg.cget("text").startswith("ใส่รหัสผิดหลายครั้ง"):
                msg.config(text=" ")
            draw()

        for r, row in enumerate([["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"], ["⌫", "0", "✓"]]):
            for c, k in enumerate(row):
                b = tk.Label(pad, text=k, width=4, bg=NC["card"], fg=NC["fg"], font=(ff, 18), pady=8,
                             cursor="hand2", highlightthickness=1, highlightbackground=NC["line"])
                b.grid(row=r, column=c, padx=6, pady=6)
                b.enabled = True
                b.bind("<Button-1>", lambda _e, k=k: press(k))
                if k == "⌫":
                    b.bind("<Button-3>", lambda _e: press("C"))
                keys[k] = b

        def on_key(e):
            ch = e.char
            if ch and ch.isdigit() and ch.isascii():
                press(ch)
            elif e.keysym == "BackSpace":
                press("⌫")
            elif e.keysym in ("Return", "KP_Enter"):
                press("✓")
            elif e.keysym == "Escape" and back is not None:
                back()
        self._pin_keyhandler = on_key

        tk.Label(f, text="พิมพ์ตัวเลขจากคีย์บอร์ดได้ • Enter = ยืนยัน", bg=NC["bg"], fg=NC["muted"],
                 font=(ff, 9)).pack(pady=(8, 0))
        if forgot is not None:
            lk = tk.Label(f, text="ลืมรหัส?", bg=NC["bg"], fg=NC["muted"], font=(ff, 11, "underline"),
                          cursor="hand2")
            lk.pack(pady=(10, 0))
            lk.bind("<Button-1>", lambda _e: forgot())
        page.focus_set()
        tick()

    def _pin_key_dispatch(self, e):
        h = self._pin_keyhandler
        if h is not None and self.notes_mode:
            h(e)

    def _show_pin_unlock(self):
        def done(pin):
            if self.pin_store.verify(pin):
                self.notes_open = True
                self._show_notes_list()
                return None
            f = self.pin_store.fails()
            return (f"รหัสไม่ถูกต้อง (เหลืออีก {FREE_TRIES - f} ครั้งก่อนต้องรอ)" if f < FREE_TRIES
                    else f"รหัสไม่ถูกต้อง {f} ครั้ง")

        def forgot():
            ok = self.dlg(messagebox.askyesno, "ลืมรหัส",
                          "รีเซ็ตได้ด้วยการลบโน้ตทั้งหมดในแอปนี้แล้วเอารหัสออก\n\n"
                          "โน้ตทุกรายการจะถูกลบถาวร กู้คืนไม่ได้\n\nลบโน้ตทั้งหมด?", icon="warning", default="no")
            if ok:
                self.notes_store.save([])
                self.pin_store.clear()
                self.notes_open = True
                self._show_notes_list()

        self._pin_page("โน้ต", "ใส่รหัสเพื่อเปิดโน้ต", done, forgot=forgot, uses_lockout=True)

    # ---------------------------------------------------------- settings
    def _show_notes_settings(self, info=None):
        page = self._page()
        ff = self.font_family
        top = tk.Frame(page, bg=NC["bg"])
        top.pack(fill="x", padx=12, pady=(14, 6))
        self._icon_btn(top, "←", self._show_notes_list, fg=NC["fg"]).pack(side="left")
        tk.Label(top, text="ตั้งค่า", bg=NC["bg"], fg=NC["fg"], font=(ff, 18, "bold")).pack(side="left", padx=6)
        wrap = tk.Frame(page, bg=NC["bg"])
        wrap.pack(fill="x", padx=36, pady=(10, 0))
        tk.Label(wrap, text="รหัสล็อคโน้ต", bg=NC["bg"], fg=NC["muted"], font=(ff, 11)).pack(anchor="w", pady=(0, 6))
        box = tk.Frame(wrap, bg=NC["card"], highlightthickness=1, highlightbackground=NC["line"])
        box.pack(fill="x")
        has = self.pin_store.is_set()

        def item(icon, title, sub, cmd):
            r = tk.Frame(box, bg=NC["card"], cursor="hand2")
            r.pack(fill="x")
            a = tk.Label(r, text=icon, bg=NC["card"], fg=NC["ink"], font=(ff, 15), width=3)
            a.pack(side="left", padx=(8, 4), pady=10)
            col = tk.Frame(r, bg=NC["card"])
            col.pack(side="left", fill="x", expand=True)
            t = tk.Label(col, text=title, bg=NC["card"], fg=NC["fg"], font=(ff, 13), anchor="w")
            t.pack(anchor="w")
            ws = [r, a, col, t]
            if sub:
                s = tk.Label(col, text=sub, bg=NC["card"], fg=NC["muted"], font=(ff, 10), anchor="w")
                s.pack(anchor="w")
                ws.append(s)
            for w in ws:
                w.bind("<Button-1>", lambda _e: cmd())
                w.bind("<Enter>", lambda _e: [x.config(bg=NC["card_hover"]) for x in ws])
                w.bind("<Leave>", lambda _e: [x.config(bg=NC["card"]) for x in ws])

        if not has:
            item("🔒", "ตั้งรหัสล็อคโน้ต", "ต้องใส่รหัสทุกครั้งที่เปิดโปรแกรม", self._pin_new)
        else:
            item("🔒", "ล็อคตอนนี้", "ปิดโน้ตจนกว่าจะใส่รหัส", self.notes_lock_now)
            item("🔑", "เปลี่ยนรหัส", None, lambda: self._pin_verify_then("change"))
            item("🔓", "ปิดรหัสล็อค", "เปิดโปรแกรมแล้วเห็นโน้ตทันที", lambda: self._pin_verify_then("remove"))
        tk.Label(wrap, text=("✓ เปิดใช้รหัสล็อคอยู่ • ล็อคเองเมื่อย่อหน้าต่าง ล็อคหน้าจอ หรือไม่ได้ใช้งาน"
                             if has else f"ตั้งรหัสเป็นตัวเลข {PIN_MIN}–{PIN_MAX} หลัก"),
                 bg=NC["bg"], fg=NC["muted"], font=(ff, 10)).pack(anchor="w", pady=(10, 0))
        if info:
            tk.Label(wrap, text=info, bg=NC["bg"], fg=NC["ink"], font=(ff, 11, "bold")).pack(anchor="w", pady=(8, 0))

    def _pin_verify_then(self, what):
        def done(pin):
            if not self.pin_store.verify(pin):
                return "รหัสไม่ถูกต้อง"
            if what == "remove":
                self.pin_store.clear()
                self._show_notes_settings("✓ ปิดรหัสล็อคแล้ว")
            else:
                self._pin_new(changing=True)
            return None
        self._pin_page("ใส่รหัสปัจจุบัน", "เพื่อปิดรหัสล็อค" if what == "remove" else "เพื่อเปลี่ยนรหัส",
                       done, back=self._show_notes_settings, uses_lockout=True)

    def _pin_new(self, changing=False, err=None):
        def done(pin):
            self._pin_confirm(pin, changing)
            return None
        self._pin_page("ตั้งรหัสใหม่", f"ตัวเลข {PIN_MIN}–{PIN_MAX} หลัก", done, back=self._show_notes_settings)
        if err:
            self.root.after(10, lambda: self._flash_msg(err))

    def _flash_msg(self, text):
        # ข้อความในหน้า PIN อยู่ใต้จุด – หาแล้วตั้งค่า
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, tk.Label) and c.cget("fg") == NC["danger"]:
                    c.config(text=text)
                    return True
                if walk(c):
                    return True
            return False
        try:
            walk(self.container)
        except tk.TclError:
            pass

    def _pin_confirm(self, first, changing):
        def done(pin):
            if pin != first:
                self._pin_new(changing, err="รหัสไม่ตรงกัน – เริ่มตั้งใหม่")
                return None
            self.pin_store.set_pin(pin)
            self.notes_open = True
            self._show_notes_settings("✓ เปลี่ยนรหัสแล้ว" if changing else "✓ ตั้งรหัสล็อคแล้ว")
            return None
        self._pin_page("ใส่รหัสอีกครั้ง", "เพื่อยืนยัน", done, back=self._show_notes_settings)
