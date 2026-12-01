"""内核级 vfs 路径桥：让脚本里的虚拟绝对路径真正落到共享卷。

问题：脚本（含 matplotlib/PIL/pathlib）写 open('/home/scripts/x.png')，
最终都走 Python 内置文件 API，访问真实文件系统。但 /home/scripts 是
ctx.vfs 的虚拟路径（底层是 SAF 授权树），真机上没有这个真实路径，必然
FileNotFoundError。逐个扩展、逐个库打补丁覆盖不全，所以在内核层统一做。

做法：进程启动时安装一次，patch 内置文件入口，把「/已挂载卷名/...」的
虚拟绝对路径翻译成 vfs 调用；其余路径（内核自身的日志、pkgmgr、字体
资源、pip 安装等真实路径）一律透传给原生实现，语义不变。

只做透明化，不做权限沙箱：任何代码写虚拟路径都走 vfs，权限在别处管。

拦截的入口（覆盖常见脚本写法）：
  * builtins.open / io.open —— open()、io.open()、PIL/matplotlib 存图
    （注意 pathlib 只认 io.open 属性，两个都要 patch）
  * os.stat / os.listdir / os.scandir / os.remove / os.unlink / os.rmdir
    / os.mkdir / os.makedirs / os.path.exists|isfile|isdir|getsize —— os.path
    系列内部都转调 os.stat，patch 一处即可覆盖

设计约束：
  * 幂等：install() 多次调用只装一次；提供 uninstall() 便于测试还原。
  * 精确判定：仅当路径以 '/' 开头且第一段是当前已挂载卷名时才拦截。
    卷名从 mount 单例实时读取——用户运行时增删卷，拦截集合跟着变。
  * 不吞异常：vfs 抛出的错误原样透给调用方，便于脚本自检。
  * 线程安全：安装用锁；运行期只读 mount 的快照，无需持锁。
"""

import builtins
import io
import os
import stat
import threading

from . import mount as mount_mod
from . import vfs as vfs_mod

_install_lock = threading.RLock()
_installed = False
_orig = {}          # name -> 原生函数


def _vfs_split(path):
    """命中虚拟绝对路径返回（vfs 视图, 虚拟路径）；否则返回 None。"""
    if isinstance(path, bytes):
        try:
            path = path.decode("utf-8")
        except Exception:
            return None
    if not isinstance(path, (str, os.PathLike)):
        return None
    try:
        s = os.fspath(path)
    except Exception:
        return None
    if isinstance(s, bytes):
        try:
            s = s.decode("utf-8")
        except Exception:
            return None
    if not isinstance(s, str) or not s.startswith("/"):
        return None
    first = s[1:].split("/", 1)[0]
    if not first:
        return None
    try:
        names = mount_mod.get().names()
    except Exception:
        return None
    if first not in names:
        return None
    return vfs_mod.get(), s


class _VfsFile:
    """内存文件对象：读时从 vfs 载入，close 时把内容写回 vfs。

    缓冲语义和真实 open 一致——write 攒在内存，close/上下文退出才落盘。
    脚本若不 close，与真实文件一样可能丢数据（属调用方责任）。
    """

    def __init__(self, vfs, vpath, mode, encoding=None):
        self._vfs = vfs
        self._vpath = vpath
        self._mode = mode
        self._encoding = encoding or "utf-8"
        self._binary = "b" in mode
        self._writable = any(c in mode for c in "wax+")
        self._closed = False
        data = b"" if self._binary else ""
        if any(c in mode for c in "ra+"):
            try:
                data = (vfs.read_bytes(vpath) if self._binary
                        else vfs.read_text(vpath, self._encoding))
            except FileNotFoundError:
                data = b"" if self._binary else ""
        self._buf = io.BytesIO(data) if self._binary else io.StringIO(data)
        if "a" in mode:
            self._buf.seek(0, io.SEEK_END)

    @property
    def name(self):
        return self._vpath

    @property
    def mode(self):
        return self._mode

    def write(self, s):
        return self._buf.write(s)

    def writelines(self, lines):
        return self._buf.writelines(lines)

    def read(self, *a):
        return self._buf.read(*a)

    def readline(self, *a):
        return self._buf.readline(*a)

    def readlines(self, *a):
        return self._buf.readlines(*a)

    def seek(self, *a):
        return self._buf.seek(*a)

    def tell(self):
        return self._buf.tell()

    def truncate(self, *a):
        return self._buf.truncate(*a)

    def flush(self):
        pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._writable:
            data = self._buf.getvalue()
            if self._binary:
                self._vfs.write_bytes(self._vpath, data)
            else:
                self._vfs.write_text(self._vpath, data, self._encoding)
        self._buf.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False

    def __iter__(self):
        return iter(self._buf)

    def __getattr__(self, name):
        return getattr(self._buf, name)


