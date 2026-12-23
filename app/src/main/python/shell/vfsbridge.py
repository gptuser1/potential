"""内核级 vfs 路径桥：让脚本里的虚拟绝对路径真正落到共享卷。

问题：脚本（含 matplotlib/PIL/pathlib）写 open('/<卷名>/scripts/x.png')，
最终都走 Python 内置文件 API，访问真实文件系统。但 /<卷名>/scripts 是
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
    / os.mkdir / os.makedirs / os.access / os.rename / os.replace
    / os.chmod / os.utime
  * os.path.exists|isfile|isdir|getsize|getmtime —— 内部都转调 os.stat

设计约束：
  * 幂等：install() 多次调用只装一次；提供 uninstall() 便于测试还原。
  * 精确判定：路径首段命中内核保留前缀 -> 无条件透传真实文件系统；
    否则命中当前已挂载卷名 -> 走 vfs。判定不看路径在真实文件系统上是否
    存在——「真实路径暂时不存在」与「虚拟路径」在 lstat 下不可区分，靠
    存在性探测会把内核新建文件劫持进虚拟卷（实测卷名 tmp 时内核写
    mounts.json.tmp 直接崩）。保留名与卷名校验共用 mount.RESERVED_NAMES。
  * 不吞异常：vfs 抛出的错误原样透给调用方，便于脚本自检。
  * 线程安全：安装用锁；运行期只读 mount 的快照，无需持锁。
"""

import builtins
import errno
import io
import os
import pathlib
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
    # 第一道闸门：内核自身的真实顶层路径无条件透传。判据是名字，不是
    # lstat 存在性——内核新建文件时真实路径尚不存在，存在性探测会把它
    # 误判成虚拟路径（实测卷名 tmp 时 mounts.json.tmp 被劫持，mount.add
    # 当场崩溃）。保留名与 mount.valid_name 共用同一份集合。
    if first.lower() in mount_mod.RESERVED_NAMES:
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

        # 只有「读」和「追加」才需要把已有内容载进缓冲。w / w+ / x / x+ 是
        # 新建或截断，必须从空开始：PIL 存图正是 open(path, "w+b")，若在
        # 这里去读一个尚不存在的文件，真机 SAF 抛的是 MountIOError（不是
        # FileNotFoundError），会冒泡成脚本崩溃。
        # 用 vfs.exists 判断而不是靠异常类型兜底——两种 IO 后端抛的异常
        # 种类不同，靠 except 兜必然漏一个。
        read_existing = ("r" in mode or "a" in mode)
        exists = vfs.exists(vpath)
        # "r" / "r+"：目标必须已存在，语义与内置 open 一致。
        if "r" in mode and not exists:
            raise FileNotFoundError(vpath)
        data = b"" if self._binary else ""
        if read_existing and exists:
            data = (vfs.read_bytes(vpath) if self._binary
                    else vfs.read_text(vpath, self._encoding))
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


