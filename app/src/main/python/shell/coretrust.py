"""内核级扩展的授权记录。

信任来源只有两个：
  1. 随 APK 内置的种子 core —— 目录里有 .builtin 标记（seedBuiltins 复制时写），
     与 APK 同签名，免确认；
  2. 用户显式确认 —— 安装/更新 core 时记录 id + version + kernel 能力；
     版本或能力变了（代码变了）就要求重新确认。

记录放内核 data_dir 而不是扩展自己的 extdata：扩展被删/重装不能自己保留授权。
"""

import json
import os
import threading
import time

_lock = threading.RLock()


def _path(kernel):
    return kernel.data_dir / "core_trust.json"


def _read(kernel) -> dict:
    try:
        data = json.loads(_path(kernel).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(kernel, data: dict) -> None:
    p = _path(kernel)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name("core_trust.json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def is_seeded(ext) -> bool:
    return (ext.path / ".builtin").exists()


def is_trusted(kernel, ext) -> bool:
    """非 core 一律视为已信任（走普通扩展流程）；core 按种子或授权记录判断。"""
    m = ext.manifest or {}
    if m.get("type") != "core":
        return True
    if is_seeded(ext):
        return True
    rec = _read(kernel).get(ext.id) or {}
    return (
        rec.get("version") == m.get("version")
        and list(rec.get("kernel") or []) == list(m.get("kernel") or [])
    )


def approve(kernel, ext_id: str, version: str, abilities, source: str = "") -> None:
    with _lock:
        data = _read(kernel)
        data[ext_id] = {
            "version": version,
            "kernel": list(abilities or []),
            "source": source,
            "at": int(time.time()),
        }
        _write(kernel, data)


def revoke(kernel, ext_id: str) -> None:
    with _lock:
        data = _read(kernel)
        if ext_id in data:
            del data[ext_id]
            _write(kernel, data)
