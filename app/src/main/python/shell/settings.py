"""内核设置：扩展总开关、单扩展禁用、运行时参数与桌面外观偏好。

只放「影响内核/桌面行为」的开关，不放扩展自己的配置。写进 files/settings.json：

    {"extensionsEnabled": true, "disabled": ["example-lab"], "pausedRunning": [],
     "watchdogTimeout": 5, "cardRefresh": 15, "httpTimeout": 15,
     "ui": {"theme": "dark", "view": "grid", "density": "normal",
            "font": "normal", "accent": "#4C8DFF", "cards": true,
            "collapsed": [], "skin": ""}}

pausedRunning 不是用户设置，是总开关关闭前正在运行的集合。关闭时内核会
把所有扩展下线，重新打开时按这份快照恢复；否则 state.json 被清空，用户
再打开总开关会发现「什么都没了」。

ui 是桌面个性化偏好，只影响桌面壳（不影响扩展自己的页面）。它写进同一个
settings.json，因此会被「备份与恢复」整份带走。
"""

import json
import os
import re
import threading
from pathlib import Path

_lock = threading.RLock()
_path = None
_data = None
_log = None

# key: (最小, 最大, 默认)
TUNABLES = {
    "watchdogTimeout": (2, 120, 5),
    "cardRefresh": (5, 600, 15),
    "httpTimeout": (5, 300, 15),
}

# 桌面外观偏好。取值用枚举而不是自由输入，避免前端拿到非法值把页面弄乱。
UI_DEFAULT = {
    "theme": "dark",      # dark | black（纯黑 AMOLED）
    "view": "grid",       # grid | list
    "density": "normal",  # compact | normal | loose
    "font": "normal",     # small | normal | large
    "accent": "#4C8DFF",  # 预设色板之一
    "cards": True,        # 卡片区是否显示
    "collapsed": [],      # 折叠起来的分组名
    "skin": "",           # 外挂主题包 id；空串 = 只用内置样式
}
UI_CHOICES = {
    "theme": ("dark", "black"),
    "view": ("grid", "list"),
    "density": ("compact", "normal", "loose"),
    "font": ("small", "normal", "large"),
}
ACCENTS = ("#4C8DFF", "#3DDC84", "#FFB020", "#FF5C5C", "#A97BFF", "#00BCD4")


def init(data_dir, log=None) -> dict:
    global _path, _log
    base = Path(data_dir)
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _path = base / "settings.json"
    _log = log
    _load()
    if log is not None:
        log.info(
            f"设置：扩展{'启用' if _data['extensionsEnabled'] else '已全局禁用'}"
            f"，单独禁用 {len(_data['disabled'])} 个"
        )
    return get()


