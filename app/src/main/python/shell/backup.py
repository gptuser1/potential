"""全量备份与恢复。

打包的是「换机后应该原样回来」的东西：

    backup.json      格式版本、内核版本、时间、扩展清单
    plugins/<id>/    扩展代码（不含 .backup 与 __pycache__）
    extdata/<id>/    扩展数据（kv / sqlite / files / cache）
    store.db         共享存储（用 SQLite backup API 取一致快照）
    desktop.json     桌面布局
    state.json       上次运行集合
    settings.json    全局开关与禁用列表

恢复是整份替换，不是合并：备份里没有的扩展不会留下来，否则「恢复」会变成
「再装一遍」；恢复前会先下线全部扩展并关掉 store 连接，再动文件。
"""

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import desktop, importer, settings
from . import manifest as mf
from . import store as store_mod
from . import watchdog

BACKUP_VERSION = 1
MAX_RESTORE_BYTES = 32 * 1024 * 1024
MAX_RESTORE_FILES = 20000
MAX_RESTORE_UNPACKED = 256 * 1024 * 1024

_SKIP_DIRS = {"__pycache__", ".git", ".backup", "data"}


class BackupError_(Exception):
    """恢复失败，message 直接展示给用户。"""


def backup_dir(kernel) -> Path:
    """放在 app 外部私有目录的 backups/ 下：文件管理器 / USB 能拿到。"""
    return Path(kernel.plugins_dir).parent / "backups"


def create(kernel) -> dict:
    root = backup_dir(kernel)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise BackupError_(f"建不了备份目录：{e.strerror}")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = root / f"potential-backup-{stamp}.zip"
    if path.exists():
        path = root / f"potential-backup-{stamp}-{int(time.time() * 1000) % 1000:03d}.zip"

    exts = []
    for ext_id in kernel.order:
        ext = kernel.exts.get(ext_id)
        m = (ext.manifest if ext else None) or {}
        exts.append({"id": ext_id, "version": m.get("version", ""), "name": m.get("name", ext_id)})

    meta = {
        "app": "potential",
        "version": BACKUP_VERSION,
        "kernel": _kernel_version(),
        "at": int(time.time()),
        "exts": exts,
    }

    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr(
                "backup.json", json.dumps(meta, ensure_ascii=False, indent=2)
            )
            _add_tree(zf, Path(kernel.plugins_dir), "plugins", top=True)
            _add_tree(zf, Path(kernel.extdata), "extdata")
            for name in ("desktop.json", "state.json", "settings.json", "mounts.json"):
                f = Path(kernel.data_dir) / name
                if f.is_file():
                    zf.write(f, name)
            # 运行时包的声明与下载源配置（site 产物不进包，恢复后按需重装）。
            for name in ("pkgs.json", "config.json", "catalog.json"):
                f = Path(kernel.data_dir) / "pkg" / name
                if f.is_file():
                    zf.write(f, f"pkg/{name}")
            _add_store(zf, kernel)
    except OSError as e:
        try:
            path.unlink()
        except OSError:
            pass
        raise BackupError_(f"写备份失败：{e.strerror}")

    files = 0
    try:
        with zipfile.ZipFile(path) as zf:
            files = len([i for i in zf.infolist() if not i.is_dir()])
    except OSError:
        pass

    return {
        "ok": True,
        "path": str(path),
        "bytes": _size(path),
        "files": files,
        "exts": exts,
        "message": f"已生成备份（{len(exts)} 个扩展）",
    }


def _kernel_version() -> str:
    from . import loader

    return loader.KERNEL_VERSION


def _size(path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def _add_tree(zf, root: Path, prefix: str, top: bool = False):
    if not root.is_dir():
        return
    for cur, dirs, files in os.walk(root, followlinks=False):
        curp = Path(cur)
        rel_dir = curp.relative_to(root)
        if top and curp == root:
            # 只跳过扩展根下的 data/（0.2.x 的旧数据目录）与备份/缓存目录；
            # 扩展自己的子目录里叫 data 的资源不该被误伤。
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        else:
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for name in files:
            src = curp / name
            if src.is_symlink():
                continue
            rel = rel_dir / name
            zf.write(src, f"{prefix}/{rel.as_posix()}")


def _add_store(zf, kernel):
    src = Path(kernel.data_dir) / "store.db"
    if not src.is_file():
        return
    tmp = Path(kernel.tmp_dir) / f"store-snapshot-{os.getpid()}.db"
    try:
        tmp.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(src), timeout=10.0) as s, sqlite3.connect(
            str(tmp)
        ) as d:
            s.backup(d)
        zf.write(tmp, "store.db")
    except sqlite3.Error:
        # 拿不到一致快照时宁可不带 Store，也不要塞一个可能损坏的库进去
        pass
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 恢复


