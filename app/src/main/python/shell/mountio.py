"""挂载卷的 IO 策略（Strategy）。

Volume 只认「treeUri + 相对路径」，不关心背后是 SAF 还是本地目录。
这个模块提供两端实现：

  SafBridgeIO —— 真机。经 Kotlin MountBridge 调 ContentResolver/DocumentFile，
                  把 content:// 树的读写翻译成系统授权调用。
  LocalDirIO  —— 沙箱/桌面。treeUri 就是本地目录路径，便于在没有 APK 的机器上
                  完整测掉「扩展看到命名卷」这条链路。

为什么单独抽出这层：Adapter（Volume）负责接口同构，Strategy 负责后端可换。
两者混在一起，沙箱测试就得模拟 JNI，违背 platform 缝的初衷。
"""

import json
import os
import shutil
import time
from pathlib import Path

MAX_READ = 64 * 1024 * 1024


class MountIOError(OSError):
    """后端读写失败。message 直接给人看。

    继承 OSError 而不是 Exception：vfs 桥冒充内置文件 API，第三方库
    (PIL / numpy / pandas ...) 存读文件普遍用 except OSError 兜底。若抛
    非 OSError 的异常会穿透它们的兜底逻辑，在真机直接崩；沙箱后端抛标准
    异常，所以测试发现不了这种差异。继承 OSError 让桥的异常契约与真实
    文件系统一致。
    """


