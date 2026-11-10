"""
BestSpace player – เล่นวิดีโอ/เสียงในแอป โดยไม่มีไฟล์ถอดรหัสลงดิสก์

ข้อมูลไหล:  ไฟล์ .bsf (เข้ารหัส) → DecryptedReader (ถอดทีละก้อน 1 MiB ใน RAM)
            → PyAV/ffmpeg (demux + decode) → ภาพ: PIL → Tk  |  เสียง: PCM → sounddevice
นาฬิกาหลักใช้เสียง (ภาพตามเสียง) ถ้าไม่มีเสียง/ไม่มีลำโพง ใช้นาฬิกาของเครื่องแทน
"""
from __future__ import annotations

import collections
import io
import threading
import time

import av
from PIL import Image

try:
    import numpy as np
    import sounddevice as sd
    SD_OK = True
except Exception:  # noqa: BLE001  (ไม่มี PortAudio / numpy)
    sd = None
    np = None
    SD_OK = False

RATE = 48000
VQ_SOFT = 8          # จำนวนเฟรมภาพที่ถอดล่วงหน้าตามปกติ
VQ_HARD = 48         # เพดานกรณีเสียงมาช้า (ไฟล์ interleave ไม่ดี)
AUDIO_AHEAD = 2.0    # วินาทีเสียงที่ถอดล่วงหน้า

_TRANSPOSE = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
              270: Image.Transpose.ROTATE_270}


def frame_rotation(frame) -> int:
    """องศาที่ต้องหมุนภาพ (คลิปแนวตั้งจากมือถือมักเก็บแนวนอน + display matrix)"""
    try:
        r = int(round(getattr(frame, "rotation", 0) or 0)) % 360
    except Exception:  # noqa: BLE001
        return 0
    return r if r in _TRANSPOSE else 0


