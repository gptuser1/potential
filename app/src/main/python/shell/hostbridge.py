"""宿主桥的 Python 侧中转。

Kotlin 壳只提供原子宿主能力（选一个文件 / 选一个目录 / 分享 / 打开外部应用…），
不知道「zip 是扩展包还是备份」这类业务语义。一次选择走一条统一协议：

  Python Host 方法 -> Kotlin 打开选择器（带 request id）
  Kotlin 回调 shell.hostbridge.on_result(req_id, json)
  Python Host 方法阻塞等待该 request id 的结果

业务组装留在 Python：内核路由拿到文件/目录引用后再决定 import / restore / mount。
"""
import json
import secrets
import threading
import time
from pathlib import Path

TIMEOUT = 600.0

_lock = threading.Lock()
_waiters = {}


class _Waiter:
    __slots__ = ("event", "result", "kind", "at")

    def __init__(self, kind: str):
        self.event = threading.Event()
        self.result = None
        self.kind = kind
        self.at = time.time()


def _prune():
    cutoff = time.time() - TIMEOUT - 60.0
    with _lock:
        for rid, w in list(_waiters.items()):
            if w.at < cutoff and not w.event.is_set():
                _waiters.pop(rid, None)


def begin(kind: str) -> str:
    """登记一次待返回的宿主请求，返回 request id。"""
    _prune()
    rid = secrets.token_hex(16)
    with _lock:
        _waiters[rid] = _Waiter(kind)
    return rid


def wait(rid: str, timeout: float = TIMEOUT) -> dict:
    """阻塞等待 Kotlin 回调结果。超时返回统一错误结构。"""
    with _lock:
        w = _waiters.get(rid)
    if w is None:
        return {"ok": False, "error": "请求已失效"}
    got = w.event.wait(timeout)
    with _lock:
        _waiters.pop(rid, None)
    if not got:
        return {"ok": False, "error": "等待宿主操作超时"}
    if isinstance(w.result, dict):
        return w.result
    return {"ok": False, "error": "宿主返回格式不正确"}


def drop(rid: str) -> None:
    with _lock:
        _waiters.pop(rid, None)


def on_result(rid: str, payload) -> dict:
    """Kotlin 侧统一回调入口：把结果交还给正在等待的 Host 方法。"""
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except ValueError:
            data = {"ok": False, "error": "宿主返回不是有效 JSON"}
    elif isinstance(payload, dict):
        data = payload
    else:
        data = {"ok": False, "error": "宿主返回无效"}
    if not isinstance(data, dict):
        data = {"ok": False, "error": "宿主返回无效"}
    with _lock:
        w = _waiters.get(rid)
    if w is None:
        return {"ok": False, "error": "没有对应的宿主请求"}
    w.result = data
    w.event.set()
    return {"ok": True}


def read_picked(result) -> bytes:
    """读取 pick_document 暂存的本地副本，读完删除。"""
    if not isinstance(result, dict) or not result.get("path"):
        raise FileNotFoundError("没有可读取的文件")
    p = Path(str(result["path"]))
    try:
        return p.read_bytes()
    finally:
        try:
            p.unlink()
        except OSError:
            pass


def _err_text(e: Exception) -> str:
    msg = str(e)
    return msg if msg else type(e).__name__


def legacy_pick(kind: str) -> str:
    """旧版 JS 桥方法（pickZip / pickBackup / pickMount）的兼容转发。

    只保留一个版本周期：内部仍然调用同一套原子 Host 能力与内核业务函数，
    返回给 Kotlin 一段 {"callback": ..., "json": ...}，由 Kotlin 塞进旧回调。
    """
    from . import platform as plat

    callback = {
        "import": "__importResult",
        "restore": "__restoreResult",
        "mount": "__mountResult",
    }.get(kind, "")
    try:
        host = plat.get()
        if kind == "import":
            res = host.pick_document("application/zip,application/octet-stream,*/*")
            if not res.get("ok"):
                payload = {"ok": False, "error": res.get("error") or "未选择文件",
                           "cancelled": bool(res.get("cancelled"))}
            else:
                from . import importer
                from .loader import kernel

                data = read_picked(res)
                payload = importer.install_from_bytes(
                    kernel(), str(res.get("name") or "upload.zip"), data
                )
        elif kind == "restore":
            res = host.pick_document("application/zip,application/octet-stream,*/*")
            if not res.get("ok"):
                payload = {"ok": False, "error": res.get("error") or "未选择文件",
                           "cancelled": bool(res.get("cancelled"))}
            else:
                from . import backup
                from .loader import kernel

                data = read_picked(res)
                payload = backup.restore_from_bytes(
                    kernel(), str(res.get("name") or "backup.zip"), data
                )
        elif kind == "mount":
            res = host.request_mount()
            if not res.get("ok"):
                payload = {"ok": False, "error": res.get("error") or "未选择目录",
                           "cancelled": bool(res.get("cancelled"))}
            else:
                from . import mount

                payload = mount.get().add(
                    res.get("name") or "volume", res.get("uri"), "ro"
                )
        else:
            payload = {"ok": False, "error": f"不认识的旧桥动作：{kind}"}
    except Exception as e:  # 旧桥入口必须永远返回可塞进 JS 的 JSON
        payload = {"ok": False, "error": _err_text(e)}
    return json.dumps(
        {
            "callback": callback,
            "json": json.dumps(payload, ensure_ascii=False),
        },
        ensure_ascii=False,
    )
