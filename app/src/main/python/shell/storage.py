"""磁盘占用统计与清理动作。

清理是唯一会删用户数据的代码路径，所以集中在这一层：
每个动作返回「删了什么、释放了多少」，页面只负责显示，不自己拼路径。

盘上四类东西，边界必须清楚，否则「清缓存」迟早会删掉不该删的：

  代码    plugins/<id>/               重装即覆盖；删掉等于卸载
  数据    extdata/<id>/               kv.json / data.sqlite3 / files/
  缓存    extdata/<id>/cache/         可再生的中间产物，随时可删
  日志    logs/<id>.log               环形，超 256 KB 自动砍半

一次导入的临时解压走 data_dir/tmp/，进程启动时清空——它不该跨进程存活。
备份在 plugins/.backup/<id>/<stamp>/，只留最近 10 份，属于代码的历史版本。

统计一律不跟随符号链接：扩展可以自己 ln -s 一个指向外部的大文件，
顺着链接算会让「我占了多少」变成一个假数。
"""

import os
import shutil
from pathlib import Path

from . import desktop
from . import store as store_mod

KEEP_CACHE = True  # 占位：缓存目录清空后保留空目录，避免扩展下次写文件时先 mkdir


# ---------------------------------------------------------------- 统计


def _size(path) -> int:
    p = Path(path)
    try:
        if p.is_file():
            return p.stat().st_size
        if not p.is_dir():
            return 0
    except OSError:
        return 0

    total = 0
    for root, dirs, files in os.walk(p, followlinks=False):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name), follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def _db_size(data_dir: Path) -> int:
    # WAL 模式下真正占盘的是三个文件，只看 .sqlite3 会少算一半
    return sum(_size(str(data_dir / ("data.sqlite3" + s))) for s in ("", "-wal", "-shm"))


def _rm(path) -> int:
    p = Path(path)
    n = _size(p)
    try:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists() or p.is_symlink():
            p.unlink()
    except OSError:
        return 0
    return n


def ext_usage(kernel, ext) -> dict:
    data_dir = Path(ext.data_dir)
    cache = _size(data_dir / "cache")
    raw = _size(data_dir)
    manifest = ext.manifest or {}

    return {
        "id": ext.id,
        "name": manifest.get("name", ext.id),
        "state": ext.state,
        "code": _size(ext.path),
        "data": max(0, raw - cache),
        "cache": cache,
        "kv": _size(data_dir / "kv.json"),
        "db": _db_size(data_dir),
        "files": _size(data_dir / "files"),
        "log": _size(Path(kernel.logs_dir) / f"{ext.id}.log"),
        "total": _size(ext.path) + raw + _size(Path(kernel.logs_dir) / f"{ext.id}.log"),
    }


def overview(kernel) -> dict:
    exts = []
    known = set()
    for ext_id in kernel.order:
        ext = kernel.exts.get(ext_id)
        if ext is None:
            continue
        known.add(ext_id)
        exts.append(ext_usage(kernel, ext))

    # extdata 里有、plugins 里没有的目录：删扩展时选了「保留数据」留下的
    orphans = []
    try:
        for d in sorted(Path(kernel.extdata).iterdir()):
            if d.is_dir() and d.name not in known and not d.name.startswith("."):
                orphans.append({"id": d.name, "bytes": _size(d)})
    except OSError:
        pass

    # 没有对应扩展的日志（手动删过 plugins/ 的情况）
    orphan_logs = []
    try:
        for f in sorted(Path(kernel.logs_dir).iterdir()):
            stem = f.stem
            if f.suffix == ".log" and stem not in known and stem != "_kernel":
                orphan_logs.append({"id": stem, "bytes": _size(f)})
    except OSError:
        pass

    backup_count, backup_bytes = 0, 0
    try:
        for f in Path(kernel.backup_dir).rglob("*"):
            if f.is_file():
                backup_count += 1
                backup_bytes += _size(f)
    except OSError:
        pass

    tmp_bytes = _size(getattr(kernel, "tmp_dir", Path(kernel.data_dir) / "tmp"))
    kernel_log = _size(Path(kernel.logs_dir) / "_kernel.log")
    # Store 是跨扩展共用的，不属于任何单个扩展；但也确实占了盘
    store_bytes = sum(
        _size(Path(kernel.data_dir) / ("store.db" + s)) for s in ("", "-wal", "-shm")
    )
    # WebView 的缓存不在 filesDir 里，而在它的父目录：/data/data/<pkg>/app_webview。
    # 清理由 Kotlin 侧的 WebStorage / CookieManager / 目录删除完成，这里只统计。
    webview_dir = Path(kernel.data_dir).parent / "app_webview"
    webview_bytes = _size(webview_dir)

    code_total = sum(e["code"] for e in exts)
    data_total = sum(e["data"] for e in exts) + sum(o["bytes"] for o in orphans)
    log_total = sum(e["log"] for e in exts) + kernel_log + sum(o["bytes"] for o in orphan_logs)

    disk = {}
    try:
        u = shutil.disk_usage(str(kernel.data_dir))
        disk = {"free": u.free, "total": u.total}
    except OSError:
        pass

    return {
        "ok": True,
        "total": (
            code_total
            + data_total
            + log_total
            + backup_bytes
            + tmp_bytes
            + store_bytes
            + webview_bytes
        ),
        "parts": {
            "code": code_total,
            "data": data_total,
            "logs": log_total,
            "backup": backup_bytes,
            "tmp": tmp_bytes,
            "store": store_bytes,
            "webview": webview_bytes,
        },
        "exts": exts,
        "orphans": orphans,
        "orphanLogs": orphan_logs,
        "backup": {"count": backup_count, "bytes": backup_bytes},
        "tmp": {"bytes": tmp_bytes},
        "webview": {
            "bytes": webview_bytes,
            "path": str(webview_dir),
            "over200MB": webview_bytes > 200 * 1024 * 1024,
        },
        "kernelLog": {"bytes": kernel_log},
        "disk": disk,
        "paths": {
            "plugins": str(kernel.plugins_dir),
            "data": str(kernel.data_dir),
            "extdata": str(kernel.extdata),
            "logs": str(kernel.logs_dir),
            "tmp": str(kernel.tmp_dir),
            "backups": str(kernel.backup_dir),
        },
    }


