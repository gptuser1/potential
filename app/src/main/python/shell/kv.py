"""私有键值存储。一个扩展一个 JSON 文件。

为什么是 JSON 而不是 SQLite：kv 的典型内容是「设置项」「上次打开的位置」
「某天的缓存」，键少、值小、整体读、整体写。这种负载用 SQLite 是杀鸡用牛刀，
而且 kv.json 可以直接用文本编辑器打开看，出问题时不用装 sqlite 客户端。

写用 tmp + os.replace 的原子替换。手机被拔电池也不会出现半个 JSON 文件——
要么是旧的，要么是新的。这是文件存储唯一必须做对的事。

每次 set 都落盘。kv 不该被高频写：要写高频数据，用 ctx.db。
"""

import json
import os
import threading
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024


class KV:

    def __init__(self, data_dir, log=None):
        self._dir = Path(data_dir)
        self._path = self._dir / "kv.json"
        self._log = log
        self._lock = threading.RLock()
        self._data = {}
        self._dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ---- 磁盘 ----

    def _load(self):
        if not self._path.is_file():
            return
        try:
            raw = self._path.read_text(encoding="utf-8")
            if not raw.strip():
                return
            obj = json.loads(raw)
            if isinstance(obj, dict):
                self._data = obj
            else:
                self._quarantine("顶层不是对象")
        except (OSError, ValueError) as e:
            self._quarantine(str(e))

    def _quarantine(self, reason: str):
        """读坏了就把坏文件挪走，别让扩展每次启动都卡在同一处。"""
        self._data = {}
        try:
            bad = self._path.with_name(f"kv.bad.{int(os.path.getmtime(self._path))}.json")
            os.replace(self._path, bad)
            if self._log:
                self._log.warn(f"kv.json 无法解析（{reason}），已移到 {bad.name}")
        except OSError:
            pass

    def _flush(self):
        # 调用方负责持锁；锁在 set/update/delete 里统一加
        payload = json.dumps(self._data, ensure_ascii=False, separators=(",", ":"))
        if len(payload.encode("utf-8")) > MAX_BYTES:
            raise ValueError(f"kv 超过 {MAX_BYTES // 1048576} MB 上限，改用 ctx.db")

        tmp = self._path.with_name(self._path.name + ".tmp")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    # ---- 读 ----

    def get(self, key: str, default=None):
        with self._lock:
            return self._data.get(key, default)

    def has(self, key: str) -> bool:
        with self._lock:
            return key in self._data

    def keys(self) -> list:
        with self._lock:
            return list(self._data.keys())

    def items(self) -> list:
        with self._lock:
            return list(self._data.items())

    def all(self) -> dict:
        with self._lock:
            return dict(self._data)

    def __getitem__(self, key):
        with self._lock:
            if key not in self._data:
                raise KeyError(key)
            return self._data[key]

    def __contains__(self, key) -> bool:
        return self.has(key)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    # ---- 写 ----

    def set(self, key: str, value) -> None:
        with self._lock:
            self._data[key] = value
            self._flush()

    def __setitem__(self, key, value):
        self.set(key, value)

    def update(self, mapping: dict) -> None:
        with self._lock:
            self._data.update(mapping)
            self._flush()

    def delete(self, key: str) -> bool:
        with self._lock:
            if key not in self._data:
                return False
            del self._data[key]
            self._flush()
            return True

    def pop(self, key: str, default=None):
        with self._lock:
            if key not in self._data:
                return default
            value = self._data.pop(key)
            self._flush()
            return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._flush()

    def __delitem__(self, key):
        if not self.delete(key):
            raise KeyError(key)

    def __repr__(self):
        return f"<KV {len(self._data)} keys>"