def _load() -> None:
    global _data
    raw = None
    if _path is not None and _path.is_file():
        try:
            raw = json.loads(_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
    if not isinstance(raw, dict):
        raw = {}
    _data = {
        "extensionsEnabled": raw.get("extensionsEnabled") is not False,
        "disabled": _ids(raw.get("disabled")),
        "pausedRunning": _ids(raw.get("pausedRunning")),
    }
    for key in TUNABLES:
        _data[key] = _clamp_tunable(key, raw.get(key))
    _data["ui"] = _clean_ui(raw.get("ui"))


def _ids(v) -> list:
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        if isinstance(x, str) and x and x not in out:
            out.append(x)
    return out


def _clamp_tunable(key, value):
    low, high, default = TUNABLES[key]
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _clean_tunable(key, value):
    if key not in TUNABLES:
        raise ValueError(f"未知的内核参数：{key}")
    low, high, _ = TUNABLES[key]
    if isinstance(value, bool):
        raise ValueError(f"{key} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} 必须是整数") from None
    if number < low or number > high:
        raise ValueError(f"{key} 必须在 {low}–{high} 之间")
    return number


def _clean_ui(value):
    """把任意输入洗成合法的 ui 字典：未知键丢弃、非法值回退默认。"""
    raw = value if isinstance(value, dict) else {}
    out = dict(UI_DEFAULT)
    for key, choices in UI_CHOICES.items():
        v = raw.get(key)
        if v in choices:
            out[key] = v
    accent = raw.get("accent")
    if isinstance(accent, str) and accent in ACCENTS:
        out["accent"] = accent
    cards = raw.get("cards")
    if isinstance(cards, bool):
        out["cards"] = cards
    skin = raw.get("skin")
    if isinstance(skin, str) and re.match(r"^[a-z0-9][a-z0-9-]{0,62}$", skin):
        out["skin"] = skin
    out["collapsed"] = _ids(raw.get("collapsed"))[:64]
    return out


def get() -> dict:
    """返回副本。调用方改返回值不会影响内核状态。"""
    with _lock:
        out = {
            "extensionsEnabled": _data["extensionsEnabled"],
            "disabled": list(_data["disabled"]),
            "pausedRunning": list(_data["pausedRunning"]),
        }
        for key in TUNABLES:
            out[key] = _data[key]
        out["ui"] = dict(_data["ui"])
        out["ui"]["collapsed"] = list(_data["ui"]["collapsed"])
        return out


def enabled() -> bool:
    with _lock:
        return bool(_data["extensionsEnabled"])


def is_ext_enabled(ext_id: str) -> bool:
    with _lock:
        return _data["extensionsEnabled"] and ext_id not in _data["disabled"]


def set_global(value: bool, running=None) -> dict:
    """切换总开关。

    running 只在关闭时传：调用方先把正在运行的 id 列表拿进来，
    等所有扩展都下线后再写进 pausedRunning。
    """
    with _lock:
        _data["extensionsEnabled"] = bool(value)
        if value:
            _data["pausedRunning"] = []
        elif running is not None:
            _data["pausedRunning"] = _ids(running)
        _persist()
        return get()


def set_ext_enabled(ext_id: str, value: bool) -> dict:
    with _lock:
        rest = [i for i in _data["disabled"] if i != ext_id]
        _data["disabled"] = rest if value else _ids(rest + [ext_id])
        if ext_id in _data["pausedRunning"] and not value:
            _data["pausedRunning"] = [i for i in _data["pausedRunning"] if i != ext_id]
        _persist()
        return get()


def set_tunables(values: dict) -> dict:
    """校验全部参数后再一次性写入，避免一半新一半旧。"""
    cleaned = {key: _clean_tunable(key, value) for key, value in values.items()}
    with _lock:
        _data.update(cleaned)
        _persist()
        return get()


def set_ui(values: dict) -> dict:
    """合并式更新外观偏好：只改传进来的键，其余保持不变。"""
    if not isinstance(values, dict):
        raise ValueError("ui 必须是对象")
    unknown = set(values) - set(UI_DEFAULT)
    if unknown:
        raise ValueError(f"未知的 ui 项：{', '.join(sorted(unknown))}")
    with _lock:
        merged = dict(_data["ui"])
        merged.update(values)
        _data["ui"] = _clean_ui(merged)
        _persist()
        return get()


def take_paused_running() -> list:
    """总开关重新打开时取走快照；取一次就清空，避免重复恢复。"""
    with _lock:
        ids = list(_data["pausedRunning"])
        _data["pausedRunning"] = []
        _persist()
        return ids


def _persist() -> None:
    if _path is None:
        return
    payload = {
        "extensionsEnabled": _data["extensionsEnabled"],
        "disabled": _data["disabled"][:512],
        "pausedRunning": _data["pausedRunning"][:512],
    }
    for key in TUNABLES:
        payload[key] = _data[key]
    payload["ui"] = _data["ui"]
    try:
        tmp = _path.with_name("settings.json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _path)
    except OSError:
        pass


def optional():
    """给 loader 用：测试或早期启动时设置还没 init，不能因此崩掉。"""
    return _data


def ready() -> bool:
    return _data is not None
