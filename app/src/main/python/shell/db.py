"""私有 SQLite。一个扩展一个文件，路径不可指定。

三个决定：

1. 每线程一个连接。sqlite3 的连接默认不能跨线程用，而 HTTP 请求是
   ThreadingHTTPServer 分线程处理的。用 thread-local 存连接，
   check_same_thread=False 只是为了让 close() 能从别的线程调。
2. 开 WAL。扩展可能同时有 HTTP 请求和定时任务在读写，WAL 让读不阻塞写。
   代价是多两个文件（-wal / -shm），卸载时要一起删。
3. 不做 ORM，不包 query builder。扩展自己写 SQL——它比任何封装都清楚
   自己要什么，而这层封装一旦做错，排查成本远高于写两句 SQL。

query() 返回 list[dict] 而不是 Row。Row 能用下标但打印出来是元组，
在日志里看不出字段名；dict 多占一点内存，换来的是排错时能直接看懂。
"""

import sqlite3
import threading
from pathlib import Path


class DB:

    def __init__(self, data_dir, log=None):
        self._dir = Path(data_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._file = self._dir / "data.sqlite3"
        self._log = log
        self._local = threading.local()
        self._all = []
        self._lock = threading.Lock()

    # ---- 连接 ----

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is not None:
            return c

        c = sqlite3.connect(str(self._file), timeout=10.0, check_same_thread=False)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=8000")
            # 同 store：小库不该因为默认 4 MB 的 checkpoint 阈值长期挂着大 WAL
            c.execute("PRAGMA wal_autocheckpoint=64")
            c.execute("PRAGMA journal_size_limit=0")
        except sqlite3.DatabaseError:
            pass
        self._local.conn = c
        with self._lock:
            self._all.append(c)
        return c

    def close(self) -> None:
        with self._lock:
            conns, self._all = self._all, []
        for c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    # ---- 写 ----

    def execute(self, sql: str, params=()) -> dict:
        c = self._conn()
        cur = c.execute(sql, params)
        c.commit()
        return {
            "rows": cur.rowcount,
            "lastrowid": cur.lastrowid,
        }

    def executemany(self, sql: str, seq) -> dict:
        c = self._conn()
        cur = c.executemany(sql, seq)
        c.commit()
        return {"rows": cur.rowcount}

    def script(self, sql: str) -> None:
        c = self._conn()
        c.executescript(sql)
        c.commit()

    # ---- 读 ----

    def query(self, sql: str, params=()) -> list:
        c = self._conn()
        cur = c.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql: str, params=()):
        c = self._conn()
        cur = c.execute(sql, params)
        row = cur.fetchone()
        return dict(row) if row else None

    def scalar(self, sql: str, params=(), default=None):
        row = self.query_one(sql, params)
        if not row:
            return default
        return next(iter(row.values()), default)

    # ---- 结构 ----

    def tables(self) -> list:
        rows = self.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [r["name"] for r in rows]

    def columns(self, table: str) -> list:
        # 表名不能参数化，只能拼；做一次白名单校验挡住注入
        if not table.replace("_", "").isalnum():
            raise ValueError(f"表名不合法：{table}")
        rows = self.query(f"PRAGMA table_info({table})")
        return [r["name"] for r in rows]

    def vacuum(self) -> None:
        self._conn().execute("VACUUM")

    def usage(self) -> dict:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self._file) + suffix)
            try:
                total += p.stat().st_size
            except OSError:
                pass
        return {"bytes": total, "file": str(self._file)}

    def __repr__(self):
        return f"<DB {self._file.name}>"
