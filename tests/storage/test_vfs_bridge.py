"""内核级 vfs 路径桥：虚拟路径透明化与真实路径透传的沙箱测试。

跑法：
    python3 tests/storage/test_vfs_bridge.py
    SRC=/解包目录 python3 tests/storage/test_vfs_bridge.py
"""
import builtins
import io
import os
import sys
import tempfile
import shutil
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


tmp = tempfile.mkdtemp(prefix="vfsbridge-")
tree = os.path.join(tmp, "home")
mgr = mount.MountManager(tmp, io=mountio.LocalDirIO(tmp))
mgr.add("home", tree, mode="rw")
_prev_mgr = getattr(mount, "_instance", None)
mount._instance = mgr


def real(vpath):
    """虚拟路径在 LocalDirIO 后端上的真实落点。"""
    return os.path.join(tree, vpath.split("/", 2)[2])


print("\n[1] 安装 / 幂等 / 还原")
check("初始未安装", not vfsbridge.is_installed())
vfsbridge.install()
vfsbridge.install()
check("install 幂等且生效", vfsbridge.is_installed())
check("builtins/io 指向桥", builtins.open is vfsbridge._open and io.open is vfsbridge._open)

print("\n[2] 文件 API 入口")
with open("/home/scripts/a.txt", "w", encoding="utf-8") as f:
    f.write("你好")
check("builtins.open 写读", open(real("/home/scripts/a.txt"), encoding="utf-8").read() == "你好")

with io.open("/home/scripts/b.txt", "w", encoding="utf-8") as f:
    f.write("bee")
check("io.open 写读", open(real("/home/scripts/b.txt"), encoding="utf-8").read() == "bee")

Path("/home/scripts/c.txt").write_text("see", encoding="utf-8")
check("pathlib write/read（走 io.open）", Path("/home/scripts/c.txt").read_text(encoding="utf-8") == "see")

with open("/home/scripts/raw.bin", "wb") as f:
    f.write(b"\x00\x01\xff")
check("二进制写读", open(real("/home/scripts/raw.bin"), "rb").read() == b"\x00\x01\xff")

with open("/home/scripts/a.txt", "a", encoding="utf-8") as f:
    f.write("+")
check("追加模式", open(real("/home/scripts/a.txt"), encoding="utf-8").read() == "你好+")

print("\n[3] PIL / matplotlib 存图（内置 open 的真实调用方）")
try:
    from PIL import Image
    Image.new("RGB", (8, 8), (10, 120, 200)).save("/home/scripts/plot.png")
    check("PIL.save 虚拟路径落盘", os.path.getsize(real("/home/scripts/plot.png")) > 0)
except ImportError:
    print("  skip PIL（环境无 pillow）")

print("\n[3b] 新建模式不读 + 后端异常类型差异（真机 PIL 存图回归）")

class _BoomVfs:
    """模拟真机 SafBridgeIO：读不存在的文件抛 MountIOError，不是 FileNotFoundError。"""
    def __init__(self):
        self.reads = []
        self.writes = {}

    def exists(self, vpath):
        return vpath in self.writes

    def read_bytes(self, vpath):
        self.reads.append(vpath)
        raise mountio.MountIOError(f"SAF 操作失败：FileNotFoundException: {vpath}")

    def read_text(self, vpath, encoding="utf-8"):
        self.reads.append(vpath)
        raise mountio.MountIOError(f"SAF 操作失败：FileNotFoundException: {vpath}")

    def write_bytes(self, vpath, data):
        self.writes[vpath] = data
        return vpath

    def write_text(self, vpath, data, encoding="utf-8"):
        self.writes[vpath] = data.encode(encoding)
        return vpath


# PIL.Image.save 内部就是 open(path, "w+b")：w+b 带 "+"，旧代码会去读一个
# 还不存在的文件，真机后端抛 MountIOError 未被兜住 -> 存图崩溃。
boom = _BoomVfs()
f = vfsbridge._VfsFile(boom, "/home/scripts/new.png", "w+b")
f.write(b"\x89PNG-fake")
f.close()
check("w+b 新建不触发读", boom.reads == [], str(boom.reads))
check("w+b 新建仍正确写回", boom.writes.get("/home/scripts/new.png") == b"\x89PNG-fake")

# w / wb 同样不能读；含 a / r 的已有文件才读。
for mode in ("w", "wb", "w+", "w+b", "x", "xb"):
    b = _BoomVfs()
    fo = vfsbridge._VfsFile(b, "/home/scripts/z", mode)
    fo.close()
    check(f"{mode} 不触发读", b.reads == [], str(b.reads))

