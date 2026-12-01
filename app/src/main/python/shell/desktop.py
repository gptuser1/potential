"""桌面布局：用户拖出来的顺序、藏起来的图标。

布局是内核的状态，不属于任何扩展。写进 files/desktop.json：

    {"order": ["example-pulse", "example-counter"], "hidden": ["example-lab"], "at": 1732...}

两条纪律：

1. 读的时候按「当前真实存在的扩展」过滤，写的时候原样保留未知 id。
   扩展被删了，它留下的空位不该让整张桌面错位；同一个扩展装回来，
   还能回到它原来的位置。
2. order 里没出现过的扩展（新装的）排在后面，按 id 排。所以第一次装
   不会出现「随机顺序」，之后拖动过的顺序会一直守住。
"""

import json
import threading
import time
from pathlib import Path

_lock = threading.RLock()
_path = None
_data = {"order": [], "hidden": []}


def init(data_dir, log=None) -> None:
    global _path
    base = Path(data_dir)
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _path = base / "desktop.json"
    _load()
    if log is not None:
        log.info(f"桌面布局：{len(_data['order'])} 项有序，{len(_data['hidden'])} 项隐藏")


def _load() -> None:
    global _data
    empty = {"order": [], "hidden": []}
    if _path is None or not _path.is_file():
        _data = empty
        return
    try:
        raw = json.loads(_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _data = empty
        return
    if not isinstance(raw, dict):
        _data = empty
        return
    _data = {
        "order": _ids(raw.get("order")),
        "hidden": _ids(raw.get("hidden")),
    }


def _ids(v) -> list:
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        if isinstance(x, str) and x and x not in out:
            out.append(x)
    return out


def layout(known) -> tuple:
    """给定当前扩展 id 的可迭代集合，返回 (有序 id 列表, 隐藏 id 列表)。

    返回的 order 包含了隐藏项——拖动时前端把整份 order 传回来，藏起来的
    图标位置才不会在下次显示时跑到末尾。
    """
    known = set(known)
    with _lock:
        order = [i for i in _data["order"] if i in known]
        order += sorted(known - set(order))
        hidden = [i for i in _data["hidden"] if i in known]
        return order, hidden


def visible(known) -> list:
    """只要桌面上看得见的，按显示顺序。"""
    order, hidden = layout(known)
    hide = set(hidden)
    return [i for i in order if i not in hide]


def save(order=None, hidden=None) -> dict:
    """整份覆盖。只接受字符串列表；不存在的 id 照样存，留给以后。"""
    with _lock:
        if order is not None:
            _data["order"] = _ids(order)
        if hidden is not None:
            _data["hidden"] = _ids(hidden)
        _persist()
        return dict(_data)


def hide(ext_id) -> dict:
    with _lock:
        if ext_id not in _data["hidden"]:
            _data["hidden"].append(ext_id)
        _persist()
        return dict(_data)


def show(ext_id) -> dict:
    with _lock:
        _data["hidden"] = [i for i in _data["hidden"] if i != ext_id]
        _persist()
        return dict(_data)


def move_to_front(ext_id) -> dict:
    with _lock:
        _data["order"] = [ext_id] + [i for i in _data["order"] if i != ext_id]
        _persist()
        return dict(_data)


def drop(ext_id) -> None:
    """扩展被卸载时清掉它的位置。不写盘也行，但留着会让 order 越拖越长。"""
    with _lock:
        _data["order"] = [i for i in _data["order"] if i != ext_id]
        _data["hidden"] = [i for i in _data["hidden"] if i != ext_id]
        _persist()


def _persist() -> None:
    if _path is None:
        return
    payload = {
        "order": _data["order"][:512],
        "hidden": _data["hidden"][:512],
        "at": int(time.time()),
    }
    try:
        tmp = _path.with_name("desktop.json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_path)
    except OSError:
        pass
