"""命名挂载卷 —— 适配器（Adapter）本体。

扩展看到的是「卷名 + 相对路径」，和 ctx.fs 完全同构：

    ctx.mount.get("照片").read_text("2024/夏/IMG_0001.jpg")
    ctx.fs.read_text("notes/a.md")

两者接口一样，扩展不用记两套 API。差别藏在适配器内部：Volume 把相对路径
翻译成 SAF 授权树上的操作，treeUri 不传给扩展——扩展永远拿不到真实路径，
也就拼不出挂载范围之外的地址。

这一层只做三件事：
  1. 路径防线（和 fs.py 同一套：绝对路径 / ../ / 控制字符全拦）
  2. 接口同构（FSLike 的读写面）
  3. 失败替身（卷不存在 / 未配置 / 授权失效，都在调用点炸，不静默返回空）

后端可换由 mountio.Strategy 负责；两者的边界是「相对路径字符串」。
"""

import json
import os
import re
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

from . import mountio

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
# 内核真实路径占用的顶层名禁止作卷名：挂一个叫 data 的卷会让虚拟路径判定
# 与 /data/user/0/... 这类内核路径混淆（见 vfsbridge）。大小写不敏感。
RESERVED_NAMES = frozenset({"data"})
NAME_HINT = "卷名只能用英文、数字、下划线和减号，长度 1–32，且不能是保留名 data"
MODES = ("ro", "rw")


@runtime_checkable
class FSLike(Protocol):
    """Volume 与 FS 共同满足的结构契约。结构化子类型，不要求继承。"""

    def read_text(self, rel, encoding: str = "utf-8") -> str: ...
    def read_bytes(self, rel) -> bytes: ...
    def read_json(self, rel, default=None): ...
    def write_text(self, rel, text, encoding: str = "utf-8") -> str: ...
    def write_bytes(self, rel, data) -> str: ...
    def write_json(self, rel, obj, indent: int = 0) -> str: ...
    def append_text(self, rel, text, encoding: str = "utf-8") -> str: ...
    def append_bytes(self, rel, data) -> str: ...
    def exists(self, rel) -> bool: ...
    def is_file(self, rel) -> bool: ...
    def is_dir(self, rel) -> bool: ...
    def size(self, rel) -> int: ...
    def list(self, rel="") -> list: ...
    def mkdir(self, rel) -> str: ...
    def remove(self, rel) -> bool: ...
    def rename(self, src, dst) -> str: ...