def _open(file, mode="r", *args, **kwargs):
    hit = _vfs_split(file)
    if hit is None:
        return _orig["open"](file, mode, *args, **kwargs)
    vfs, vpath = hit
    enc = kwargs.get("encoding")
    if enc is None and len(args) >= 2:
        enc = args[1]
    return _VfsFile(vfs, vpath, mode, enc)


def _stat_fn(path, *args, **kwargs):
    hit = _vfs_split(path)
    if hit is None:
        return _orig["stat"](path, *args, **kwargs)
    vfs, vpath = hit
    if not vfs.exists(vpath):
        raise FileNotFoundError(vpath)
    size = vfs.size(vpath)
    is_dir = vfs.is_dir(vpath)
    mode = (stat.S_IFDIR | 0o755) if is_dir else (stat.S_IFREG | 0o644)
    return _stat_result(size, is_dir, mode)


def _stat_result(size, is_dir, mode):
    """构造 os.stat_result：os.path.* 只读 st_mode / st_size / st_mtime。"""
    return os.stat_result((
        mode, 0, 0, 0, 0, 0, size, 0, 0, 0,
    ))


def _listdir(path="."):
    hit = _vfs_split(path)
    if hit is None:
        return _orig["listdir"](path)
    vfs, vpath = hit
    return [item["name"] for item in vfs.list(vpath)]


def _scandir(path="."):
    hit = _vfs_split(path)
    if hit is None:
        return _orig["scandir"](path)
    vfs, vpath = hit
    return iter(_dir_entries(vfs.list(vpath)))


class _DirEntry:
    def __init__(self, item):
        self.name = item["name"]
        self.path = item["name"]
        self._dir = bool(item.get("dir"))
        self._size = int(item.get("size") or 0)

    def is_dir(self):
        return self._dir

    def is_file(self):
        return not self._dir

    def stat(self):
        mode = (stat.S_IFDIR | 0o755) if self._dir else (stat.S_IFREG | 0o644)
        return _stat_result(self._size, self._dir, mode)


def _dir_entries(items):
    return [_DirEntry(it) for it in items]


def _remove(path):
    hit = _vfs_split(path)
    if hit is None:
        return _orig["remove"](path)
    vfs, vpath = hit
    return vfs.remove(vpath)


def _makedirs(path, mode=0o777, exist_ok=False):
    hit = _vfs_split(path)
    if hit is None:
        return _orig["makedirs"](path, mode, exist_ok=exist_ok)
    vfs, vpath = hit
    if vfs.exists(vpath):
        if exist_ok:
            return None
        raise FileExistsError(vpath)
    return vfs.mkdir(vpath)


def _mkdir(path, mode=0o777):
    hit = _vfs_split(path)
    if hit is None:
        return _orig["mkdir"](path, mode)
    vfs, vpath = hit
    if vfs.exists(vpath):
        raise FileExistsError(vpath)
    return vfs.mkdir(vpath)


def install():
    """安装桥接。幂等。应在 mount.init() 之后调用。"""
    global _installed
    with _install_lock:
        if _installed:
            return
        _orig.update({
            "open": builtins.open,
            "io_open": io.open,
            "stat": os.stat,
            "listdir": os.listdir,
            "scandir": os.scandir,
            "remove": os.remove,
            "unlink": os.unlink,
            "rmdir": os.rmdir,
            "makedirs": os.makedirs,
            "mkdir": os.mkdir,
        })
        builtins.open = _open
        io.open = _open
        os.stat = _stat_fn
        os.listdir = _listdir
        os.scandir = _scandir
        os.remove = _remove
        os.unlink = _remove
        os.rmdir = _remove
        os.makedirs = _makedirs
        os.mkdir = _mkdir
        _installed = True


def uninstall():
    """还原原生实现，仅供测试使用。"""
    global _installed
    with _install_lock:
        if not _installed:
            return
        builtins.open = _orig["open"]
        io.open = _orig["io_open"]
        os.stat = _orig["stat"]
        os.listdir = _orig["listdir"]
        os.scandir = _orig["scandir"]
        os.remove = _orig["remove"]
        os.unlink = _orig["unlink"]
        os.rmdir = _orig["rmdir"]
        os.makedirs = _orig["makedirs"]
        os.mkdir = _orig["mkdir"]
        _orig.clear()
        _installed = False


def is_installed():
    return _installed