def _mtime_of(vfs, vpath):
    """从父目录的 list() 结果里取该项的 mtime；SAF 只在 list 里给这个字段。"""
    parent, _, name = vpath.rpartition("/")
    if not name:
        return 0
    for item in vfs.list(parent or "/"):
        if item.get("name") == name:
            try:
                return int(item.get("mtime") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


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
    return _stat_result(size, is_dir, mode, _mtime_of(vfs, vpath))


def _stat_result(size, is_dir, mode, mtime=0):
    """构造 os.stat_result：os.path.* 只读 st_mode / st_size / st_mtime。

    atime/ctime 用 mtime 近似（SAF 不单独暴露这两个时间）；uid/gid 给 0
    表示未知，mode 固定权限位——SAF 没有 Unix 权限模型，这些字段只能近似，
    但 mtime 必须真，否则依赖缓存失效 / 增量同步的库会全部误判。
    """
    return os.stat_result((
        mode, 0, 0, 0, 0, 0, size, mtime, mtime, mtime,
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
        try:
            self._mtime = int(item.get("mtime") or 0)
        except (TypeError, ValueError):
            self._mtime = 0

    def is_dir(self):
        return self._dir

    def is_file(self):
        return not self._dir

    def stat(self):
        mode = (stat.S_IFDIR | 0o755) if self._dir else (stat.S_IFREG | 0o644)
        return _stat_result(self._size, self._dir, mode, self._mtime)


def _dir_entries(items):
    return [_DirEntry(it) for it in items]


def _make_remove(kind):
    """生成 remove / unlink / rmdir 的包装。

    三者语义不同且必须保留：
      * remove/unlink 只删文件，对目录抛 IsADirectoryError（原生语义）；
      * rmdir 只删空目录，对文件抛 NotADirectoryError，非空抛 ENOTEMPTY。
    真机 SAF 的 delete() 对目录是递归删、不校验空，所以这层必须补上原生
    语义，否则脚本 os.remove(目录) 会把整棵目录树静默删掉。
    shutil.rmtree 会传 dir_fd 等关键字参数——透传分支必须保留原生签名。
    """
    def fn(path, *args, **kwargs):
        hit = _vfs_split(path)
        if hit is None:
            return _orig[kind](path, *args, **kwargs)
        vfs, vpath = hit
        is_dir = vfs.is_dir(vpath)
        if kind in ("remove", "unlink"):
            if is_dir:
                raise IsADirectoryError(errno.EISDIR, "Is a directory", vpath)
            return vfs.remove(vpath)
        # rmdir
        if not is_dir:
            if vfs.exists(vpath):
                raise NotADirectoryError(errno.ENOTDIR, "Not a directory", vpath)
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", vpath)
        if vfs.list(vpath):
            raise OSError(errno.ENOTEMPTY, "Directory not empty", vpath)
        return vfs.remove(vpath)
    fn.__name__ = kind
    return fn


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


def _access(path, mode, *args, **kwargs):
    """os.access：虚拟路径按存在性 + 卷 ro/rw 判定，不用原生 lstat。"""
    hit = _vfs_split(path)
    if hit is None:
        return _orig["access"](path, mode, *args, **kwargs)
    vfs, vpath = hit
    if mode == os.F_OK:
        return vfs.exists(vpath)
    if not vfs.exists(vpath):
        return False
    if mode & os.W_OK and not vfs.is_writable(vpath):
        return False
    if mode & os.X_OK:
        return False  # 虚拟文件没有可执行语义
    return True       # R_OK：卷可读（卷不存在时 exists 已 False）


def _rename(src, dst, *args, **kwargs):
    """os.rename：两端都虚拟走 vfs.rename；一端虚拟一端真实拒绝跨边界。

    不能静默降级成 read+write+delete——那会撞 64MB 上限、丢元数据，且
    跨边界的「移动」语义本来就不成立。原生 rename 是原子的，跨设备同样
    抛 OSError(EXDEV)，这里对齐这个行为。
    """
    a, b = _vfs_split(src), _vfs_split(dst)
    if a is None and b is None:
        return _orig["rename"](src, dst, *args, **kwargs)
    if a is None or b is None:
        raise OSError(errno.EXDEV, "不能跨真实文件系统与虚拟卷移动", f"{src} -> {dst}")
    return a[0].rename(a[1], b[1])


def _replace(src, dst, *args, **kwargs):
    """os.replace：两端都虚拟走 vfs.rename；其余交给原生 replace。

    真实路径必须用原生的 replace，不能借用上面的 rename：POSIX 上两者是同
    一个系统调用，Windows 上却不同——rename 碰到目标已存在直接抛
    FileExistsError(WinError 183)，replace 的契约才是静默覆盖。内核所有原子
    写（kv.json、settings.json、mounts.json、desktop.json、state.json…）都
    是 tmp + os.replace，退化成 rename 会让 Windows 上第二次写入就失败。
    """
    a, b = _vfs_split(src), _vfs_split(dst)
    if a is None and b is None:
        return _orig["replace"](src, dst, *args, **kwargs)
    if a is None or b is None:
        raise OSError(errno.EXDEV, "不能跨真实文件系统与虚拟卷移动", f"{src} -> {dst}")
    return a[0].rename(a[1], b[1])


def _chmod(path, mode, *args, **kwargs):
    """os.chmod：SAF 无文件权限模型，虚拟路径 no-op 成功返回。

    shutil.copy/copy2 复制完内容后会调 chmod 复制权限位。若抛错，copy2
    整体失败（实测 FileNotFoundError），但权限位本来就是伪造的固定值，
    所以 no-op 是这里唯一合理的语义。
    """
    hit = _vfs_split(path)
    if hit is None:
        return _orig["chmod"](path, mode, *args, **kwargs)
    if not hit[0].exists(hit[1]):
        raise FileNotFoundError(hit[1])
    return None


def _utime(path, times=None, *args, **kwargs):
    """os.utime：SAF 没有单独的设置时间 API，虚拟路径 no-op。"""
    hit = _vfs_split(path)
    if hit is None:
        return _orig["utime"](path, times, *args, **kwargs)
    if not hit[0].exists(hit[1]):
        raise FileNotFoundError(hit[1])
    return None


def _listxattr(path, *args, **kwargs):
    """os.listxattr：SAF 无扩展属性，虚拟路径返回空列表。

    shutil.copy2 会调它复制 xattr，不 patch 会因虚拟路径不存在而抛
    FileNotFoundError，导致 copy2 整体失败。
    """
    hit = _vfs_split(path)
    if hit is None:
        return _orig["listxattr"](path, *args, **kwargs)
    return []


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
            "lstat": os.lstat,
            "listdir": os.listdir,
            "scandir": os.scandir,
            "remove": os.remove,
            "unlink": os.unlink,
            "rmdir": os.rmdir,
            "makedirs": os.makedirs,
            "mkdir": os.mkdir,
            "access": os.access,
            "rename": os.rename,
            "replace": os.replace,
            "chmod": os.chmod,
            "utime": os.utime,
            "listxattr": getattr(os, "listxattr", None),
        })
        builtins.open = _open
        io.open = _open
        # Python 3.10 的 pathlib.Path.write_text 走 Path._accessor.open，
        # 那是 io.open 的静态引用、在 pathlib import 时就被捕获，改 io.open 拦不住。
        # 3.11+ 没有 _accessor（pathlib 改为动态 io.open），所以只在存在时补这一处。
        acc = getattr(pathlib.Path, "_accessor", None)
        _orig["path_accessor_open"] = getattr(acc, "open", None) if acc is not None else None
        if _orig["path_accessor_open"] is not None:
            try:
                acc.open = _open
            except (AttributeError, TypeError):
                _orig["path_accessor_open"] = None
        os.stat = _stat_fn
        os.listdir = _listdir
        os.scandir = _scandir
        # 三种删除各自包装、各自透传，绝不能共用一个函数：
        # rmdir 删空目录、unlink/remove 删文件，虚拟路径下还补原生抛错语义。
        os.remove = _make_remove("remove")
        os.unlink = _make_remove("unlink")
        os.rmdir = _make_remove("rmdir")
        os.makedirs = _makedirs
        os.mkdir = _mkdir
        os.access = _access
        os.rename = _rename
        os.replace = _replace
        os.chmod = _chmod
        os.utime = _utime
        if _orig["listxattr"] is not None:
            os.listxattr = _listxattr
        _installed = True


def uninstall():
    """还原原生实现，仅供测试使用。"""
    global _installed
    with _install_lock:
        if not _installed:
            return
        builtins.open = _orig["open"]
        io.open = _orig["io_open"]
        if _orig.get("path_accessor_open") is not None:
            acc = getattr(pathlib.Path, "_accessor", None)
            if acc is not None:
                try:
                    acc.open = _orig["path_accessor_open"]
                except (AttributeError, TypeError):
                    pass
        os.stat = _orig["stat"]
        os.lstat = _orig["lstat"]
        os.listdir = _orig["listdir"]
        os.scandir = _orig["scandir"]
        os.remove = _orig["remove"]
        os.unlink = _orig["unlink"]
        os.rmdir = _orig["rmdir"]
        os.makedirs = _orig["makedirs"]
        os.mkdir = _orig["mkdir"]
        os.access = _orig["access"]
        os.rename = _orig["rename"]
        os.replace = _orig["replace"]
        os.chmod = _orig["chmod"]
        os.utime = _orig["utime"]
        if _orig.get("listxattr") is not None:
            os.listxattr = _orig["listxattr"]
        _orig.clear()
        _installed = False


def is_installed():
    return _installed
