import os, sys, tempfile, json, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bestspace_core as bc

def mk(journal=True):
    d = Path(tempfile.mkdtemp())
    v = bc.Vault(d / ".bestspace", d / "keys")
    if journal: v.journal = bc.Journal(d / "cfg" / "jobs.json")
    v.create("pass-1234")
    return d, v

# 1) batch commit + interrupted batch cleaned
d, v = mk()
srcs = []
for i in range(40):
    p = d / f"f{i}.txt"; p.write_bytes(f"data{i}".encode()*100); srcs.append(p)
pend = [v.add_file(p, verify=True, commit=False) for p in srcs[:30]]
assert len(v.journal.entries()) == 30
assert all(pd.fid not in v.index["files"] for pd in pend)
v.commit_pending(pend)
assert not v.journal.entries() and len(v.index["files"]) == 30
assert bytes(v.read_bytes(pend[3].fid)) == b"data3"*100
lost = [v.add_file(p, commit=False) for p in srcs[30:]]
# simulate crash: journal entries from a dead pid
d2 = v.journal.entries()
for k in d2: d2[k]["pid"] = 999999
v.journal._save(d2)
v.lock(); v.unlock("pass-1234")
assert v.recover_interrupted() == 10, "orphans cleaned"
assert len(v.index["files"]) == 30
assert all(not v._blob(pd.fid).exists() for pd in lost)
print("batch ok")

# 2) .bsx reimport after delete -> new fid, survives tombstone merge; dup rejected
d, v = mk()
p = d / "clip.bin"; p.write_bytes(os.urandom(bc.CHUNK_SIZE + 999))
fid = v.add_file(p)
bsx = d / "x.bsx"; v.export_share(fid, bsx, "share-pw-1")
try: v.import_share(bsx, "share-pw-1"); raise SystemExit("dup with original not rejected")
except bc.VaultError: pass
v.delete(fid)
a = v.import_share(bsx, "share-pw-1")
assert a != fid and v.index["files"][a]["bsx"] == fid and v.index["files"][a]["origin"] == "bsx"
try: v.import_share(bsx, "share-pw-1"); raise SystemExit("dup not rejected")
except bc.VaultError: pass
try: v.import_share(bsx, "wrong-pass"); raise SystemExit("x")
except bc.VaultError: pass
v.delete(a)
b = v.import_share(bsx, "share-pw-1")
assert bytes(v.read_bytes(b)) == p.read_bytes()
other = json.loads(json.dumps(v.index)); other["files"] = {}
merged, _ = bc.merge_index(json.loads(json.dumps(v.index)), other)
assert b in merged["files"]
assert not list(v.files_dir.glob("*.tmp")) and not v.journal.entries()
# truncated bsx -> rejected, nothing left behind
raw = bsx.read_bytes(); bad = d / "bad.bsx"; bad.write_bytes(raw[:-50])
v.delete(b)
try: v.import_share(bad, "share-pw-1"); raise SystemExit("truncated accepted")
except bc.CorruptData: pass
assert not list(v.files_dir.glob("*.tmp")) and not v.journal.entries()
n_blobs = len(list(v.files_dir.glob("*.bsf")))
assert n_blobs == 0, n_blobs
print("bsx ok")

# 3) cancellation mid-file during add_file cleans up
d, v = mk()
p = d / "big.bin"; p.write_bytes(os.urandom(3 * bc.CHUNK_SIZE))
class Stop(Exception): pass
def ob(phase, n):
    if n > bc.CHUNK_SIZE: raise Stop()
try: v.add_file(p, on_bytes=ob, commit=False); raise SystemExit("no stop")
except Stop: pass
assert not list(v.files_dir.iterdir()) and not v.journal.entries() and p.exists()
print("cancel ok")

# 4) perf: 2000 small files, batched vs per-file
d, v = mk()
fs = []
for i in range(2000):
    q = d / "src" / f"{i}.jpg"; q.parent.mkdir(exist_ok=True); q.write_bytes(os.urandom(200)); fs.append(q)
t = time.time(); batch=[]
for q in fs:
    batch.append(v.add_file(q, commit=False))
    if len(batch) >= 100: v.commit_pending(batch); batch=[]
v.commit_pending(batch)
tb = time.time() - t
d, v = mk()
t = time.time()
for q in fs: v.add_file(q)
tp = time.time() - t
print(f"2000 files: batched {tb:.1f}s  per-file {tp:.1f}s")
