"""vfsbridge P0/P1/P2 回归：os 补丁正确性、卷名闸门、删除语义。

针对实测发现的四类问题固化：
  * os.access 恒 False / os.rename 未 patch / chmod/utime 阻断 shutil.copy2
  * stat 的 mtime 恒 0（缓存失效库会误判）
  * 卷名撞真实顶层目录时，lstat 存在性探测把内核新建文件劫持进虚拟卷
  * os.remove(目录) / os.rmdir(非空) 静默递归删，偏离原生语义

跑法：
    python3 tests/storage/test_vfs_paths.py
"""
import builtins
import errno
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import mount, mountio, vfsbridge  # noqa: E402

FAILS = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  ok   {name}")
    else:
        FAILS.append(f"{name} {extra}")
        print(f"  FAIL {name} {extra}")


tmp = tempfile.mkdtemp(prefix="vfsbridge-p0p2-")
tree = os.path.join(tmp, "vol")
mgr = mount.MountManager(tmp, io=mountio.LocalDirIO(tmp))
mgr.add("vol", tree, mode="rw")
_prev_mgr = getattr(mount, "_instance", None)
mount._instance = mgr


def real(vpath):
    return os.path.join(tree, vpath.split("/", 2)[2])


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
        return False
    except exc:
        return True
    except Exception:
        return False


vfsbridge.install()
# 建样本文件
with open("/vol/a.txt", "w", encoding="utf-8") as f:
    f.write("alpha")
os.makedirs("/vol/dir/sub", exist_ok=True)
with open("/vol/dir/sub/x.txt", "w") as f:
    f.write("x")

print("\n[1] os.access（虚拟路径）")
check("F_OK 已存在 True", os.access("/vol/a.txt", os.F_OK))
check("F_OK 不存在 False", not os.access("/vol/no.txt", os.F_OK))
check("R_OK 已存在 True", os.access("/vol/a.txt", os.R_OK))
check("W_OK rw 卷 True", os.access("/vol/a.txt", os.W_OK))
check("X_OK 恒 False", not os.access("/vol/a.txt", os.X_OK))

# 只读卷：先在卷目录里放一个真实文件（绕过桥直接写后端），再判断 W_OK
mgr.add("ro", os.path.join(tmp, "ro"), mode="ro")
os.makedirs(os.path.join(tmp, "ro"), exist_ok=True)
with open(os.path.join(tmp, "ro", "f.txt"), "w") as f:
    f.write("ro")
check("W_OK ro 卷 False", not os.access("/ro/f.txt", os.W_OK))
check("R_OK ro 卷 True", os.access("/ro/f.txt", os.R_OK))

print("\n[2] stat mtime 真实（不再恒 0）")
mt = os.path.getmtime("/vol/a.txt")
check("getmtime > 0", mt > 0, str(mt))
check("getsize 正确", os.path.getsize("/vol/a.txt") == 5)
ent = [e for e in os.scandir("/vol") if e.name == "a.txt"][0]
check("DirEntry.stat mtime 一致", ent.stat().st_mtime == mt)
check("os.stat st_mtime 一致", os.stat("/vol/a.txt").st_mtime == mt)

print("\n[3] os.rename / os.replace")
os.rename("/vol/a.txt", "/vol/b.txt")
check("rename 成功", not os.path.exists("/vol/a.txt") and os.path.exists("/vol/b.txt"))
check("rename 内容保留", open("/vol/b.txt", encoding="utf-8").read() == "alpha")
with open("/vol/c.txt", "w") as f:
    f.write("cee")
os.replace("/vol/c.txt", "/vol/b.txt")
check("replace 覆盖目标", open("/vol/b.txt", encoding="utf-8").read() == "cee")
# 跨边界：一端虚拟一端真实
real_file = os.path.join(tmp, "outside.txt")
with open(real_file, "w") as f:
    f.write("r")
check("跨边界 rename 抛 EXDEV", raises(OSError, os.rename, "/vol/b.txt", real_file))
check("真实文件未被覆盖", open(real_file, encoding="utf-8").read() == "r")

