"""挂载卷的联合虚拟根（VFS）。

扩展视角里只有一棵目录树：

    /               恒为根目录
    /home           恒为目录（home 是根下的一个目录项）
    /home/a.txt     home 目录项内的相对路径 a.txt
    /data/x/y       data 目录项内的相对路径 x/y

「卷名」「挂载」「授权」是内核内部概念，不出现在这层 API 的语义里。
扩展不需要也不应该直接用 ctx.mount：那一层是卷的注册表，给管理页用；
这里是给扩展用的文件系统。两者的接口形状一致（与 ctx.fs 同构），
差别只在路径空间：ctx.fs 收相对路径，ctx.vfs 收 / 开头的虚拟绝对路径。

这一层只做四件事：
  1. 把 / 开头的虚拟路径拆成「根下目录项 + 项内相对路径」；
  2. 让 / 与 /<目录项> 无条件成为目录节点，不依赖卷适配器对空路径的判定；
  3. 统一路径防线（控制字符、反斜杠、. / .. 段、绝对路径、根不可写不可删）；
  4. 把读写转给 Volume，卷自己的 ro/rw 与读大小上限照旧生效。

刻意不做的事：
  * 不把 ctx.fs / ctx.cache / kv / db 挂进这棵树。它们是每扩展一份的私有
    数据面，挂进来就等于允许别的扩展读到别人的内部状态，也会让「存储」
    里的可清理账目算不清。
  * 不在根下造非卷的虚拟目录。根下的目录项集合 = 卷集合，定义唯一。
  * 不做百分号解码。URL 解码是 HTTP 层的职责，本层只认已解码的路径。

异常约定（让消费者能直接映射成状态码）：
  * 非法路径 / 根或目录项本身不可写不可删  -> PermissionError
  * 根下目录项不存在                        -> 查询类返回 False/[]/0，读写类抛 FileNotFoundError
  * 卷授权失效（MountGone）                 -> 卷适配器自己抛 PermissionError
  * 文件过大 / 底层 SAF 失败                -> ValueError / MountIOError 透传
  * rename 跨卷                             -> PermissionError（不静默降级）
"""

from . import mount as mount_mod

ROOT = "/"


def _parse(vpath) -> tuple:
    """把虚拟绝对路径拆成 (目录项名, 项内相对路径, 段列表)。

    根用 (None, "", []) 表示。只接受 / 开头的绝对路径：相对路径是 ctx.fs
    的领域，两种路径空间不混用，免得「a.txt」到底在哪变成猜谜。
    """
    if not isinstance(vpath, str):
        raise PermissionError("vfs 路径必须是字符串")
    s = vpath.strip()
    if not s:
        s = ROOT
    if not s.startswith("/"):
        raise PermissionError(
            f"vfs 只接受 / 开头的绝对路径（收到 {vpath!r}）；"
            "相对路径请用 ctx.fs"
        )
    if any(ord(c) < 32 for c in s) or "\\" in s:
        raise PermissionError(f"vfs 路径含非法字符：{vpath!r}")
    parts = [seg for seg in s.split("/") if seg]
    if any(seg in (".", "..") for seg in parts):
        raise PermissionError(f"vfs 路径含非法段：{vpath!r}")
    if not parts:
        return None, "", []
    return parts[0], "/".join(parts[1:]), parts


