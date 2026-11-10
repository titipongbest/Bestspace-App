import sys, tempfile, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bestspace_notes as bn

d = Path(tempfile.mkdtemp())
ns = bn.NotesStore(d)
assert ns.load() == []
ns.save([{"id": 1, "t": "ซื้อนม", "d": False}])
assert ns.load() == [{"id": 1, "t": "ซื้อนม", "d": False}]

ps = bn.PinStore(d)
assert not ps.is_set()
for bad in ("123", "123456789", "12a4", "๑๒๓๔"):
    try:
        ps.set_pin(bad); raise SystemExit("accepted bad pin " + bad)
    except ValueError:
        pass
ps.set_pin("2580")
raw = (d / "notes_lock.json").read_text()
assert "2580" not in raw and ps.is_set()
assert ps.verify("2580") and ps.fails() == 0
for i in range(bn.FREE_TRIES - 1):
    assert not ps.verify("0000")
assert ps.wait_left() == 0
assert not ps.verify("0000")                     # ครั้งที่ 5 → ต้องรอ
assert 25 <= ps.wait_left() <= 30
assert ps.verify("2580") and ps.fails() == 0      # (UI ไม่ให้ใส่ระหว่างรอ แต่ตัวเก็บยังตรวจได้)
assert bn.wait_for(6) == 60 and bn.wait_for(99) == bn.MAX_WAIT
a = bn.PinStore(d); a.set_pin("2580"); h1 = (d / "notes_lock.json").read_text()
a.set_pin("2580"); assert h1 != (d / "notes_lock.json").read_text()   # salt ใหม่ทุกครั้ง
ps.clear(); assert not ps.is_set() and ps.verify("1111")
print("notes ok")
