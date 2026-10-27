#!/usr/bin/env bash
# BestSpace (Ubuntu) - รันจากซอร์ส: ครั้งแรกติดตั้งไลบรารีให้เอง
set -e
cd "$(dirname "$(readlink -f "$0")")"
if [ ! -x .venv/bin/python ]; then
  missing=""
  python3 -c "import tkinter" 2>/dev/null || missing="$missing python3-tk"
  python3 -c "import venv, ensurepip" 2>/dev/null || missing="$missing python3-venv"
  ldconfig -p 2>/dev/null | grep -q libportaudio.so.2 || missing="$missing libportaudio2"
  if [ -n "$missing" ]; then
    echo "ติดตั้งแพ็กเกจระบบ:$missing (ต้องใส่รหัสผ่านเครื่อง)"
    sudo apt-get install -y $missing
  fi
  echo "กำลังติดตั้งครั้งแรก..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt || { rm -rf .venv; echo "ติดตั้งไม่สำเร็จ – ตรวจอินเทอร์เน็ตแล้วลองใหม่"; exit 1; }
fi
exec .venv/bin/python bestspace.py "$@"
