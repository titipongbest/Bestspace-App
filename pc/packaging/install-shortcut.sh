#!/usr/bin/env bash
# เพิ่ม BestSpace ในเมนูแอปของ Ubuntu (ไม่ต้องใช้ sudo) – ตัวโปรแกรมอยู่ที่เดิม
set -e
here="$(dirname "$(readlink -f "$0")")"
chmod +x "$here/BestSpace"
mkdir -p ~/.local/share/applications
cat > ~/.local/share/applications/bestspace.desktop <<EOD
[Desktop Entry]
Type=Application
Name=BestSpace
Comment=ตู้เซฟไฟล์เข้ารหัส
Exec="$here/BestSpace"
Path=$here
Icon=dialog-password
Terminal=false
Categories=Utility;Security;
EOD
echo "เพิ่มในเมนูแอปแล้ว (ค้นหา BestSpace) – ถ้าย้ายโฟลเดอร์นี้ ให้รันสคริปต์นี้ใหม่"