# ---------------------------------------------------------------- 清理


def clear_cache(ext) -> dict:
    p = Path(ext.data_dir) / "cache"
    freed = _rm(p)
    if KEEP_CACHE:
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return {"ok": True, "freed": freed, "what": "缓存"}


def clear_data(kernel, ext) -> dict:
    """清空一个扩展的全部数据，但保留代码。

    整目录删掉再重建，而不是逐个文件名删：kv 隔离出来的 kv.bad.<ts>.json、
    扩展自己往 data_dir 根上写的杂项，逐个列举总会漏，漏掉的那部分会让
    「清完了怎么还占着几百 K」变成一个查不出原因的问题。

    调用方必须先 unload：SQLite 的连接还开着时删文件，在 Android 上
    会留下一个已删除但仍在写的 inode，看起来像「清了但空间没回来」。
    """
    root = Path(ext.data_dir)
    if ext.ctx is not None:
        # 兜底：正常入口（HTTP）已经先 unload 过了
        kernel.unload(ext.id)
    before = _size(root)
    _rm(root)
    try:
        root.mkdir(parents=True, exist_ok=True)
        (root / "cache").mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    st = store_mod.optional()
    keys = st.drop_owner(ext.id) if st is not None else 0
    ext.log.warn(f"数据已被清空（释放 {before} 字节，store 键 {keys} 个）")
    return {
        "ok": True,
        "freed": max(0, before - _size(root)),
        "storeKeys": keys,
        "what": "数据",
    }


def delete_ext(kernel, ext_id: str, keep_data: bool = True) -> dict:
    """删除扩展代码。默认保留数据（FR-6.4）。"""
    ext = kernel.get(ext_id)
    if ext is None:
        return {"ok": False, "error": f"没有扩展 {ext_id}"}

    kernel.unload(ext_id)

    freed = _rm(Path(kernel.plugins_dir) / ext_id)
    _rm(Path(kernel.backup_dir) / ext_id)

    # scan 发现目录没了会往这个扩展的日志写一行「已下线」，日志会被重新建出来。
    # 所以要等 scan 之后删日志，顺序反了会留下一个只有一行的文件。
    desktop.drop(ext_id)
    kernel.scan()
    _rm(Path(kernel.logs_dir) / f"{ext_id}.log")

    if not keep_data:
        freed += _rm(Path(kernel.extdata) / ext_id)
        st = store_mod.optional()
        if st is not None:
            st.drop_owner(ext_id)

    return {
        "ok": True,
        "id": ext_id,
        "freed": freed,
        "keptData": bool(keep_data),
        "what": "扩展",
    }


def clear_logs(kernel, ext_id: str = "") -> dict:
    if ext_id:
        ext = kernel.get(ext_id)
        p = Path(kernel.logs_dir) / f"{ext_id}.log"
        freed = _size(p)
        if ext is not None:
            ext.log.clear()
        else:
            _rm(p)
        return {"ok": True, "freed": freed, "what": "日志"}

    before = _size(kernel.logs_dir)
    for ext_id in list(kernel.exts):
        ext = kernel.exts[ext_id]
        try:
            ext.log.clear()
        except Exception:
            pass
    kernel.log.clear()
    # clear() 只截断，长度已经归零；再补一刀删掉残留的陌生日志
    try:
        for f in Path(kernel.logs_dir).glob("*.log"):
            if f.stem not in kernel.exts and f.stem != "_kernel":
                _rm(f)
    except OSError:
        pass
    return {"ok": True, "freed": max(0, before - _size(kernel.logs_dir)), "what": "日志"}


def clear_backups(kernel, ext_id: str = "") -> dict:
    target = Path(kernel.backup_dir) / ext_id if ext_id else Path(kernel.backup_dir)
    freed = _rm(target)
    if ext_id:
        # 清掉某个扩展的备份后，空的 .backup/ 目录也不必留着
        try:
            if not any(target.parent.iterdir()):
                target.parent.rmdir()
        except OSError:
            pass
    return {"ok": True, "freed": freed, "what": "备份"}


def clear_orphans(kernel) -> dict:
    """清掉没有对应代码的数据目录与日志。"""
    known = set(kernel.exts)
    freed = 0
    removed = []
    try:
        for d in Path(kernel.extdata).iterdir():
            if d.is_dir() and d.name not in known and not d.name.startswith("."):
                freed += _rm(d)
                removed.append(d.name)
    except OSError:
        pass
    try:
        for f in Path(kernel.logs_dir).glob("*.log"):
            if f.stem not in known and f.stem != "_kernel":
                freed += _rm(f)
                removed.append(f.stem + ".log")
    except OSError:
        pass

    # 代码没了、数据目录还在的扩展，它在 Store 里的键也是无主的
    st = store_mod.optional()
    if st is not None:
        for row in st.usage()["owners"]:
            if row["owner"] not in known:
                st.drop_owner(row["owner"])
                removed.append(row["owner"] + "（store）")
    return {"ok": True, "freed": freed, "removed": removed, "what": "残留"}


def clear_tmp(kernel) -> dict:
    freed = _rm(kernel.tmp_dir)
    try:
        Path(kernel.tmp_dir).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return {"ok": True, "freed": freed, "what": "临时文件"}
