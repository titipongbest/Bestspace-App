import sys, tempfile, shutil
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bestspace_core as bc
d = Path(tempfile.mkdtemp())
store = bc.GenStore(d / "cfg" / "seen.json")
def V():
    v = bc.Vault(d / ".bestspace"); v.gen_store = store; return v
v = V(); v.create("pass-1234")
a = d / "a.txt"; a.write_text("A"); fa = v.add_file(a)
old = (d / ".bestspace" / "index.enc").read_bytes()          # cloud keeps this old copy
b = d / "b.txt"; b.write_text("B"); fb = v.add_file(b)
v.delete(fa) if hasattr(v, "delete") else v.remove(fa)
v.lock()
v = V(); v.unlock("pass-1234"); assert v.rollback is None, v.rollback; v.lock()
(d / ".bestspace" / "index.enc").write_bytes(old)             # cloud rolls back
v = V(); v.unlock("pass-1234"); assert v.rollback is not None and v.rollback[0] < v.rollback[1], v.rollback
print("rollback detected", v.rollback); v.lock()
v = V(); v.unlock("pass-1234"); assert v.rollback is None      # warned once, accepted
c = d / "c.txt"; c.write_text("C"); v.add_file(c); v.lock()
v = V(); v.unlock("pass-1234"); assert v.rollback is None; v.lock()
# other device: merge keeps the higher generation
d2 = Path(tempfile.mkdtemp()); s2 = bc.GenStore(d2 / "seen.json")
v = V(); v.unlock("pass-1234"); g = v.index["gen"]
m, _ = bc.merge_index({"gen": 3, "vid": "b"}, {"gen": 9, "vid": "a"}); assert m["gen"] == 9 and m["vid"] == "a"
m, _ = bc.merge_index({"gen": 9}, {}); assert m["gen"] == 9
# no store (old setup) = no check, works as before
v.lock(); w = bc.Vault(d / ".bestspace"); w.unlock("pass-1234"); assert w.rollback is None
print("rollback OK")