class VFS:
    """一棵以 / 为根、根下目录项即各卷的只读/读写文件系统视图。"""

    def __init__(self, mounts=None):
        self._m = mounts or mount_mod.get()

    # ---- 内部 ----

    def _volume(self, entry):
        """取卷适配器；目录项不存在返回 None（不返回 Missing 替身）。"""
        if entry is None or entry not in self._m.names():
            return None
        return self._m.get(entry)

    def _target(self, vpath, *, write=False, allow_root=False):
        """校验并返回 (卷, 项内相对路径)。"""
        entry, rel, parts = _parse(vpath)
        if entry is None:
            if allow_root:
                return None, ""
            raise PermissionError("vfs 根目录不是文件，只能 list / walk")
        vol = self._volume(entry)
        if vol is None:
            if write:
                raise FileNotFoundError(f"没有目录项 /{entry}")
            return None, rel
        if not rel:
            if write:
                raise PermissionError(f"/{entry} 是目录项本身，不能写或删除")
            return vol, ""
        return vol, rel

    def _guard_no_root(self, vpath):
        """根与根下目录项不能被删除或创建（它们是视图节点，不是真实目录）。"""
        _, _, parts = _parse(vpath)
        if len(parts) <= 1:
            raise PermissionError(f"{vpath!r} 是视图节点，不能创建或删除")

    # ---- 读 ----

    def read_text(self, vpath, encoding="utf-8") -> str:
        vol, rel = self._target(vpath)
        if vol is None:
            raise FileNotFoundError(vpath)
        return vol.read_text(rel, encoding)

    def read_bytes(self, vpath) -> bytes:
        vol, rel = self._target(vpath)
        if vol is None:
            raise FileNotFoundError(vpath)
        return vol.read_bytes(rel)

    def read_json(self, vpath, default=None):
        vol, rel = self._target(vpath)
        if vol is None:
            return default
        return vol.read_json(rel, default)

    # ---- 写 ----

    def write_text(self, vpath, text, encoding="utf-8") -> str:
        vol, rel = self._target(vpath, write=True)
        return vol.write_text(rel, text, encoding)

    def write_bytes(self, vpath, data) -> str:
        vol, rel = self._target(vpath, write=True)
        return vol.write_bytes(rel, data)

    def write_json(self, vpath, obj, indent: int = 0) -> str:
        vol, rel = self._target(vpath, write=True)
        return vol.write_json(rel, obj, indent)

    def append_text(self, vpath, text, encoding="utf-8") -> str:
        vol, rel = self._target(vpath, write=True)
        return vol.append_text(rel, text, encoding)

    def append_bytes(self, vpath, data) -> str:
        vol, rel = self._target(vpath, write=True)
        return vol.append_bytes(rel, data)

    def open_stream(self, vpath, mode="r", encoding="utf-8"):
        """打开分块读写句柄，用于超过 MAX_READ 的大文件。

        语义和内置 open 一致：mode 含 r 读、w 截断写、a 追加、x 新建，
        无 b 时按 encoding 编解码文本（默认 utf-8）。
        但**没有 seek**——SAF 文档流不支持随机定位，调用方按序读写即可。
        视图节点（根 / /<目录项>）不能当文件打开。

        写模式受卷 ro/rw 约束；路径防线复用 _target（控制字符 / .. / 反斜杠
        全拦）。句柄是 mountio.StreamHandle，有 read(n)/write(data)/flush()/
        close() 和上下文管理器。
        """
        writing = any(c in mode for c in "wax+")
        vol, rel = self._target(vpath, write=writing)
        if vol is None:
            raise FileNotFoundError(vpath)
        if not rel:
            raise PermissionError(f"{vpath!r} 是目录项，不能当文件流打开")
        return vol.open_stream(rel, mode, encoding)

    # ---- 查询 ----

    def exists(self, vpath) -> bool:
        entry, rel, parts = _parse(vpath)
        if not parts:
            return True
        vol = self._volume(entry)
        if vol is None:
            return False
        if not rel:
            return True          # 目录项恒为目录节点
        return vol.exists(rel)

    def is_file(self, vpath) -> bool:
        entry, rel, parts = _parse(vpath)
        if not parts or not rel:
            return False         # 根与目录项都不是文件
        vol = self._volume(entry)
        return False if vol is None else vol.is_file(rel)

    def is_dir(self, vpath) -> bool:
        entry, rel, parts = _parse(vpath)
        if not parts or not rel:
            return True          # 根与目录项恒为目录
        vol = self._volume(entry)
        return False if vol is None else vol.is_dir(rel)

    def size(self, vpath) -> int:
        entry, rel, parts = _parse(vpath)
        if not parts or not rel:
            return 0
        vol = self._volume(entry)
        return 0 if vol is None else vol.size(rel)

    def is_writable(self, vpath) -> bool:
        """这个虚拟路径所在卷是否可写。给 os.access(path, W_OK) 用。

        只读语义属于卷（挂载时的 ro/rw），不是文件权限：目录项本身恒可写性
        由卷决定；根不是文件，返回 False。卷不存在/授权失效一律 False。
        """
        entry, rel, parts = _parse(vpath)
        if not parts:
            return False
        vol = self._volume(entry)
        if vol is None:
            return False
        return not getattr(vol, "read_only", True)

    def list(self, vpath=ROOT) -> list:
        """列目录，返回 [{name, dir, size, mtime}]，按目录优先、名字排序。

        / 返回根下的目录项；它们呈现为普通目录，不带卷名之外的任何元数据。
        /<目录项> 返回该项的顶层；空路径的判定不交给卷适配器。
        """
        entry, rel, parts = _parse(vpath)
        if not parts:
            return [
                {"name": n, "dir": True, "size": 0, "mtime": 0}
                for n in sorted(self._m.names())
            ]
        vol = self._volume(entry)
        if vol is None:
            return []
        return vol.list(rel) or []

    # ---- 结构 ----

    def mkdir(self, vpath) -> str:
        self._guard_no_root(vpath)
        vol, rel = self._target(vpath, write=True)
        return vol.mkdir(rel)

    def remove(self, vpath) -> bool:
        self._guard_no_root(vpath)
        vol, rel = self._target(vpath, write=True)
        return vol.remove(rel)

    def rename(self, src, dst) -> str:
        """把 src 移动/改名到 dst，同卷内走后端原生移动（原子、保元数据）。

        跨卷不做：SAF 的 moveDocument 只在单个授权树内有效，跨树无法原子
        移动，静默降级成「读+写+删」既慢又会撞读取上限。跨卷请显式
        read_bytes + write_bytes + remove。
        """
        self._guard_no_root(src)
        self._guard_no_root(dst)
        vol_src, rel_src = self._target(src, write=True)
        vol_dst, rel_dst = self._target(dst, write=True)
        if vol_src is None or vol_dst is None:
            raise FileNotFoundError(src)
        entry_src, _, _ = _parse(src)
        entry_dst, _, _ = _parse(dst)
        if entry_src != entry_dst:
            raise PermissionError(
                f"rename 不支持跨卷（/{entry_src} → /{entry_dst}）；"
                "请用 read_bytes + write_bytes + remove"
            )
        return vol_src.rename(rel_src, rel_dst)

    # ---- 遍历 ----

    def walk(self, vpath=ROOT):
        """深度优先遍历，目录与文件用同一个节点接口。"""
        base = vpath.rstrip("/")
        for item in self.list(vpath):
            yield item
            if item.get("dir"):
                yield from self.walk((base or "") + "/" + item["name"])

    def __repr__(self):
        return f"<VFS {len(self._m.names())} entries>"


def get() -> VFS:
    """给 Ctx 用：拿一个绑定到当前卷注册表的视图。

    每次构造而不是单例：卷注册表本身是进程单例，视图只是薄包装，
    重新构造不会丢状态，也不会在卷被重新初始化后握着旧的引用。
    """
    return VFS(mount_mod.get())