# 只读模式目标不存在，必须像内置 open 一样抛 FileNotFoundError。
b = _BoomVfs()
try:
    vfsbridge._VfsFile(b, "/home/scripts/missing", "rb")
    check("rb 不存在抛 FileNotFoundError", False, "未抛异常")
except FileNotFoundError:
    check("rb 不存在抛 FileNotFoundError", True)
except mountio.MountIOError as e:
    check("rb 不存在抛 FileNotFoundError", False, f"错误地抛了 MountIOError: {e}")

print("\n[3c] 异常契约：MountIOError 属 OSError，能被第三方库常规兜底捕获")
check("MountIOError 是 OSError 子类", issubclass(mountio.MountIOError, OSError))

class _WriteFailVfs(_BoomVfs):
    def write_bytes(self, vpath, data):
        raise mountio.MountIOError("SAF 操作失败：授权失效")

    def write_text(self, vpath, data, encoding="utf-8"):
        raise mountio.MountIOError("SAF 操作失败：授权失效")


# 第三方库（PIL/pandas 等）存盘失败时普遍 except OSError 兜底。写入失败
# 必须能被这个常规兜底捕获，不能在真机以非 OSError 异常穿透。
wf = vfsbridge._VfsFile(_WriteFailVfs(), "/home/scripts/fail.png", "wb")
wf.write(b"data")
try:
    wf.close()
    check("写失败被 except OSError 捕获", False, "未抛异常")
except OSError:
    check("写失败被 except OSError 捕获", True)
except Exception as e:
    check("写失败被 except OSError 捕获", False, f"穿透为非 OSError: {type(e).__name__}")

print("\n[4] os.path 系列（经 os.stat）")
check("exists", os.path.exists("/home/scripts/a.txt"))
check("isfile", os.path.isfile("/home/scripts/a.txt"))
check("不存在返回 False", not os.path.exists("/home/scripts/nope.txt"))
check("getsize", os.path.getsize("/home/scripts/a.txt") > 0)

print("\n[5] 目录 / 删除 API")
os.makedirs("/home/scripts/sub/dir", exist_ok=True)
check("makedirs 建虚拟目录", os.path.isdir(real("/home/scripts/sub/dir")))
names = os.listdir("/home/scripts")
check("listdir 含虚拟条目", "a.txt" in names and "sub" in names, str(names))
entries = list(os.scandir("/home/scripts/sub"))
check("scandir is_dir", any(e.name == "dir" and e.is_dir() for e in entries))
os.remove("/home/scripts/b.txt")
check("remove 删虚拟文件", not os.path.exists("/home/scripts/b.txt"))

print("\n[6] 真实路径透传（内核自身语义不变）")
real_file = os.path.join(tmp, "real.txt")
with open(real_file, "w", encoding="utf-8") as f:
    f.write("real")
check("真实 open 不受影响", open(real_file, encoding="utf-8").read() == "real")
check("真实 os.path 不受影响", os.path.exists(real_file) and os.path.getsize(real_file) == 4)

# 回归：内核启动时 pkgmgr 用 shutil.rmtree 清 staging。曾因 os.rmdir/os.unlink/
# 与 os.remove 共用一个包装（签名不兼容、对目录调 remove）导致内核起不来。
staging = os.path.join(tmp, "pkg", "staging", "sub")
os.makedirs(staging, exist_ok=True)
with open(os.path.join(staging, "leftover.tmp"), "w") as f:
    f.write("half-installed")
try:
    shutil.rmtree(os.path.join(tmp, "pkg"))
    check("真实 shutil.rmtree 透传（os.rmdir/unlink 带 dir_fd）",
          not os.path.exists(os.path.join(tmp, "pkg")))
except Exception as e:
    check("真实 shutil.rmtree 透传（os.rmdir/unlink 带 dir_fd）", False, repr(e))

rdir = os.path.join(tmp, "rdir")
os.makedirs(rdir, exist_ok=True)
rfile = os.path.join(rdir, "f.txt")
with open(rfile, "w") as f:
    f.write("x")
os.unlink(rfile)
check("真实 os.unlink 删文件", not os.path.exists(rfile))
os.rmdir(rdir)
check("真实 os.rmdir 删空目录", not os.path.exists(rdir))

print("\n[7] 卸载还原")
vfsbridge.uninstall()
check("uninstall 生效", not vfsbridge.is_installed())
check("builtins.open 还原", builtins.open is not vfsbridge._open)

if _prev_mgr is None:
    mount._instance = None
else:
    mount._instance = _prev_mgr
shutil.rmtree(tmp, ignore_errors=True)

print(f"\n结果：{len(PASSES)} passed, {len(FAILS)} failed")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