def restore_from_bytes(kernel, filename: str, data: bytes) -> dict:
    if not data:
        raise BackupError_("文件是空的")
    if len(data) > MAX_RESTORE_BYTES:
        raise BackupError_(
            f"备份太大（{len(data) // 1048576} MB），上限 {MAX_RESTORE_BYTES // 1048576} MB"
        )
    if not filename.lower().endswith(".zip"):
        filename += ".zip"

    tmp_root = Path(tempfile.mkdtemp(prefix="restore-", dir=importer._tmp(kernel)))
    try:
        archive = tmp_root / "src.zip"
        archive.write_bytes(data)
        stage = tmp_root / "unpacked"
        stage.mkdir()
        _extract(archive, stage)

        root = _locate_root(stage)
        if root is None:
            raise BackupError_("zip 里没有 backup.json，不是 Potential 的备份")

        try:
            meta = json.loads((root / "backup.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise BackupError_("backup.json 读不出来")
        if not isinstance(meta, dict) or meta.get("app") != "potential":
            raise BackupError_("不是 Potential 的备份")
        if int(meta.get("version") or 0) > BACKUP_VERSION:
            raise BackupError_(
                f"备份格式版本 {meta.get('version')} 比当前内核新，请先升级 APK"
            )

        plugins_src = root / "plugins"
        restored = _validate_plugins(plugins_src)

        # 先全部下线，再关 Store 连接：有连接握着文件时替换数据库
        # 会留下「删了但还在写」的 inode。
        for ext_id in list(kernel.exts):
            kernel.unload(ext_id)
        store_mod.reset()

        _replace_plugins(kernel, plugins_src)
        _replace_tree(Path(kernel.extdata), root / "extdata")
        _replace_files(Path(kernel.data_dir), root)
        _replace_store(Path(kernel.data_dir), root)

        store_mod.init(Path(kernel.data_dir) / "store.db", kernel.log)
        settings.init(kernel.data_dir, kernel.log)
        watchdog.get().set_timeout(settings.get()["watchdogTimeout"])
        desktop.init(kernel.data_dir, kernel.log)
        # 挂载配置随备份恢复；后端沿用当前 platform（真机 SAF / 沙箱）。
        from . import mount as mount_mod
        from . import platform as platform_mod
        mount_mod.init(
            kernel.data_dir,
            io=platform_mod.get().mount_io(),
            log=kernel.log,
        )

        kernel.scan()
        # 内核级扩展同样随备份恢复：它们不在 lastRunning 里靠 restore 拉起，
        # 必须显式 load_cores，否则恢复后 core 服务/设置子页全部消失。
        # 但 load_cores 成功加载会重写 state.json（此时 _running 只有 core），
        # 把备份里的 lastRunning 覆盖掉，随后的 restore 就找不到 app 扩展了；
        # 先留住备份的 state.json，load_cores 之后再写回。
        state_path = Path(kernel.data_dir) / "state.json"
        try:
            state_text = state_path.read_text(encoding="utf-8")
        except OSError:
            state_text = None
        loaded = kernel.load_cores()
        if state_text is not None:
            try:
                state_path.write_text(state_text, encoding="utf-8")
            except OSError:
                pass
        loaded += kernel.restore()

        kernel.log.info(
            f"已恢复备份：{len(restored)} 个扩展，重新加载 {loaded} 个"
        )
        return {
            "ok": True,
            "message": f"已恢复 {len(restored)} 个扩展",
            "exts": restored,
            "loaded": loaded,
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _extract(archive: Path, dest: Path):
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile:
        raise BackupError_("不是有效的 zip 文件")

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_RESTORE_FILES:
            raise BackupError_(f"文件太多（{len(infos)} 个），上限 {MAX_RESTORE_FILES}")
        if sum(i.file_size for i in infos) > MAX_RESTORE_UNPACKED:
            raise BackupError_("解压后超过 256 MB")

        dest_root = dest.resolve()
        for info in infos:
            rel = Path(info.filename.replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts:
                raise BackupError_(f"zip 里有非法路径：{info.filename}")
            if rel.parts and rel.parts[0] == "__MACOSX":
                continue
            target = (dest / rel).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError:
                raise BackupError_(f"zip 里有越界路径：{info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 64 * 1024)


def _locate_root(stage: Path):
    if (stage / "backup.json").is_file():
        return stage
    subs = [d for d in stage.iterdir() if d.is_dir() and not d.name.startswith(".")]
    if len(subs) == 1 and (subs[0] / "backup.json").is_file():
        return subs[0]
    for d in subs:
        if (d / "backup.json").is_file():
            return d
    return None


def _validate_plugins(src: Path) -> list:
    if not src.is_dir():
        return []
    out = []
    for d in sorted(src.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        try:
            man = mf.parse(d)
        except mf.ManifestError as e:
            raise BackupError_(f"{d.name} 的清单不合法：{e.message}")
        out.append({"id": man["id"], "name": man["name"], "version": man["version"]})
    return out


def _replace_plugins(kernel, src: Path):
    plugins = Path(kernel.plugins_dir)
    plugins.mkdir(parents=True, exist_ok=True)
    for child in list(plugins.iterdir()):
        if child.name.startswith("."):
            # .backup 是代码历史，恢复整份备份时保留它，方便再退回去
            continue
        _remove(child)
    _copy_children(src, plugins)


def _replace_tree(dst: Path, src: Path):
    dst.mkdir(parents=True, exist_ok=True)
    for child in list(dst.iterdir()):
        _remove(child)
    _copy_children(src, dst)


def _copy_children(src: Path, dst: Path):
    if not src.is_dir():
        return
    for child in src.iterdir():
        if child.name.startswith("."):
            continue
        target = dst / child.name
        if child.is_dir():
            shutil.copytree(child, target, symlinks=False)
        else:
            shutil.copy2(child, target)


def _replace_files(data_dir: Path, root: Path):
    for name in ("desktop.json", "state.json", "settings.json"):
        src = root / name
        dst = data_dir / name
        if src.is_file():
            shutil.copy2(src, dst)
        else:
            try:
                dst.unlink()
            except OSError:
                pass
    # 运行时包声明、下载源配置与包目录缓存：恢复到 pkg/ 子目录，
    # 删掉旧 lock 让下次安装重新解析、重载配置。
    pkg_dir = data_dir / "pkg"
    for name in ("pkgs.json", "config.json", "catalog.json"):
        pkg_src = root / "pkg" / name
        if pkg_src.is_file():
            pkg_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pkg_src, pkg_dir / name)
    if (pkg_dir / "pkgs.json").is_file():
        try:
            (pkg_dir / "lock.json").unlink()
        except OSError:
            pass
    # 让已加载的 pkgmgr 重新读取落盘的配置。
    try:
        from . import pkgmgr
        if pkgmgr._root is not None:
            pkgmgr._load_config()
    except Exception:
        pass


def _replace_store(data_dir: Path, root: Path):
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(str(data_dir / "store.db") + suffix).unlink()
        except OSError:
            pass
    src = root / "store.db"
    if src.is_file():
        shutil.copy2(src, data_dir / "store.db")


def _remove(path: Path):
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists() or path.is_symlink():
            path.unlink()
    except OSError:
        pass


def restore_json(kernel, filename: str, data: bytes) -> str:
    """给 Kotlin 侧用的入口：返回一段可直接塞进 JS 的 JSON。"""
    try:
        return json.dumps(
            restore_from_bytes(kernel, filename, data), ensure_ascii=False
        )
    except BackupError_ as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
        )


# ---------------------------------------------------------------- 内核能力 facade


class BackupFacade:
    """备份/恢复内核原语，供 core-backup 内核级扩展经 ctx.kernel.backup 调用。

    业务（页面、任务编排、未来的克隆/加密）在扩展里；这里只做两件必须由内核
    做的事：按内核数据布局打包、卸载并替换全部扩展与数据后重新拉起来。
    """

    def __init__(self, kernel):
        self._k = kernel
        self._busy = threading.Lock()
        self._seq = 0
        self._last = None

    def create(self) -> dict:
        if not self._busy.acquire(blocking=False):
            raise BackupError_("已有备份或恢复任务在进行中")
        try:
            return create(self._k)
        finally:
            self._busy.release()

    def restore(self, filename: str, data: bytes) -> dict:
        # 恢复会卸载全部扩展（包括调用方 core-backup 自己），调用时必须来自
        # 扩展的后台线程，不能挂在看门狗计时的 HTTP handler 里。
        if not self._busy.acquire(blocking=False):
            raise BackupError_("已有备份或恢复任务在进行中")
        self._seq += 1
        seq = self._seq
        try:
            try:
                res = restore_from_bytes(self._k, filename, data or b"")
            except BackupError_ as e:
                self._last = {"seq": seq, "ok": False, "error": str(e),
                              "at": int(time.time())}
                raise
            except Exception as e:
                self._last = {"seq": seq, "ok": False,
                              "error": f"{type(e).__name__}: {e}",
                              "at": int(time.time())}
                raise
            self._last = {
                "seq": seq,
                "ok": True,
                "message": res.get("message", ""),
                "exts": res.get("exts", []),
                "loaded": res.get("loaded", 0),
                "at": int(time.time()),
            }
            return res
        finally:
            self._busy.release()

    def last_restore(self):
        """最近一次恢复的结果（成功或失败都在），供重载后的扩展轮询取回。"""
        last = self._last
        return dict(last) if isinstance(last, dict) else None
