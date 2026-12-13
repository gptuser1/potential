"""跨扩展共享键值，对外叫 ctx.shared。一个 SQLite 表，key 全局唯一。

名字不叫 store：它只说了「存」，没说出唯一的差异点——别的扩展能读。
bus 发事件、service 要结果、shared 留状态，三者各占一个维度。

为什么用 SQLite 而不是 kv 那种 JSON：这是唯一会被多个扩展同时写的地方。
两个扩展同一秒 set 不同的 key，JSON 的读-改-写会丢一个；SQLite 的
INSERT ... ON CONFLICT 不会。

命名空间规则：只能写、删自己前缀的 key，读不限。
    ledger.total   只有 ledger 能写
    weekly 想读就 ctx.store.get("ledger.total")
这条规则让「数据是谁的」始终可判定：删扩展时按 owner 删，不误伤别人，
也不会留下没人认领的键。

值一律存 JSON 文本。不存 pickle：那等于允许一个扩展在读取时执行任意构造
函数，跨扩展边界不该有这种能力。
"""

import json
import sqlite3
import threading
from pathlib import Path

MAX_VALUE = 256 * 1024
MAX_KEY = 200


class StoreError(ValueError):
    """key 或值不合法，message 直接给扩展作者看。"""


def check_key(key) -> str:
    if not isinstance(key, str):
        raise StoreError(f"key 必须是字符串，收到 {type(key).__name__}")
    if not key or key != key.strip():
        raise StoreError("key 不能为空，也不能有首尾空白")
    if len(key) > MAX_KEY:
        raise StoreError(f"key 太长（{len(key)} > {MAX_KEY}）")
    if any(ord(c) < 32 for c in key):
        raise StoreError("key 不能含控制字符")
    return key


class Store:

    def __init__(self, path, log=None):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._log = log
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._path), timeout=10.0, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.execute("PRAGMA busy_timeout=8000")
                # 默认 1000 页（4 MB）才 checkpoint，几条小键就能让 -wal 长到几十 KB。
                # 自用负载写少读多：64 页就 checkpoint，checkpoint 后把 WAL 截到 0，
                # 不让一个存着 3 个键的库长期占着 256 KB。
                self._conn.execute("PRAGMA wal_autocheckpoint=64")
                self._conn.execute("PRAGMA journal_size_limit=0")
            except sqlite3.DatabaseError:
                pass
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS kv ("
                "key TEXT PRIMARY KEY, "
                "value TEXT NOT NULL, "
                "owner TEXT NOT NULL, "
                "updated INTEGER NOT NULL)"
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS kv_owner ON kv(owner)")
            self._conn.commit()

    # ---- 读 ----

    def get(self, key, default=None):
        try:
            k = check_key(key)
        except StoreError:
            return default
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM kv WHERE key = ?", (k,)
            ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except ValueError:
            # 值坏了不能把读取方一起拖死：当作不存在，留一条日志
            if self._log:
                self._log.warn(f"store 里的 {k} 不是合法 JSON，已按缺省处理")
            return default

    def has(self, key) -> bool:
        try:
            k = check_key(key)
        except StoreError:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM kv WHERE key = ?", (k,)
            ).fetchone()
        return row is not None

    def keys(self, prefix: str = "") -> list:
        prefix = str(prefix or "")
        with self._lock:
            if prefix:
                rows = self._conn.execute(
                    "SELECT key FROM kv WHERE substr(key, 1, ?) = ? ORDER BY key",
                    (len(prefix), prefix),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT key FROM kv ORDER BY key").fetchall()
        return [r["key"] for r in rows]

    def items(self, prefix: str = "") -> dict:
        out = {}
        for k in self.keys(prefix):
            out[k] = self.get(k)
        return out

    # ---- 写 ----

    def set(self, key, value, owner: str) -> dict:
        k = check_key(key)
        try:
            raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError) as e:
            raise StoreError(f"值无法序列化为 JSON：{e}")
        size = len(raw.encode("utf-8"))
        if size > MAX_VALUE:
            raise StoreError(
                f"{k} 有 {size // 1024} KB，超过单键 {MAX_VALUE // 1024} KB 上限"
            )

        with self._lock:
            self._conn.execute(
                "INSERT INTO kv (key, value, owner, updated) VALUES (?, ?, ?, strftime('%s','now')) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated = excluded.updated",
                (k, raw, owner),
            )
            self._conn.commit()
        return {"key": k, "bytes": size, "owner": owner}

    def delete(self, key, owner: str) -> bool:
        k = check_key(key)
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM kv WHERE key = ? AND owner = ?", (k, owner)
            )
            self._conn.commit()
        return cur.rowcount > 0

    def drop_owner(self, owner: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM kv WHERE owner = ?", (owner,))
            self._conn.commit()
        return cur.rowcount

    # ---- 统计 ----

    def usage(self) -> dict:
        with self._lock:
            total = self._conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(value)), 0) AS b FROM kv"
            ).fetchone()
            rows = self._conn.execute(
                "SELECT owner, COUNT(*) AS n, COALESCE(SUM(LENGTH(value)), 0) AS b "
                "FROM kv GROUP BY owner ORDER BY owner"
            ).fetchall()
        return {
            "keys": total["n"],
            "bytes": total["b"],
            "owners": [
                {"owner": r["owner"], "keys": r["n"], "bytes": r["b"]} for r in rows
            ],
        }

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def __repr__(self):
        return f"<Store {self._path.name}>"


# ---------------------------------------------------------------- ctx 门面


class StoreAPI:
    """扩展看到的 ctx.shared。写入被锁在自己的前缀里。

    只读别人是故意的：共享状态的价值就在于 B 能读到 A 写的值。真正要防的是
    「B 悄悄改掉 A 的数据」——那会让故障定位变成猜谜。
    """

    def __init__(self, ext, store: Store):
        self._ext = ext
        self._s = store
        self._prefix = f"{ext.id}."

    @property
    def prefix(self) -> str:
        return self._prefix

    def _own(self, key):
        k = str(key)
        if not k.startswith(self._prefix):
            raise PermissionError(
                f"store 的 key 必须以 «{self._prefix}» 开头（收到 {k!r}）。"
                f"写别人的前缀等于改别人的数据，不允许。"
            )
        return k

    def get(self, key, default=None):
        return self._s.get(key, default)

    def has(self, key) -> bool:
        return self._s.has(key)

    def set(self, key, value) -> dict:
        return self._s.set(self._own(key), value, self._ext.id)

    def delete(self, key) -> bool:
        return self._s.delete(self._own(key), self._ext.id)

    def keys(self, prefix: str = "") -> list:
        return self._s.keys(prefix)

    def items(self, prefix: str = "") -> dict:
        return self._s.items(prefix)

    def mine(self) -> dict:
        return self._s.items(self._prefix)

    def __repr__(self):
        return f"<StoreAPI {self._ext.id} prefix={self._prefix}>"


_store = None


def init(path, log=None) -> Store:
    global _store
    if _store is None:
        _store = Store(path, log)
    return _store


def reset() -> None:
    """关掉连接并清空单例。恢复备份时数据库文件要被整份替换，
    旧连接握着已删除的 inode，不关掉就会继续写进不存在的文件。"""
    global _store
    if _store is not None:
        _store.close()
        _store = None


def get() -> Store:
    if _store is None:
        raise RuntimeError("store 尚未初始化，bootstrap.start() 必须先调用")
    return _store


def optional():
    return _store