print("\n[3b] 真实路径的 os.replace 不借用 rename（Windows 回归）")
# Windows 的 os.rename 拒绝覆盖已存在的目标（WinError 183），os.replace 才
# 是覆盖语义。把桥里的原生 rename 换成一个「Windows 行为」的桩：若 replace
# 仍然转调 rename，这里就会当场失败，而内核所有原子写都走这条路。
real_dir = Path(tmp) / "real"
real_dir.mkdir()
r_src = real_dir / "kv.json.tmp"
r_dst = real_dir / "kv.json"
r_dst.write_text("old", encoding="utf-8")
r_src.write_text("new", encoding="utf-8")
_native_rename = vfsbridge._orig["rename"]


def _win_like_rename(a, b, *args, **kwargs):
    if os.path.exists(b):
        raise FileExistsError(errno.EEXIST, "File exists", str(a), str(b))
    return _native_rename(a, b, *args, **kwargs)


vfsbridge._orig["rename"] = _win_like_rename
try:
    os.replace(r_src, r_dst)
    check("replace 覆盖已存在的真实文件", r_dst.read_text(encoding="utf-8") == "new")
finally:
    vfsbridge._orig["rename"] = _native_rename

print("\n[4] os.chmod / os.utime -> shutil.copy 可用")
check("chmod 虚拟路径 no-op 不抛", raises(Exception, os.chmod, "/vol/b.txt", 0o600) is False)
check("utime 虚拟路径 no-op 不抛", raises(Exception, os.utime, "/vol/b.txt", None) is False)
shutil.copy("/vol/b.txt", "/vol/copied.txt")
check("shutil.copy 成功", open("/vol/copied.txt", encoding="utf-8").read() == "cee")
shutil.copy2("/vol/b.txt", "/vol/copied2.txt")
check("shutil.copy2 成功", open("/vol/copied2.txt", encoding="utf-8").read() == "cee")
check("chmod 不存在抛 FileNotFoundError", raises(FileNotFoundError, os.chmod, "/vol/nope.txt", 0o644))

print("\n[5] remove / rmdir 原生语义")
check("remove(目录) 抛 IsADirectoryError", raises(IsADirectoryError, os.remove, "/vol/dir"))
check("unlink(目录) 抛 IsADirectoryError", raises(IsADirectoryError, os.unlink, "/vol/dir"))
check("remove 后目录仍在", os.path.isdir("/vol/dir"))
check("rmdir(文件) 抛 NotADirectoryError", raises(NotADirectoryError, os.rmdir, "/vol/b.txt"))
check("rmdir(非空) 抛 ENOTEMPTY", raises(OSError, os.rmdir, "/vol/dir"))
check("rmdir 后子文件未被误删", os.path.exists("/vol/dir/sub/x.txt"))
os.remove("/vol/dir/sub/x.txt")
os.rmdir("/vol/dir/sub")
check("rmdir 删空子目录成功", not os.path.exists("/vol/dir/sub"))
os.rmdir("/vol/dir")
check("rmdir 删空目录成功", not os.path.exists("/vol/dir"))

print("\n[6] 卷名闸门确定性判定（内核路径不再被劫持）")
# 保留名在 mount 层禁止注册
for bad in ("tmp", "storage", "sdcard", "DATA", "system", "proc"):
    check(f"拒绝保留名 {bad}", mount.valid_name(bad) == "")
# 判定：保留前缀无条件透传，即便路径不存在
hit = None
probe = "/tmp/definitely_not_here_%d.txt" % os.getpid()
check("保留前缀 /tmp 路径不命中 vfs", vfsbridge._vfs_split(probe) is None)
check("保留前缀 /data 路径不命中 vfs", vfsbridge._vfs_split("/data/user/0/x/files/f") is None)
check("挂载卷名命中 vfs", vfsbridge._vfs_split("/vol/a.txt") is not None)
check("未挂载名不命中 vfs", vfsbridge._vfs_split("/nomount/a.txt") is None)
# 实测曾导致内核崩溃的场景：卷名 tmp 时内核写 mounts.json.tmp
# 现在 add 直接拒绝，内核路径恒透传
check("卷名 tmp 被 add 拒绝", raises(ValueError, mgr.add, "tmp", tree))

vfsbridge.uninstall()
if _prev_mgr is None:
    mount._instance = None
else:
    mount._instance = _prev_mgr
shutil.rmtree(tmp, ignore_errors=True)

print(f"\n结果：{len(PASSES)} passed, {len(FAILS)} failed")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