class StreamHandle:
    """分块读写句柄：包住后端原生流，屏蔽 SAF id 与本地文件对象的差异。

    read(n) / read() / write(data) / flush() / close() 五个动作，没有 seek——
    SAF 授权树上的文档流本身不支持随机定位。上下文管理器保证异常时也 close。
    read(n) 读至多 n 字节；无参 read()/read(-1) 与内置文件一致，读到 EOF。

    后端流永远是字节（Kotlin InputStream/OutputStream），文本模式由本层
    做编解码：无 b 的 mode 下 write 收 str、read 返回 str，和内置 open 一致。
    """

    def __init__(self, read_fn, write_fn, flush_fn, close_fn, writable,
                 binary=True, encoding="utf-8"):
        self._read = read_fn
        self._write = write_fn
        self._flush = flush_fn
        self._close = close_fn
        self.writable = writable
        self._binary = binary
        self._enc = encoding
        self._closed = False

    def read(self, n=-1):
        if self._closed:
            raise ValueError("流已关闭")
        if n is None or n < 0:
            # 标准 file-like 语义：read()/read(-1) 读到 EOF。底层无 seek、
            # 拿不到总长，按固定块循环读到底再拼。requests 等把句柄当普通
            # file object、只调一次 read() 的库才不会静默截断到第一块。
            parts = []
            while True:
                chunk = self._read(1024 * 1024)
                if not chunk:
                    break
                parts.append(chunk)
            data = b"".join(parts)
            return data if self._binary else data.decode(self._enc)
        data = self._read(int(n))
        return data if self._binary else data.decode(self._enc)

    def write(self, data):
        if self._closed:
            raise ValueError("流已关闭")
        if not self.writable:
            raise PermissionError("只读流")
        raw = data if self._binary else str(data).encode(self._enc)
        return self._write(raw)

    def flush(self):
        if not self._closed:
            self._flush()

    def close(self):
        if not self._closed:
            self._closed = True
            self._close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class SafBridgeIO:
    """真机策略：每个调用都过 Kotlin 的 MountBridge 静态方法。

    桥对象由宿主（EmbeddedHost.mount_io）注入，本模块不 import java——
    这样它在任何 CPython 上都能被导入和测试。
    用 JSON 字符串做边界：Python 与 Java 之间只传字符串/字节，
    不试着在 Chaquopy 里捏 DocumentFile 对象。Kotlin 侧负责把结果序列化。
    """

    def __init__(self, bridge):
        if bridge is None:
            raise ValueError("SafBridgeIO 需要宿主注入的 MountBridge")
        self._bridge = bridge
        self._open_sids = set()  # 本实例打开的 Kotlin 流 id，卸载时兜底关闭

    def _b(self):
        return self._bridge

    def describe(self, uri) -> str:
        """treeUri -> 给人看的真实文件系统路径。展示用，不代表有直接文件权限。"""
        return str(self._call(self._b().describePath, str(uri)))

    @staticmethod
    def _call(fn, *a):
        """Java 异常统一转成 MountIOError，不让 JNI 细节漏进扩展。

        只捕 Exception：watchdog 的 CallTimeout 是 BaseException，必须穿透。
        """
        try:
            return fn(*a)
        except MountIOError:
            raise
        except Exception as e:
            raise MountIOError(f"SAF 操作失败：{type(e).__name__}: {e}") from None

    def list(self, uri, rel) -> list:
        raw = str(self._call(self._b().listJson, uri, rel))
        return _loads_list(raw)

    def read_text(self, uri, rel, encoding="utf-8") -> str:
        return str(self._call(self._b().readText, uri, rel, encoding))

    def read_bytes(self, uri, rel) -> bytes:
        return bytes(self._call(self._b().readBytes, uri, rel))

    def write_text(self, uri, rel, text, encoding="utf-8") -> str:
        return str(self._call(self._b().writeText, uri, rel, text, encoding))

    def write_bytes(self, uri, rel, data) -> str:
        return str(self._call(self._b().writeBytes, uri, rel, data))

    def append_text(self, uri, rel, text, encoding="utf-8") -> str:
        return str(self._call(self._b().appendText, uri, rel, text, encoding))

    def append_bytes(self, uri, rel, data) -> str:
        return str(self._call(self._b().appendBytes, uri, rel, data))

    def open_stream(self, uri, rel, mode="r", encoding="utf-8") -> StreamHandle:
        b = self._b()
        sid = int(self._call(b.openStream, uri, rel, mode))
        self._open_sids.add(sid)
        writable = any(c in mode for c in "wax+")

        def _close():
            self._open_sids.discard(sid)
            self._call(b.streamClose, sid)

        return StreamHandle(
            read_fn=lambda n: bytes(self._call(b.streamRead, sid, n)),
            write_fn=lambda data: self._call(b.streamWrite, sid, data),
            flush_fn=lambda: self._call(b.streamFlush, sid),
            close_fn=_close,
            writable=writable,
            binary="b" in mode,
            encoding=encoding,
        )

    def close_streams(self):
        """兜底关闭本实例打开过的全部流（扩展卸载/崩溃时调）。"""
        b = self._b()
        for sid in list(self._open_sids):
            try:
                self._call(b.streamClose, sid)
            except Exception:
                pass
        self._open_sids.clear()

    def exists(self, uri, rel) -> bool:
        return bool(self._call(self._b().exists, uri, rel))

    def is_file(self, uri, rel) -> bool:
        return bool(self._call(self._b().isFile, uri, rel))

    def is_dir(self, uri, rel) -> bool:
        return bool(self._call(self._b().isDir, uri, rel))

    def size(self, uri, rel) -> int:
        return int(self._call(self._b().size, uri, rel))

    def mkdir(self, uri, rel) -> str:
        return str(self._call(self._b().mkdir, uri, rel))

    def remove(self, uri, rel) -> bool:
        return bool(self._call(self._b().remove, uri, rel))

    def rename(self, uri, src, dst) -> str:
        return str(self._call(self._b().rename, uri, src, dst))


