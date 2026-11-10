#!/usr/bin/env bash
# BestSpace (Ubuntu) - รันจากซอร์ส: ครั้งแรกติดตั้งไลบรารีลง .venv ให้เอง
# ดับเบิลคลิกแล้วไม่มีอะไรเกิดขึ้น: คลิกขวาที่ไฟล์นี้ > Run as a Program  หรือรันใน Terminal:  bash run_ubuntu.sh
SELF="$(readlink -f "$0")"
cd "$(dirname "$SELF")" || exit 1

# เปิดจากหน้าต่างไฟล์ (ไม่มี Terminal) + ต้องติดตั้งครั้งแรก → เปิด Terminal ให้เห็นความคืบหน้า/ใส่รหัสผ่าน sudo ได้
if [ ! -f .venv/ready ] && [ ! -t 0 ] && [ -z "$BESTSPACE_IN_TERM" ] && [ -n "$DISPLAY$WAYLAND_DISPLAY" ]; then
  export BESTSPACE_IN_TERM=1
  for t in gnome-terminal x-terminal-emulator konsole xfce4-terminal; do
    if command -v "$t" >/dev/null; then
      if [ "$t" = gnome-terminal ]; then exec gnome-terminal -- bash "$SELF" "$@"; else exec "$t" -e bash "$SELF" "$@"; fi
    fi
  done
fi

# ใช้ Python ของระบบ (python3-tk จาก apt ใช้ได้กับตัวนี้)
PY=/usr/bin/python3; [ -x "$PY" ] || PY=python3

fail() {
  echo; echo "❌ $1"
  command -v zenity >/dev/null && [ ! -t 0 ] && zenity --error --text="BestSpace: $1" 2>/dev/null
  [ -n "$BESTSPACE_IN_TERM" ] && read -rp "กด Enter เพื่อปิด"
  exit 1
}

if [ ! -f .venv/ready ]; then           # .venv/ready เขียนหลังติดตั้งครบเท่านั้น (ติดตั้งค้าง = ทำใหม่)
  missing=""
  "$PY" -c "import tkinter" 2>/dev/null || missing="$missing python3-tk"
  "$PY" -c "import venv, ensurepip" 2>/dev/null || missing="$missing python3-venv"
  if [ -n "$missing" ]; then
    echo "ติดตั้งแพ็กเกจระบบ:$missing (ต้องใส่รหัสผ่านเครื่อง)"
    sudo apt-get install -y $missing || { sudo apt-get update && sudo apt-get install -y $missing; } \
      || fail "ติดตั้งแพ็กเกจระบบไม่สำเร็จ:$missing"
  fi
  # เสียงในวิดีโอ (ไม่บังคับ – ไม่มีก็เปิดโปรแกรมได้ แค่ไม่มีเสียง)
  ldconfig -p 2>/dev/null | grep -q libportaudio.so.2 || sudo apt-get install -y libportaudio2 \
    || echo "⚠ ติดตั้ง libportaudio2 ไม่ได้ – วิดีโอจะไม่มีเสียง (ใช้งานอื่นได้ตามปกติ)"
  # เลือก Python ที่มี tkinter (กันกรณีเครื่องมี Python หลายรุ่น)
  for c in /usr/bin/python3 /usr/bin/python3.14 /usr/bin/python3.13 /usr/bin/python3.12 /usr/bin/python3.11 /usr/bin/python3.10; do
    [ -x "$c" ] && "$c" -c "import tkinter, venv" 2>/dev/null && { PY="$c"; break; }
  done
  echo "ครั้งแรก: กำลังติดตั้งไลบรารีลง .venv (อาจใช้เวลาหลายนาที อย่าปิดหน้าต่างนี้)"
  rm -rf .venv
  "$PY" -m venv .venv || fail "สร้าง .venv ไม่สำเร็จ"
  .venv/bin/python -m pip install --upgrade pip || { rm -rf .venv; fail "ติดตั้งไม่สำเร็จ – ตรวจอินเทอร์เน็ตแล้วลองใหม่"; }
  .venv/bin/python -m pip install -r requirements.txt || { rm -rf .venv; fail "ติดตั้งไม่สำเร็จ – ตรวจอินเทอร์เน็ตแล้วลองใหม่"; }
  touch .venv/ready
fi

err=$(.venv/bin/python -c "import tkinter, PIL, cryptography, bestspace_core" 2>&1) \
  || fail "เปิดโปรแกรมไม่ได้: ${err##*$'\n'} – ลบโฟลเดอร์ .venv แล้วลองใหม่"
if [ -n "$BESTSPACE_IN_TERM" ]; then
  echo "✓ พร้อมแล้ว กำลังเปิด BestSpace – ปิดหน้าต่างนี้ได้"
  nohup .venv/bin/python bestspace.py "$@" >/dev/null 2>&1 &
  sleep 3
else
  exec .venv/bin/python bestspace.py "$@"
fi
