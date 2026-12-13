"""流式 IO：VFS -> Volume -> mountio -> 后端 的分块读写回归。

覆盖 P3 的动机：超过 MAX_READ(64MB) 的文件不能整块 read_bytes，但可以
用 open_stream 分块读写。沙箱用 LocalDirIO 后端；SafBridgeIO 的流 id
接线另用桩 bridge 验证（真机无 Android 环境）。

跑法：
    python3 tests/storage/test_vfs_stream.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import mount, mountio, vfs  # noqa: E402

FAILS = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  ok   {name}")
    else:
        FAILS.append(f"{name} {extra}")
        print(f"  FAIL {name} {extra}")


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
        return False
    except exc:
        return True
    except Exception:
        return False


root = Path(tempfile.mkdtemp(prefix="vfs-stream-"))
tree = root / "home"
tree.mkdir(parents=True)
mgr = mount.MountManager(root, io=mountio.LocalDirIO(root))
mgr.add("home", str(tree), mode="rw")
vv = vfs.VFS(mgr)

print("\n[1] read_bytes 的 64MB 上限（流式要绕开的限制）")
big = tree / "huge.bin"
with big.open("wb") as f:
    f.truncate(65 * 1024 * 1024)
check("read_bytes 超 64MB 抛 ValueError",
      raises(ValueError, vv.read_bytes, "/home/huge.bin"))

print("\n[2] 流式分块读：超过上限的文件可读")
total = 0
blocks = 0
with vv.open_stream("/home/huge.bin", "r") as s:
    while True:
        chunk = s.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        blocks += 1
        if blocks > 70:
            break
check("分块读总字节正确", total == 65 * 1024 * 1024, f"got {total}")
check("确实分了多块读", blocks >= 65, f"blocks={blocks}")

print("\n[2b] 无参 read() 读到 EOF（对齐 file-like 语义）")
# requests 的 files= 组装 multipart 时只调一次无参 read()。3MB 跨过内核的
# 1MB 块，若 read() 只返回一块就会静默截断——这里直接锁住这个行为。
with vv.open_stream("/home/readall.bin", "wb") as s:
    s.write(b"A" * (3 * 1024 * 1024))
with vv.open_stream("/home/readall.bin", "rb") as s:
    got = s.read()
check("无参 read() 读满 3MB，不止第一块", len(got) == 3 * 1024 * 1024, f"got {len(got)}")
with vv.open_stream("/home/readall.bin", "r") as s:
    check("文本模式无参 read() 同样读到 EOF", len(s.read()) == 3 * 1024 * 1024)

print("\n[3] 流式写 + 读回（二进制模式）")
with vv.open_stream("/home/w.bin", "wb") as s:
    for i in range(8):
        s.write(bytes([i]) * 4096)
check("写后 size 正确", vv.size("/home/w.bin") == 8 * 4096)
with vv.open_stream("/home/w.bin", "rb") as s:
    got = s.read(8 * 4096)
check("读回内容一致", got == b"".join(bytes([i]) * 4096 for i in range(8)))

print("\n[3b] 文本模式编解码")
with vv.open_stream("/home/t.txt", "w", encoding="utf-8") as s:
    s.write("你好 stream")
with vv.open_stream("/home/t.txt", "r", encoding="utf-8") as s:
    check("文本读回一致", s.read(100) == "你好 stream")
check("文本落盘是 utf-8", (tree / "t.txt").read_bytes() == "你好 stream".encode("utf-8"))

print("\n[4] 追加模式")
with vv.open_stream("/home/w.bin", "ab") as s:
    s.write(b"TAIL")
check("追加后 size", vv.size("/home/w.bin") == 8 * 4096 + 4)
with vv.open_stream("/home/w.bin", "rb") as s:
    s.read(8 * 4096)
    check("追加内容在尾部", s.read(4) == b"TAIL")

print("\n[5] 只读卷守卫")
mgr.add("ro", str(root / "ro"), mode="ro")
(root / "ro").mkdir(exist_ok=True)
(root / "ro" / "f.txt").write_text("x")
check("只读卷 open_stream 写模式抛 PermissionError",
      raises(PermissionError, vv.open_stream, "/ro/f.txt", "w"))
with vv.open_stream("/ro/f.txt", "rb") as s:
    check("只读卷读模式 OK", s.read(10) == b"x")

print("\n[6] 路径防线 + 视图节点守卫")
for bad in ("/home/../x", "/home/a\\b", "/home/a\x01b"):
    check(f"拒绝非法路径 {bad!r}", raises(PermissionError, vv.open_stream, bad, "r"))
for node in ("/", "/home"):
    check(f"视图节点 {node} 不可打开", raises(PermissionError, vv.open_stream, node, "r"))
check("不存在的读路径抛 FileNotFoundError",
      raises(FileNotFoundError, vv.open_stream, "/home/nope.bin", "r"))

print("\n[7] 关闭后不可用")
s = vv.open_stream("/home/w.bin", "rb")
s.read(1)
s.close()
check("关闭后 read 抛 ValueError", raises(ValueError, s.read, 1))
check("关闭后 write 抛 ValueError", raises(ValueError, s.write, b"x"))

print("\n[8] SafBridgeIO 流 id 接线（桩 bridge）")
class StreamStub:
    """模拟 Kotlin MountBridge 的流方法。"""
    def __init__(self):
        self.buf = bytearray()
        self.closed = False
        self.flushed = 0
    def openStream(self, uri, rel, mode):
        return 7
    def streamRead(self, sid, n):
        out = bytes(self.buf[:n]); del self.buf[:n]; return out
    def streamWrite(self, sid, data):
        self.buf.extend(data); return len(data)
    def streamFlush(self, sid):
        self.flushed += 1
    def streamClose(self, sid):
        self.closed = True

stub = StreamStub()
saf = mountio.SafBridgeIO(bridge=stub)
with saf.open_stream("content://tree/home", "x.bin", "wb") as h:
    h.write(b"hello")
    h.flush()
check("SafBridgeIO write 转发", bytes(stub.buf) == b"hello")
check("SafBridgeIO flush 转发", stub.flushed == 1)
check("SafBridgeIO close 转发", stub.closed)
h2 = saf.open_stream("content://tree/home", "x.bin", "rb")
check("SafBridgeIO read 转发", h2.read(5) == b"hello")
h2.close()

print("\n[9] 只读流 write 被拒")
with vv.open_stream("/home/w.bin", "rb") as s:
    check("read-only handle 不可写", raises(PermissionError, s.write, b"x"))

import shutil
shutil.rmtree(root, ignore_errors=True)
print(f"\n结果：{len(PASSES)} passed, {len(FAILS)} failed")
if FAILS:
    print("失败项：", FAILS)
    sys.exit(1)
