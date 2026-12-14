"""命名挂载卷：Adapter（Volume）、路径防线、FSLike 同构、策略、门控的沙箱测试。

跑法：
    python3 tests/storage/test_mount.py
    SRC=/解包目录 python3 tests/storage/test_mount.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import ctx, loader, mount, mountio, vfs  # noqa: E402
from shell.mount import Missing, MountGone, Volume  # noqa: E402

FAILS = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  ok   {name}")
    else:
        FAILS.append(f"{name} {extra}")
        print(f"  FAIL {name} {extra}")


def eq(name, a, b):
    check(name, a == b, f"({a!r} != {b!r})")


root = Path(tempfile.mkdtemp(prefix="mount-"))
tree = root / "photos"
(tree / "2024" / "summer").mkdir(parents=True)
(tree / "2024" / "summer" / "a.jpg").write_bytes(b"IMG-A")
(tree / "note.txt").write_text("hello")

io = mountio.LocalDirIO(root)
mgr = mount.MountManager(root, io=io)

print("\n[1] 路径防线（和 fs.py 同一套）")
v = Volume("photos", str(tree), io, mode="rw")
for bad in ("/etc/passwd", "../secret", "a/../../b", "a\\b", "a/./b", ""):
    if bad in ("",):
        continue  # 空路径代表卷根，合法
    try:
        v.read_text(bad)
        check(f"拒绝 {bad!r}", False, "没抛异常")
    except PermissionError:
        check(f"拒绝 {bad!r}", True)

eq("卷根 list 合法", [x["name"] for x in v.list("")], ["2024", "note.txt"])

print("\n[2] Adapter 与 FS 同构（FSLike）")
from shell.fs import FS  # noqa: E402

fs = FS(str(tree))
eq("read_text 一致", v.read_text("note.txt"), fs.read_text("note.txt"))
eq("exists 一致", v.exists("2024/summer/a.jpg"), fs.exists("2024/summer/a.jpg"))
eq("is_dir 一致", v.is_dir("2024"), fs.is_dir("2024"))
eq("size 一致", v.size("2024/summer/a.jpg"), fs.size("2024/summer/a.jpg"))
check("Volume 满足 FSLike", isinstance(v, mount.FSLike))
check("FS 也满足 FSLike", isinstance(fs, mount.FSLike))

print("\n[3] 读写 / 结构 / 只读")
v.write_text("2024/new.txt", "fresh")
eq("写入后可读", v.read_text("2024/new.txt"), "fresh")
v.append_text("2024/new.txt", "!")
eq("追加可读", v.read_text("2024/new.txt"), "fresh!")
v.write_json("2024/data.json", {"a": [1, 2]})
eq("write_json/read_json 往返", v.read_json("2024/data.json"), {"a": [1, 2]})
eq("list 排序（目录优先，再按名）", [x["name"] for x in v.list("2024")],
   ["summer", "data.json", "new.txt"])
walks = [x["name"] for x in v.walk("")]
check("walk 递归覆盖", "a.jpg" in walks and "note.txt" in walks, str(walks))

ro = Volume("photos-ro", str(tree), io, mode="ro")
try:
    ro.write_text("x.txt", "no")
    check("只读卷拒绝写", False)
except PermissionError:
    check("只读卷拒绝写", True)

print("\n[3.5] rename：文件/目录移动、只读、根守卫、覆盖、FSLike")
rn_root = Path(tempfile.mkdtemp(prefix="rn-"))
rn_tree = rn_root / "home"
(rn_tree / "a" / "b").mkdir(parents=True)
(rn_tree / "a" / "b" / "deep.txt").write_text("deep")
(rn_tree / "move.txt").write_text("content")
(rn_tree / "target.txt").write_text("old")
rn_io = mountio.LocalDirIO(rn_root)
rv = Volume("home", str(rn_tree), rn_io, mode="rw")

# 文件改名（同目录）
rv.rename("move.txt", "moved.txt")
eq("rename 文件改名", rv.read_text("moved.txt"), "content")
check("rename 后旧路径不存在", not rv.exists("move.txt"))

# 跨目录移动（含整棵目录）
rv.rename("moved.txt", "a/b/moved.txt")
eq("rename 跨目录移动", rv.read_text("a/b/moved.txt"), "content")
rv.rename("a/b", "c")
check("rename 整目录移动保留后代", rv.exists("c/deep.txt"))

# 同名覆盖：文件覆盖文件
rv.rename("c/deep.txt", "target.txt")
eq("rename 覆盖目标内容", rv.read_text("target.txt"), "deep")

# 同名 src==dst 幂等
rv.rename("target.txt", "target.txt")
eq("rename 自身幂等", rv.read_text("target.txt"), "deep")

# 只读卷拒绝
rr = Volume("home-ro", str(rn_tree), rn_io, mode="ro")
try:
    rr.rename("target.txt", "x.txt")
    check("只读卷拒绝 rename", False)
except PermissionError:
    check("只读卷拒绝 rename", True)

# 挂载根守卫
for bad_src, bad_dst in (("", "x.txt"), ("target.txt", "")):
    try:
        rv.rename(bad_src, bad_dst)
        check(f"rename 根守卫 {bad_src!r}->{bad_dst!r}", False, "没抛异常")
    except PermissionError:
        check(f"rename 根守卫 {bad_src!r}->{bad_dst!r}", True)

# 源不存在
try:
    rv.rename("nope.txt", "y.txt")
    check("rename 源不存在报错", False)
except FileNotFoundError:
    check("rename 源不存在报错", True)

# Volume 仍满足 FSLike（契约已含 rename）
check("Volume 满足 FSLike（含 rename）", isinstance(rv, mount.FSLike))

# LocalDirIO.rename 直接调用也工作
rn_io.rename(str(rn_tree), "target.txt", "final.txt")
eq("LocalDirIO.rename 直达", rn_io.read_text(str(rn_tree), "final.txt"), "deep")

# ---- VFS 层 ----
vfs_root = Path(tempfile.mkdtemp(prefix="vfsrn-"))
vhome = vfs_root / "home"
vother = vfs_root / "other"
for d in (vhome, vother):
    (d / "src").mkdir(parents=True)
(vhome / "f.txt").write_text("vf")
(vhome / "src" / "n.txt").write_text("vn")
(vfs_root / "mounts.json").write_text(json.dumps({"mounts": [
    {"name": "home", "uri": str(vhome), "mode": "rw"},
    {"name": "other", "uri": str(vother), "mode": "rw"},
]}))
vfs_mgr = mount.MountManager(vfs_root, io=mountio.LocalDirIO(vfs_root))
vv = vfs.VFS(vfs_mgr)

vv.rename("/home/f.txt", "/home/g.txt")
eq("VFS rename 文件", vv.read_text("/home/g.txt"), "vf")
vv.rename("/home/src", "/home/moved")
check("VFS rename 目录", vv.exists("/home/moved/n.txt"))

# 跨卷明确拒绝（不静默降级）
try:
    vv.rename("/home/g.txt", "/other/g.txt")
    check("VFS 跨卷 rename 拒绝", False, "没抛异常")
except PermissionError as e:
    check("VFS 跨卷 rename 拒绝", "跨卷" in str(e), str(e))

# 根与目录项守卫
for bad_src, bad_dst in (("/", "/home/x.txt"), ("/home", "/home/x"),
                         ("/home/g.txt", "/"), ("/home/g.txt", "/home")):
    try:
        vv.rename(bad_src, bad_dst)
        check(f"VFS rename 根守卫 {bad_src}->{bad_dst}", False, "没抛异常")
    except PermissionError:
        check(f"VFS rename 根守卫 {bad_src}->{bad_dst}", True)

print("\n[4] MountManager 注册 / 持久化 / 替身")
res = mgr.add("photos", str(tree), "rw")
eq("add 返回名字", res["name"], "photos")
eq("names", mgr.names(), ["photos"])
eq("list 不泄露 treeUri", mgr.list()[0].keys() >= {"name", "mode", "read_only"}, True)
check("list 不含 uri 字段", "uri" not in mgr.list()[0])
eq("list 带实际路径（本地后端）", mgr.list()[0]["path"], str(tree))

vol = mgr.get("photos")
check("get 返回 Volume", isinstance(vol, Volume))
eq("持久化后重载能拿到卷",
   mount.MountManager(root, io=io).names(), ["photos"])
missing = mgr.get("missing")
check("缺失卷是替身", isinstance(missing, Missing))
gone = Volume("x", "/no/such", io)  # 构造正常，读失败由后端抛
mgr.set_mode("photos", "ro")
eq("改只读", mgr.get("photos").read_only, True)
eq("remove", mgr.remove("photos")["removed"], True)
eq("remove 后为空", mgr.names(), [])

print("\n[4.5] 卷名约束 / 默认只读 / 自动后缀 / 重命名 / add_json")
for bad in ("照片", "a b", "a/b", "a.b", "-" * 33, "", None):
    try:
        mgr.add(bad, str(tree))
        check(f"拒绝非法卷名 {bad!r}", False, "没抛异常")
    except ValueError:
        check(f"拒绝非法卷名 {bad!r}", True)

# 保留名 data（大小写不敏感）：与内核真实路径 /data/... 冲突
for bad in ("data", "Data", "DATA"):
    eq(f"valid_name 拒绝保留名 {bad}", mount.valid_name(bad), "")
    try:
        mgr.add(bad, str(tree))
        check(f"add 拒绝保留名 {bad}", False, "没抛异常")
    except ValueError:
        check(f"add 拒绝保留名 {bad}", True)

mgr.add("docs", str(tree))
eq("add 默认只读", mgr.get("docs").read_only, True)
dup = mgr.add("docs", str(tree / "other"))
eq("同名不同 URI 自动后缀", dup["name"], "docs-2")
eq("原卷仍在", mgr.names(), ["docs", "docs-2"])

mgr.rename("docs-2", "docs2")
eq("重命名成功", mgr.names(), ["docs", "docs2"])
try:
    mgr.rename("docs2", "docs")
    check("重命名撞名拒绝", False)
except ValueError:
    check("重命名撞名拒绝", True)
try:
    mgr.rename("docs2", "中文")
    check("重命名非法字符拒绝", False)
except ValueError:
    check("重命名非法字符拒绝", True)
try:
    mgr.rename("missing", "x")
    check("重命名缺失卷拒绝", False)
except KeyError:
    check("重命名缺失卷拒绝", True)

ok = json.loads(mgr.add_json("imgs", str(tree)))
eq("add_json 是合法 JSON", ok.get("name"), "imgs")
eq("add_json 默认只读", ok.get("mode"), "ro")
err = json.loads(mgr.add_json("中文", str(tree)))
eq("add_json 错误也是 JSON", err.get("ok"), False)
check("add_json 错误带提示", "英文" in err.get("error", ""), err)
mgr.remove("docs"); mgr.remove("docs2"); mgr.remove("imgs")

print("\n[5] 门控：ctx.vfs 需要 storage，卷注册表不进 ctx")
log = loader.ExtLog(root / "logs", "mount-test")
ext = loader.Extension("mount-test", root / "ext", log, data_dir=root / "data")
permitted = ctx.Ctx(ext, "test")
permitted.permissions = ("storage",)
permitted.vfs = permitted._gate({"storage"}, "storage", lambda: object())
check("声明 storage 拿到对象",
      not isinstance(permitted.vfs, ctx.Denied))
check("ctx 上不再有 mount 门面", not hasattr(ctx.Ctx(ext, "test"), "mount"))
check("MountAPI 已移除", not hasattr(ctx, "MountAPI"))
_mio = (ROOT / "app/src/main/python/shell/mountio.py").read_text(encoding="utf-8")
check("mountio 不再直连 java", "import jclass" not in _mio and "from java import" not in _mio)
denied = ctx.Ctx(ext, "test")._gate(set(), "storage", lambda: object())
check("未声明是 Denied", isinstance(denied, ctx.Denied))
try:
    denied.list("/")
    check("Denied 调用点抛错", False)
except PermissionError:
    check("Denied 调用点抛错", True)

print("\n[6] 挂载失败替身在调用点报错")
mg = MountGone("照片")
try:
    mg.read_text("x")
    check("MountGone 调用点抛错", False)
except PermissionError:
    check("MountGone 调用点抛错", True)

print("\n[7] manager 单例")
s = mount.init(root, io=io)
check("init 返回 manager", isinstance(s, mount.MountManager))
check("get 返回同一实例", mount.get() is s)

print("\n[8] SAF describePath 转发（桩 bridge，验证 Python 侧接线）")
class StubBridge:
    @staticmethod
    def describePath(uri):
        # 模拟 Kotlin: primary:Download -> /storage/emulated/0/Download
        if "primary" in uri:
            return "/storage/emulated/0/Download"
        return uri
saf = mountio.SafBridgeIO(bridge=StubBridge)
eq("SafBridgeIO.describe 转发 Kotlin",
   saf.describe("content://.../tree/primary%3ADownload"),
   "/storage/emulated/0/Download")

class RenameStubBridge:
    calls = []
    @staticmethod
    def rename(uri, src, dst):
        RenameStubBridge.calls.append((uri, src, dst))
        return dst
saf2 = mountio.SafBridgeIO(bridge=RenameStubBridge)
eq("SafBridgeIO.rename 转发 Kotlin",
   saf2.rename("content://tree/home", "a.txt", "b.txt"), "b.txt")
eq("SafBridgeIO.rename 参数透传", RenameStubBridge.calls[-1],
   ("content://tree/home", "a.txt", "b.txt"))

print("\n======== 结果 ========")
print(f"通过 {len(PASSES)} / {len(PASSES) + len(FAILS)}")
if FAILS:
    print("失败：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("全部通过")