def frame_to_image(frame, box=None) -> Image.Image:
    """แปลงเฟรมเป็น PIL ให้พอดีกรอบ box=(w,h) (ย่อด้วย ffmpeg swscale – เร็วกว่า PIL มาก)"""
    rot = frame_rotation(frame)
    w, h = frame.width, frame.height
    if box:
        dw, dh = (h, w) if rot in (90, 270) else (w, h)
        s = min(box[0] / dw, box[1] / dh, 2.0)
        tw, th = max(2, int(w * s) // 2 * 2), max(2, int(h * s) // 2 * 2)
        img = frame.to_image(width=tw, height=th)
    else:
        img = frame.to_image()
    return img.transpose(_TRANSPOSE[rot]) if rot else img


class Player:
    def __init__(self, open_reader, want_audio: bool = True, output_stream=None, formats=None):
        """open_reader: callable คืน file-like ที่ seek ได้ (DecryptedReader)
        output_stream: ใช้ทดสอบเท่านั้น (แทน sounddevice.OutputStream)"""
        self._open_reader = open_reader
        self._formats = formats
        self._want_audio = want_audio and (SD_OK or output_stream is not None)
        self._stream_factory = output_stream or (sd.OutputStream if SD_OK else None)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._stop = threading.Event()
        self.ready = threading.Event()
        self.error = None
        self.audio_error = None
        # ข้อมูลไฟล์
        self.duration = 0.0
        self.has_video = False
        self.has_audio = False
        # คิว
        self._vq = collections.deque()          # (pts, PIL.Image)
        self._abuf = collections.deque()        # np.int16 (n, 2)
        self._abuf_n = 0
        # สถานะ
        self._box = (960, 540)
        self.disp_size = None      # ขนาดภาพจริงของวิดีโอ (หลังหมุน) – ใช้คำนวณการซูม
        self.paused = False
        self.volume = 1.0
        self.muted = False
        self._seek_req = None
        self._eof = False
        self._out = None
        self._audio_mode = False
        self._a_base = None
        self._a_played = 0
        self._a_progress_t = time.monotonic()
        self._w_base = 0.0
        self._w_t0 = None
        self._pos = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------ public API
    def set_box(self, w: int, h: int):
        self._box = (max(16, int(w)), max(16, int(h)))

    def clock(self) -> float:
        with self._lock:
            return self._clock_locked()

    def _clock_locked(self) -> float:
        now = time.monotonic()
        if self._audio_mode:
            if self._a_base is None:
                return self._w_base
            if (not self.paused and self._seek_req is None
                    and now - self._a_progress_t > 0.4 and not self._abuf
                    and (self._eof or len(self._vq) >= VQ_SOFT)):
                # เสียงหมด/ขาด แต่ภาพยังมี → สลับไปใช้นาฬิกาเครื่อง
                t = self._a_base + self._a_played / RATE - self._latency()
                self._audio_mode = False
                self._w_base, self._w_t0 = t, now
                return t
            return max(self._w_base, self._a_base + self._a_played / RATE - self._latency())
        if self.paused or self._w_t0 is None:
            return self._w_base
        return self._w_base + (now - self._w_t0)

    def _latency(self) -> float:
        try:
            lat = self._out.latency if self._out is not None else 0.0
            return float(lat[0] if isinstance(lat, (tuple, list)) else lat)
        except Exception:  # noqa: BLE001
            return 0.0

    def position(self) -> float:
        return self._pos

    @property
    def ended(self) -> bool:
        with self._lock:
            return self._eof and not self._vq and not self._abuf and self._seek_req is None

    def take_frame(self):
        """เรียกจาก main thread ทุก ~10ms: คืนเฟรมล่าสุดที่ถึงเวลาแสดง (หรือ None)"""
        with self._lock:
            clock = self._clock_locked()
            out = None
            while self._vq and self._vq[0][0] <= clock + 0.008:
                out = self._vq.popleft()
            if (out is not None and not self._audio_mode and self._w_t0 is None
                    and not self.paused):
                self._w_base, self._w_t0 = out[0], time.monotonic()   # เริ่มนาฬิกาที่เฟรมแรก
            if out is not None:
                self._pos = out[0]
            elif not self.has_video:
                self._pos = clock
            if self._eof and not self._vq and self.has_video:
                self._pos = max(self._pos, clock)
            if self.duration:
                self._pos = min(self._pos, self.duration)
            self._cond.notify_all()
            return out[1] if out else None

    def toggle(self):
        self.set_paused(not self.paused)

    def set_paused(self, p: bool):
        with self._lock:
            if p == self.paused:
                return
            if p:
                self._w_base = self._clock_locked()
                self._w_t0 = None
                self.paused = True
            else:
                self.paused = False
                if not self._audio_mode:
                    self._w_t0 = time.monotonic()
                self._a_progress_t = time.monotonic()

    def seek(self, t: float):
        t = max(0.0, min(t, max(0.0, self.duration - 0.05))) if self.duration else max(0.0, t)
        with self._lock:
            self._seek_req = t
            self._pos = t
            self._cond.notify_all()

    def restart_if_ended(self) -> bool:
        if self.ended:
            self.seek(0)
            self.set_paused(False)
            return True
        return False

    def close(self):
        self._stop.set()
        with self._lock:
            self._cond.notify_all()
        out, self._out = self._out, None
        if out is not None:
            try:
                out.stop()
                out.close()
            except Exception:  # noqa: BLE001
                pass
        self._thread.join(timeout=2)
        with self._lock:
            self._vq.clear()
            self._abuf.clear()

    # ------------------------------------------------------------ audio callback
    def _audio_cb(self, outdata, frames, _time, _status):
        n = 0
        with self._lock:
            if not (self.paused or self._seek_req is not None or self._a_base is None
                    or not self._audio_mode):
                while n < frames and self._abuf:
                    a = self._abuf[0]
                    k = min(frames - n, len(a))
                    outdata[n:n + k] = a[:k]
                    if k == len(a):
                        self._abuf.popleft()
                    else:
                        self._abuf[0] = a[k:]
                    n += k
                if n:
                    self._abuf_n -= n
                    self._a_played += n
                    self._a_progress_t = time.monotonic()
                self._cond.notify_all()
            vol = 0.0 if self.muted else self.volume
        outdata[n:] = 0
        if n and vol < 0.999:
            outdata[:n] = (outdata[:n].astype(np.float32) * vol).astype(np.int16)

    # ------------------------------------------------------------ decode thread
    def _run(self):
        raw = box = None
        try:
            raw = self._open_reader()
            copts = {"format_whitelist": self._formats} if self._formats else {}
            box = av.open(io.BufferedReader(raw, buffer_size=256 * 1024), mode="r",
                          container_options=copts)
            vs = box.streams.video[0] if box.streams.video else None
            ast = box.streams.audio[0] if box.streams.audio else None
            # ไฟล์ mp3 ที่มีภาพปก = attached_pic (ไม่ใช่วิดีโอจริง)
            if vs is not None and vs.disposition & getattr(av.stream.Disposition, "attached_pic", 0):
                vs = None
            if vs is None and ast is None:
                raise ValueError("ไม่พบสตรีมภาพหรือเสียง")
            if vs is not None:
                vs.thread_type = "AUTO"
            if box.duration:
                self.duration = box.duration / av.time_base
            else:
                for s in (vs, ast):
                    if s is not None and s.duration and s.time_base:
                        self.duration = max(self.duration, float(s.duration * s.time_base))
            self.has_video = vs is not None
            self.has_audio = ast is not None
            use_audio = self.has_audio and self._want_audio
            if use_audio:
                try:
                    self._out = self._stream_factory(samplerate=RATE, channels=2, dtype="int16",
                                                     callback=self._audio_cb)
                    self._out.start()
                    self._audio_mode = True
                except Exception as ex:  # noqa: BLE001
                    self._out = None
                    self.audio_error = str(ex)
                    use_audio = False
            streams = [s for s in (vs, ast if use_audio else None) if s is not None]
        except Exception as ex:  # noqa: BLE001
            self.error = str(ex)
            self.ready.set()
            self._close_src(box, raw)
            return
        self.ready.set()

        resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE) if use_audio else None
        demux = box.demux(streams)
        skip_until = 0.0
        try:
            while not self._stop.is_set():
                with self._lock:
                    target = self._seek_req
                if target is not None:
                    try:
                        box.seek(int(target * av.time_base), backward=True, any_frame=False)
                    except Exception:  # noqa: BLE001
                        box.seek(0)
                    for s in streams:
                        try:
                            s.codec_context.flush_buffers()
                        except Exception:  # noqa: BLE001
                            pass
                    if use_audio:
                        resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE)
                    demux = box.demux(streams)
                    skip_until = target
                    with self._lock:
                        self._vq.clear()
                        self._abuf.clear()
                        self._abuf_n = 0
                        self._a_base = None
                        self._a_played = 0
                        self._eof = False
                        self._audio_mode = self._out is not None
                        self._w_base, self._w_t0 = target, None
                        if self._seek_req == target:
                            self._seek_req = None
                    continue
                try:
                    pkt = next(demux)
                except StopIteration:
                    with self._lock:
                        self._eof = True
                        while (not self._stop.is_set() and self._seek_req is None):
                            self._cond.wait(0.1)
                    continue
                try:
                    frames = pkt.decode()
                except Exception:  # noqa: BLE001  (แพ็กเก็ตเสีย ข้ามไป)
                    continue
                for fr in frames:
                    if self._stop.is_set() or self._seek_req is not None:
                        break
                    if fr.pts is None:
                        continue
                    t = float(fr.pts * fr.time_base)
                    if isinstance(fr, av.VideoFrame):
                        if t < skip_until - 0.02:
                            continue
                        if self.disp_size is None:
                            rot = frame_rotation(fr)
                            self.disp_size = ((fr.height, fr.width) if rot in (90, 270)
                                              else (fr.width, fr.height))
                        img = frame_to_image(fr, self._box)
                        with self._lock:
                            while (not self._stop.is_set() and self._seek_req is None
                                   and (len(self._vq) >= VQ_HARD or (
                                        len(self._vq) >= VQ_SOFT and (
                                            not self._audio_mode or self._abuf_n > RATE // 2)))):
                                self._cond.wait(0.05)
                            if self._seek_req is None:
                                self._vq.append((t, img))
                    elif resampler is not None:
                        for rf in resampler.resample(fr):
                            arr = rf.to_ndarray().reshape(-1, 2)
                            rt = float(rf.pts * rf.time_base) if rf.pts is not None else t
                            if rt < skip_until:
                                cut = int((skip_until - rt) * RATE)
                                if cut >= len(arr):
                                    continue
                                arr, rt = arr[cut:], skip_until
                            with self._lock:
                                while (not self._stop.is_set() and self._seek_req is None
                                       and self._abuf_n > AUDIO_AHEAD * RATE):
                                    self._cond.wait(0.05)
                                if self._seek_req is not None:
                                    break
                                if self._a_base is None:
                                    self._a_base = rt
                                    self._a_progress_t = time.monotonic()
                                self._abuf.append(arr)
                                self._abuf_n += len(arr)
        except Exception as ex:  # noqa: BLE001
            self.error = str(ex)
            with self._lock:
                self._eof = True
        finally:
            self._close_src(box, raw)

    @staticmethod
    def _close_src(box, raw):
        for o in (box, raw):
            try:
                if o is not None:
                    o.close()
            except Exception:  # noqa: BLE001
                pass
