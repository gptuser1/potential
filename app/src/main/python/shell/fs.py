"""扩展的私有文件目录。

根锁在 data_dir/files。扩展看到的所有路径都是相对这个根的，
传绝对路径、传 ../、用符号链接绕，都会在 _resolve 里被拦下。

三条绕过路径都必须在同一处堵：
  1. 绝对路径      root / "/etc/passwd" 在 pathlib 里会整个替换掉 root
  2. ../ 穿越      root / "../../x"
  3. 符号链接      扩展自己 ln -s 一个指向外部的链接，再顺着它读

第 3 条只有 resolve() 能拦住——它会把链接解开，然后 relative_to 失败。
"""

import shutil
from pathlib import Path

MAX_READ = 64 * 1024 * 1024


class FS:

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- 路径 ----

    def _resolve(self, rel) -> Path:
        if rel is None or rel == "" or rel == ".":
            return self.root

        s = str(rel).strip()
        if not s:
            return self.root

        p = Path(s)
        if p.is_absolute():
            raise PermissionError(f"不接受绝对路径：{s}")

        target = (self.root / p).resolve()
        try:
            target.relative_to(self.root)
        except ValueError:
            raise PermissionError(f"路径越界：{s}") from None
        return target

    def path(self, rel) -> str:
        """把相对路径解析成绝对路径字符串。给需要真实路径的库用（如 opencv）。"""
        return str(self._resolve(rel))

    # ---- 读 ----

    def read_text(self, rel, encoding: str = "utf-8") -> str:
        p = self._resolve(rel)
        self._check_size(p)
        return p.read_text(encoding=encoding)

    def read_bytes(self, rel) -> bytes:
        p = self._resolve(rel)
        self._check_size(p)
        return p.read_bytes()

    def read_json(self, rel, default=None):
        import json

        p = self._resolve(rel)
        if not p.is_file():
            return default
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _check_size(self, p: Path):
        try:
            n = p.stat().st_size
        except OSError:
            return
        if n > MAX_READ:
            raise ValueError(f"{p.name} 有 {n // 1048576} MB，超过单次读取上限")

    # ---- 写 ----

    def write_text(self, rel, text: str, encoding: str = "utf-8") -> str:
        p = self._resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding=encoding)
        return str(p)

    def write_bytes(self, rel, data: bytes) -> str:
        p = self._resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def write_json(self, rel, obj, indent: int = 0) -> str:
        import json

        text = json.dumps(obj, ensure_ascii=False, indent=indent or None)
        return self.write_text(rel, text)

    def append_text(self, rel, text: str, encoding: str = "utf-8") -> str:
        p = self._resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding=encoding) as f:
            f.write(text)
        return str(p)

    def append_bytes(self, rel, data: bytes) -> str:
        p = self._resolve(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("ab") as f:
            f.write(data)
        return str(p)

    def open_stream(self, rel, mode="r", encoding: str = "utf-8"):
        """分块读写句柄（与挂载卷 FSLike 同构），无 seek。

        私有目录是本地真实文件，本可直接 open()，但统一返回 StreamHandle
        让扩展在 ctx.fs / ctx.vfs 之间切换时接口一致。底层二进制打开，
        文本编解码交给 StreamHandle。MAX_READ 对流式不适用。
        """
        from . import mountio
        p = self._resolve(rel)
        if any(c in mode for c in "wax+"):
            p.parent.mkdir(parents=True, exist_ok=True)
        raw_mode = "".join(c for c in mode if c in "rwax+") + "b"
        f = p.open(raw_mode)
        return mountio.StreamHandle(
            read_fn=lambda n: f.read(n),
            write_fn=lambda data: f.write(data),
            flush_fn=lambda: f.flush(),
            close_fn=lambda: f.close(),
            writable=any(c in mode for c in "wax+"),
            binary="b" in mode,
            encoding=encoding,
        )

    # ---- 查询 ----

    def exists(self, rel) -> bool:
        try:
            return self._resolve(rel).exists()
        except PermissionError:
            return False

    def is_file(self, rel) -> bool:
        try:
            return self._resolve(rel).is_file()
        except PermissionError:
            return False

    def is_dir(self, rel) -> bool:
        try:
            return self._resolve(rel).is_dir()
        except PermissionError:
            return False

    def size(self, rel) -> int:
        p = self._resolve(rel)
        return p.stat().st_size if p.is_file() else 0

    def list(self, rel="") -> list:
        """列目录。返回 [{name, dir, size, mtime}]，按目录优先、名字排序。"""
        p = self._resolve(rel)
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

    # ---- 结构 ----

    def mkdir(self, rel) -> str:
        p = self._resolve(rel)
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    def remove(self, rel) -> bool:
        p = self._resolve(rel)
        if p == self.root:
            raise PermissionError("不能删除根目录")
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                p.unlink()
            except FileNotFoundError:
                return False
        return True

    def rename(self, src, dst) -> str:
        a, b = self._resolve(src), self._resolve(dst)
        b.parent.mkdir(parents=True, exist_ok=True)
        # replace 而不是 rename：Windows 上 rename 遇到已存在的目标会抛
        # FileExistsError，而同名覆盖是这里要的语义（与 POSIX rename 一致）。
        a.replace(b)
        return str(b)

    def copy(self, src, dst) -> str:
        a, b = self._resolve(src), self._resolve(dst)
        b.parent.mkdir(parents=True, exist_ok=True)
        if a.is_dir():
            shutil.copytree(a, b, dirs_exist_ok=True)
        else:
            shutil.copy2(a, b)
        return str(b)

    def usage(self) -> dict:
        """这个扩展占了多少磁盘。管理页会显示。"""
        total, files = 0, 0
        for p in self.root.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
                    files += 1
            except OSError:
                continue
        return {"bytes": total, "files": files}

    def __repr__(self):
        return f"<FS {self.root}>"
