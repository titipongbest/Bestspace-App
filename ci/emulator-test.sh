#!/usr/bin/env bash
# รันบน emulator: ส่งไฟล์ลับเข้าเครื่อง → ใช้แอปจริง (RealUseTest) → เก็บผล → ไล่หาข้อมูลลับทั้งเครื่อง
set -uo pipefail
OUT=ci-out; source $OUT/vars.sh
note() { local t="$1"; shift; local m; m=$(printf '%s' "$*" | sed ':a;N;$!ba;s/%/%25/g;s/\n/%0A/g'); echo "::notice title=$t::$m"; }
adb wait-for-device
# ส่งไฟล์ลับเข้าเครื่องในฐานะผู้ใช้ปกติ (ผ่านระบบไฟล์ของ /sdcard เหมือนไฟล์จริง) ก่อนเปลี่ยนเป็น root
for f in $OUT/src/*; do adb push "$f" /sdcard/Download/ >/dev/null; done
adb root >/dev/null 2>&1; sleep 4; adb wait-for-device
adb shell settings put global window_animation_scale 0; adb shell settings put global transition_animation_scale 0
adb shell settings put global animator_duration_scale 0
adb shell "find /data/media/0 -type f 2>/dev/null" | sort > $OUT/files-before.txt
adb install -r -t app/build/outputs/apk/debug/app-debug.apk
adb install -r -t app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb logcat -c
adb shell am instrument -w -e M "$M" -e img "$IMG" -e vid "$VID" -e txt "$TXT" -e hImg "$H_IMG" -e hVid "$H_VID" \
  com.bestspace.vault.test/androidx.test.runner.AndroidJUnitRunner > $OUT/instrument.txt 2>&1
adb logcat -d > $OUT/logcat.txt
R=/sdcard/BSResults
adb pull $R/results.txt $OUT/ >/dev/null 2>&1; adb pull $R/mem.bin $OUT/ >/dev/null 2>&1; adb pull $R/keys.txt $OUT/ >/dev/null 2>&1
adb shell rm -rf $R
# ---- ผลทดสอบในแอป
[ -f $OUT/results.txt ] || echo "FAIL ไม่มีไฟล์ผลทดสอบ" > $OUT/results.txt
grep '^FAIL' $OUT/results.txt | head -20 | while IFS= read -r l; do echo "::error title=emulator::$l"; done
note "ผลทดสอบบน emulator (API $(adb shell getprop ro.build.version.sdk | tr -d '\r'))" "$(cat $OUT/results.txt)"
if grep -q "INSTRUMENTATION_FAILED\|Process crashed\|shortMsg" $OUT/instrument.txt; then
  echo "::error title=instrument::$(grep -m5 -E 'shortMsg|longMsg|Process crashed|Exception' $OUT/instrument.txt | tr '\n' ' ' | cut -c1-900)"
fi
grep -m8 -E "^\s+at |Exception|Error" $OUT/instrument.txt | head -8 | while IFS= read -r l; do echo "::warning title=instrument::$l"; done
# ---- หน่วยความจำตอนล็อค
python3 ci/scan.py $OUT > /dev/null; note "หน่วยความจำของแอปตอนล็อค" "$(cat $OUT/memscan.txt)"
rm -f $OUT/mem.bin
# ---- ไล่หารหัสลับทั้งเครื่อง (ไฟล์ทุกที่ที่อ่านได้ในฐานะ root)
adb shell "grep -rlaF '$M' /data/media /data/data /data/user_de /data/system /data/system_ce /data/system_de /data/misc /data/misc_ce /data/misc_de /data/local /data/anr /data/tombstones /data/vendor 2>/dev/null" \
  | tr -d '\r' | sort -u > $OUT/grep.txt
EXPECTED=$(grep -c "/BSExport/" $OUT/grep.txt)
grep -v "/BSExport/" $OUT/grep.txt > $OUT/leaks.txt
note "ไล่หาข้อมูลลับทั้งเครื่อง" "ไฟล์ที่ส่งออกเอง (ตั้งใจ): $EXPECTED
ไฟล์อื่นที่มีรหัสลับ: $(wc -l < $OUT/leaks.txt)
$(head -40 $OUT/leaks.txt)"
[ -s $OUT/leaks.txt ] && echo "::error title=leak::พบข้อมูลลับนอกตู้ $(wc -l < $OUT/leaks.txt) ไฟล์"
LC=$(grep -F "$M" $OUT/logcat.txt | grep -v "TestRunner\|MonitoringInstr" | head -15)
note "logcat ที่มีรหัสลับ (ไม่นับของตัวทดสอบ)" "${LC:-ไม่มี}"
adb shell "find /data/media/0 -type f 2>/dev/null" | sort > $OUT/files-after.txt
note "ไฟล์ใหม่ใน /sdcard ระหว่างใช้งาน" "$(comm -13 $OUT/files-before.txt $OUT/files-after.txt | head -60)"
grep -q '^FAIL' $OUT/results.txt && exit 1
[ -s $OUT/leaks.txt ] && exit 1
grep -q "OK (1 test)" $OUT/instrument.txt || { echo "::error title=instrument::$(tail -c 900 $OUT/instrument.txt | tr '\n' ' ')"; exit 1; }
exit 0