class Volume:
    """Adapter：把一个命名 SAF 树伪装成一个 FS 风格的只读/读写卷。"""

    def __init__(self, name, uri, io, mode="ro"):
        self.name = name
        self.read_only = mode != "rw"
        self._uri = uri  # 不对外：扩展拿不到 treeUri
        self._io = io

    # ---- 路径防线 ----

    @staticmethod
    def _resolve(rel) -> str:
        if rel is None or rel == "" or rel == ".":
            return ""
        s = str(rel).strip()
        if not s:
            return ""
        if s.startswith("/") or "\\" in s or "\x00" in s:
            raise PermissionError(f"挂载卷内只接受相对路径：{rel!r}")
        parts = []
        for seg in s.split("/"):
            if seg in ("", ".", ".."):
                raise PermissionError(f"非法路径段：{rel!r}")
            if any(ord(c) < 32 for c in seg):
                raise PermissionError(f"路径含控制字符：{rel!r}")
            parts.append(seg)
        return "/".join(parts)

    def _check_size(self, rel):
        n = self._io.size(self._uri, rel)
        if n > mountio.MAX_READ:
            raise ValueError(f"{rel} 有 {n // 1048576} MB，超过单次读取上限")

    # ---- 读 ----

    def read_text(self, rel, encoding="utf-8") -> str:
        r = self._resolve(rel)
        self._check_size(r)
        return self._io.read_text(self._uri, r, encoding)

    def read_bytes(self, rel) -> bytes:
        r = self._resolve(rel)
        self._check_size(r)
        return self._io.read_bytes(self._uri, r)

    def read_json(self, rel, default=None):
        r = self._resolve(rel)
        if not self._io.exists(self._uri, r):
            return default
        try:
            return json.loads(self._io.read_text(self._uri, r, "utf-8"))
        except (OSError, ValueError, mountio.MountIOError):
            return default

    # ---- 写 ----

    def _guard_write(self, rel):
        if self.read_only:
            raise PermissionError(f"卷 «{self.name}» 是只读挂载")

    def write_text(self, rel, text, encoding="utf-8") -> str:
        self._guard_write(rel)
        return self._io.write_text(self._uri, self._resolve(rel), text, encoding)

    def write_bytes(self, rel, data) -> str:
        self._guard_write(rel)
        return self._io.write_bytes(self._uri, self._resolve(rel), data)

    def write_json(self, rel, obj, indent: int = 0) -> str:
        text = json.dumps(obj, ensure_ascii=False, indent=indent or None)
        return self.write_text(rel, text)

    def append_text(self, rel, text, encoding="utf-8") -> str:
        self._guard_write(rel)
        return self._io.append_text(self._uri, self._resolve(rel), text, encoding)

    def append_bytes(self, rel, data) -> str:
        self._guard_write(rel)
        return self._io.append_bytes(self._uri, self._resolve(rel), data)

    # ---- 查询 ----

    def exists(self, rel) -> bool:
        try:
            return self._io.exists(self._uri, self._resolve(rel))
        except (PermissionError, mountio.MountIOError):
            return False

    def is_file(self, rel) -> bool:
        try:
            return self._io.is_file(self._uri, self._resolve(rel))
        except (PermissionError, mountio.MountIOError):
            return False

    def is_dir(self, rel) -> bool:
        try:
            return self._io.is_dir(self._uri, self._resolve(rel))
        except (PermissionError, mountio.MountIOError):
            return False

    def size(self, rel) -> int:
        return self._io.size(self._uri, self._resolve(rel))

    def list(self, rel="") -> list:
        try:
            return self._io.list(self._uri, self._resolve(rel))
        except (PermissionError, mountio.MountIOError):
            return []

    # ---- 结构 ----

    def mkdir(self, rel) -> str:
        self._guard_write(rel)
        return self._io.mkdir(self._uri, self._resolve(rel))

    def remove(self, rel) -> bool:
        self._guard_write(rel)
        r = self._resolve(rel)
        if not r:
            raise PermissionError("不能删除挂载根")
        return self._io.remove(self._uri, r)

    def rename(self, src, dst) -> str:
        a, b = self._resolve(src), self._resolve(dst)
        self._guard_write(src)
        self._guard_write(dst)
        if not a or not b:
            raise PermissionError("不能移动挂载根")
        return self._io.rename(self._uri, a, b)

    def walk(self, rel=""):
        """轻量 Composite：目录和文件用同一个节点接口递归遍历。"""
        for item in self.list(rel):
            yield item
            if item.get("dir"):
                child = (rel + "/" + item["name"]).lstrip("/")
                yield from self.walk(child)

    def __repr__(self):
        return f"<Volume {self.name} {'rw' if not self.read_only else 'ro'}>"


class MountGone:
    """Null Object：卷配置存在但授权失效时的替身。调用点才报错。"""

    def __init__(self, name):
        self.name = name
        self._msg = (
            f"挂载 «{name}» 当前不可用（系统授权可能已收回）。"
            "请到 设置 → 挂载卷 重新授权。"
        )

    def __getattr__(self, item):
        raise PermissionError(self._msg)

    def __call__(self, *a, **kw):
        raise PermissionError(self._msg)

    def __repr__(self):
        return f"<MountGone {self.name}>"


class Missing(MountGone):
    """Null Object：卷名根本没配置。"""

    def __init__(self, name):
        super().__init__(name)
        self._msg = f"没有名为 «{name}» 的挂载卷。现有卷：查看 ctx.mount.names()"


# ---------------------------------------------------------------- 管理器

_lock = threading.RLock()
_instance = None