class LocalDirIO:
    """沙箱/桌面策略：treeUri 直接当作本地目录。

    SAF 对路径段的约束（不含 / .. 等）已经在 Volume._resolve 里做过了，
    这里再兜一层，防止策略被单独调用时越界。
    """

    def __init__(self, root_base=None):
        self.root_base = Path(root_base).resolve() if root_base else None

    def describe(self, uri) -> str:
        """本地策略下 treeUri 就是目录路径，直接展开成绝对路径。"""
        return str(self._root(uri))

    def _root(self, uri) -> Path:
        p = Path(str(uri)).expanduser().resolve()
        if self.root_base is not None:
            try:
                p.relative_to(self.root_base)
            except ValueError:
                raise MountIOError(f"挂载根越界：{uri}") from None
        return p

    def _target(self, uri, rel) -> Path:
        root = self._root(uri)
        s = str(rel or "").strip().lstrip("/")
        parts = [x for x in s.split("/") if x]
        if any(x in (".", "..") or "\\" in x for x in parts):
            raise MountIOError(f"非法路径：{rel!r}")
        return root.joinpath(*parts)

    def list(self, uri, rel) -> list:
        p = self._target(uri, rel)
        if not p.is_dir():
            return []
        out = []
        try:
            for child in p.iterdir():
                try:
                    st = child.stat()
                    out.append(
                        {
                            "name": child.name,
                            "dir": child.is_dir(),
                            "size": st.st_size if child.is_file() else 0,
                            "mtime": int(st.st_mtime),
                        }
                    )
                except OSError:
                    continue
        except OSError:
            return []
        out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        return out

    def read_text(self, uri, rel, encoding="utf-8") -> str:
        return self._target(uri, rel).read_text(encoding=encoding)

    def read_bytes(self, uri, rel) -> bytes:
        return self._target(uri, rel).read_bytes()

    def write_text(self, uri, rel, text, encoding="utf-8") -> str:
        p = self._target(uri, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding=encoding)
        return str(p)

    def write_bytes(self, uri, rel, data) -> str:
        p = self._target(uri, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def append_text(self, uri, rel, text, encoding="utf-8") -> str:
        p = self._target(uri, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding=encoding) as f:
            f.write(text)
        return str(p)

    def append_bytes(self, uri, rel, data) -> str:
        p = self._target(uri, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("ab") as f:
            f.write(data)
        return str(p)

    def open_stream(self, uri, rel, mode="r", encoding="utf-8") -> StreamHandle:
        p = self._target(uri, rel)
        if any(c in mode for c in "wax+"):
            p.parent.mkdir(parents=True, exist_ok=True)
        # 底层一律二进制打开，文本编解码交给 StreamHandle，和 SafBridgeIO
        # （Kotlin 流永远是字节）保持完全一致的语义。
        raw_mode = "".join(c for c in mode if c in "rwax+") + "b"
        f = p.open(raw_mode)
        return StreamHandle(
            read_fn=lambda n: f.read(n),
            write_fn=lambda data: f.write(data),
            flush_fn=lambda: f.flush(),
            close_fn=lambda: f.close(),
            writable=any(c in mode for c in "wax+"),
            binary="b" in mode,
            encoding=encoding,
        )

    def exists(self, uri, rel) -> bool:
        try:
            return self._target(uri, rel).exists()
        except (MountIOError, OSError):
            return False

    def is_file(self, uri, rel) -> bool:
        try:
            return self._target(uri, rel).is_file()
        except (MountIOError, OSError):
            return False

    def is_dir(self, uri, rel) -> bool:
        try:
            return self._target(uri, rel).is_dir()
        except (MountIOError, OSError):
            return False

    def size(self, uri, rel) -> int:
        p = self._target(uri, rel)
        return p.stat().st_size if p.is_file() else 0

    def mkdir(self, uri, rel) -> str:
        p = self._target(uri, rel)
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    def remove(self, uri, rel) -> bool:
        p = self._target(uri, rel)
        root = self._root(uri)
        if p == root:
            raise MountIOError("不能删除挂载根")
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                p.unlink()
            except FileNotFoundError:
                return False
        return True

    def rename(self, uri, src, dst) -> str:
        a = self._target(uri, src)
        b = self._target(uri, dst)
        root = self._root(uri)
        if a == root or b == root:
            raise MountIOError("不能移动挂载根")
        if not a.exists():
            raise FileNotFoundError(src)
        if a == b:
            return str(b)
        # os.replace 而不是 os.rename：虚拟路径的 rename 契约是「目标存在就
        # 覆盖」（与 POSIX rename 一致）。Windows 上 os.rename 遇到已存在的
        # 目标会抛 FileExistsError(183)，replace 才是可移植的那个。
        b.parent.mkdir(parents=True, exist_ok=True)
        os.replace(a, b)
        return str(b)


def _loads_list(raw) -> list:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise MountIOError(f"后端返回了非法 JSON：{str(raw)[:120]}") from None
    if isinstance(data, dict) and data.get("ok") is False:
        raise MountIOError(str(data.get("error") or "后端操作失败"))
    if not isinstance(data, list):
        raise MountIOError("后端返回的不是数组")
    return data
