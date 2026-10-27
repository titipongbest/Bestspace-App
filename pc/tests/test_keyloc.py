import sys, tempfile, shutil
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bestspace_core as bc
d = Path(tempfile.mkdtemp()); (d / "keys").mkdir()
v = bc.Vault(d / ".bestspace", d / "keys")
kp = v.create("pass-1234", use_keyfile=True)
fp = v.meta()["keyfile"]["fp"]
usb = d / "usb"; usb.mkdir(); moved = usb / "my.key"
shutil.move(str(kp), moved)          # no local copy any more
v2 = bc.Vault(d / ".bestspace", d / "keys")
try: v2.unlock("pass-1234"); raise SystemExit("should fail without key")
except bc.KeyfileError: pass
v3 = bc.Vault(d / ".bestspace", d / "keys"); v3.key_locator = lambda f: moved if f == fp else None
v3.unlock("pass-1234"); assert v3.keyfile_path() == moved
moved.rename(usb / "other.key")      # remembered location gone (unplugged / offline)
v4 = bc.Vault(d / ".bestspace", d / "keys"); v4.key_locator = lambda f: moved
try: v4.unlock("pass-1234"); raise SystemExit("should fail")
except bc.KeyfileError: pass
# wrong key at remembered path is rejected
w = usb / "wrong.key"; w.write_text(f"{bc.KEYFILE_MAGIC}\n" + __import__('base64').b64encode(b'x'*32).decode())
v5 = bc.Vault(d / ".bestspace", d / "keys"); v5.key_locator = lambda f: w
try: v5.unlock("pass-1234"); raise SystemExit("wrong key accepted")
except bc.KeyfileError: pass
print("keyloc OK")