class MountManager:
    """Facade + 进程单例：卷名的注册表，扩展只通过它拿卷。"""

    def __init__(self, data_dir, io=None, log=None):
        self._path = Path(data_dir) / "mounts.json"
        self._log = log
        self._io = io
        self._mounts = {}  # name -> {"uri":..., "mode":...}
        self._load()

    def _load(self):
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        if not isinstance(raw, dict):
            raw = {}
        items = raw.get("mounts")
        if not isinstance(items, list):
            return
        for it in items:
            if not isinstance(it, dict):
                continue
            name = valid_name(it.get("name"))
            uri = str(it.get("uri") or "").strip()
            mode = it.get("mode") if it.get("mode") in MODES else "ro"
            if name and uri:
                self._mounts[name] = {"uri": uri, "mode": mode}

    def _persist(self):
        payload = {
            "mounts": [
                {"name": n, "uri": v["uri"], "mode": v["mode"]}
                for n, v in sorted(self._mounts.items())
            ]
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name("mounts.json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            pass

    # ---- 扩展可见面 ----

    def names(self) -> list:
        with _lock:
            return sorted(self._mounts)

    def list(self) -> list:
        """给管理页：卷名 + 模式 + 实际文件系统路径（展示用）。"""
        with _lock:
            rows = [(n, dict(v)) for n, v in sorted(self._mounts.items())]
        io = self._io
        out = []
        for n, v in rows:
            uri = v["uri"]
            path = uri  # 回退：解析失败时至少给出原始 treeUri
            if io is not None:
                try:
                    path = io.describe(uri) or uri
                except Exception:
                    pass
            out.append({
                "name": n, "mode": v["mode"],
                "read_only": v["mode"] != "rw", "path": path,
            })
        return out

    def has(self, name) -> bool:
        with _lock:
            return str(name) in self._mounts

    def get(self, name) -> FSLike:
        """返回一个卷适配器（或替身）。扩展永远拿到对象，不拿到 None。"""
        n = str(name or "").strip()
        with _lock:
            info = self._mounts.get(n)
        if info is None:
            return Missing(n or "(空)")
        io = self._io
        if io is None:
            return MountGone(n)
        return Volume(n, info["uri"], io, info["mode"])

    # ---- 管理面（宿主调用） ----

    def add(self, name, uri, mode="ro") -> dict:
        n = valid_name(name)
        if not n:
            raise ValueError(NAME_HINT)
        u = str(uri or "").strip()
        if not u:
            raise ValueError("treeUri 不能为空")
        if mode not in MODES:
            raise ValueError("mode 只能是 ro 或 rw")
        with _lock:
            existing = self._mounts.get(n)
            if existing is not None and existing["uri"] != u:
                n = self._unique(n)
            self._mounts[n] = {"uri": u, "mode": mode}
            self._persist()
        return {"ok": True, "name": n, "mode": mode}

    def add_json(self, name, uri, mode="ro") -> str:
        """给 Kotlin 桥用：直接返回 JSON 字符串，避免 Python repr 拼进 JS。"""
        try:
            return json.dumps(self.add(name, uri, mode), ensure_ascii=False)
        except (ValueError, TypeError) as e:
            return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)

    def _unique(self, name: str) -> str:
        base = name[:28]
        i = 2
        while f"{base}-{i}" in self._mounts:
            i += 1
        return f"{base}-{i}"[:32]

    def rename(self, name, new) -> dict:
        old = str(name or "")
        n = valid_name(new)
        if not n:
            raise ValueError(NAME_HINT)
        with _lock:
            info = self._mounts.get(old)
            if info is None:
                raise KeyError(old)
            if n != old:
                if n in self._mounts:
                    raise ValueError(f"卷名 «{n}» 已存在")
                del self._mounts[old]
                self._mounts[n] = info
                self._persist()
        return {"ok": True, "name": n}

    def remove(self, name) -> dict:
        n = str(name or "")
        with _lock:
            existed = self._mounts.pop(n, None) is not None
            self._persist()
        return {"ok": True, "removed": existed}

    def set_mode(self, name, mode) -> dict:
        if mode not in MODES:
            raise ValueError("mode 只能是 ro 或 rw")
        with _lock:
            info = self._mounts.get(str(name))
            if info is None:
                raise KeyError(str(name))
            info["mode"] = mode
            self._persist()
        return {"ok": True, "name": name, "mode": mode}

    def set_io(self, io):
        with _lock:
            self._io = io

    def __repr__(self):
        return f"<MountManager {len(self._mounts)} mounts>"


def valid_name(name) -> str:
    n = str(name or "").strip()
    if not NAME_RE.match(n):
        return ""
    if n.lower() in RESERVED_NAMES:
        return ""
    return n


def init(data_dir, io=None, log=None) -> MountManager:
    global _instance
    with _lock:
        _instance = MountManager(data_dir, io=io, log=log)
        return _instance


def get() -> MountManager:
    global _instance
    if _instance is None:
        _instance = MountManager(".", io=None)
    return _instance
