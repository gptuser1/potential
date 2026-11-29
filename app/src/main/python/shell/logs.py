"""按扩展分文件的环形日志。

两个消费者：管理页要看最近 200 行，出问题时要把整段 traceback 复制出来。
所以内存留一份 deque（快），磁盘留一份文件（跨重启）。
文件超过 256 KB 就砍掉前一半，自用场景下永远不会无限长。
"""

import threading
import time
from collections import deque
from pathlib import Path

MAX_LINES = 200
MAX_BYTES = 256 * 1024
KEEP_BYTES = 128 * 1024


class ExtLog:

    def __init__(self, path, ext_id: str):
        self.ext_id = ext_id
        self.path = Path(path) if path else None
        self._buf = deque(maxlen=MAX_LINES)
        self._lock = threading.Lock()
        self._size = 0

        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._size = self.path.stat().st_size if self.path.exists() else 0
                if self._size:
                    self._preload()
            except OSError:
                self.path = None

    def _preload(self):
        """把已有日志的尾部读进内存，App 重启后仍能看到上次的记录。"""
        try:
            with self.path.open("rb") as f:
                f.seek(max(0, self._size - 8192))
                chunk = f.read().decode("utf-8", "replace")
            for line in chunk.splitlines()[-MAX_LINES:]:
                self._buf.append(line)
        except OSError:
            pass

    # ---- 写入 ----

    def _emit(self, level: str, msg: str):
        if not isinstance(msg, str):
            msg = str(msg)
        stamp = time.strftime("%H:%M:%S")
        lines = msg.splitlines() or [""]
        with self._lock:
            for i, ln in enumerate(lines):
                prefix = f"{stamp} {level:<5} " if i == 0 else " " * 14
                self._buf.append(prefix + ln)
            if self.path is None:
                return
            payload = "\n".join(
                (f"{stamp} {level:<5} " if i == 0 else " " * 14) + ln
                for i, ln in enumerate(lines)
            ) + "\n"
            try:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(payload)
                self._size += len(payload.encode("utf-8"))
                if self._size > MAX_BYTES:
                    self._trim()
            except OSError:
                self.path = None

    def _trim(self):
        try:
            data = self.path.read_bytes()
            tail = data[-KEEP_BYTES:]
            cut = tail.find(b"\n")
            if cut >= 0:
                tail = tail[cut + 1:]
            self.path.write_bytes(tail)
            self._size = len(tail)
        except OSError:
            self._size = 0

    def debug(self, msg):
        self._emit("DEBUG", msg)

    def info(self, msg):
        self._emit("INFO", msg)

    def warn(self, msg):
        self._emit("WARN", msg)

    def error(self, msg):
        self._emit("ERROR", msg)

    def exception(self, msg):
        import traceback

        self._emit("ERROR", msg + "\n" + traceback.format_exc())

    # ---- 读取 ----

    def tail(self, n: int = MAX_LINES):
        with self._lock:
            items = list(self._buf)
        return items[-n:]

    def text(self) -> str:
        head = f"# {self.ext_id} · 最近 {len(self._buf)} 行\n"
        return head + "\n".join(self.tail())

    def clear(self):
        with self._lock:
            self._buf.clear()
            self._size = 0
            if self.path:
                try:
                    self.path.write_text("", encoding="utf-8")
                except OSError:
                    pass
