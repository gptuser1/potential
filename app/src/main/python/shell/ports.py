"""端口池 + bind 审计。

31000 是内核的，扩展只能用 31001–31999。

为什么需要池而不是让扩展随便 bind：两个扩展各自 `bind(("0.0.0.0", 8080))`
时，第二个会抛 OSError(EADDRINUSE)，而错误发生在启动阶段，
表现出来是「这个扩展偶尔加载失败」，极难定位。有了池，冲突变成
「顺延到下一个空闲端口」，且管理页能看到谁占了哪个。

审计是兜底：扩展绕过 ctx.port 直接 socket.bind 时记警告。
Python 层的 socket.socket.bind 可以 patch，C 层不受影响——
这够用，目标是发现问题，不是阻止（同进程内本来就阻止不了）。
"""

import socket
import threading

LO = 31001
HI = 31999

_orig_bind = socket.socket.bind
_patched = False
_patch_lock = threading.Lock()


class PortPool:

    def __init__(self, lo: int = LO, hi: int = HI, log=None):
        self.lo = lo
        self.hi = hi
        self._log = log
        self._used = {}        # port -> owner
        self._lock = threading.RLock()
        self.violations = []   # [(port, at)] 未登记的 bind

    # ---- 申请 ----

    def acquire(self, owner: str, preferred: int = None) -> int:
        with self._lock:
            if preferred is not None:
                if not (self.lo <= preferred <= self.hi):
                    raise ValueError(
                        f"端口 {preferred} 不在 {self.lo}-{self.hi} 区间内"
                    )
                holder = self._used.get(preferred)
                if holder is None:
                    self._used[preferred] = owner
                    return preferred
                if holder == owner:
                    return preferred
                if self._log:
                    self._log.warn(f"端口 {preferred} 已被 {holder} 占用，改为顺延")

            for port in range(self.lo, self.hi + 1):
                if port not in self._used:
                    self._used[port] = owner
                    return port

        raise RuntimeError(f"{self.lo}-{self.hi} 已无空闲端口")

    def release(self, port: int, owner: str = None) -> bool:
        with self._lock:
            holder = self._used.get(port)
            if holder is None:
                return False
            if owner is not None and holder != owner:
                return False
            del self._used[port]
            return True

    def release_owner(self, owner: str) -> int:
        with self._lock:
            mine = [p for p, o in self._used.items() if o == owner]
            for p in mine:
                del self._used[p]
        return len(mine)

    # ---- 查询 ----

    def owner(self, port: int):
        with self._lock:
            return self._used.get(port)

    def owns(self, port: int) -> bool:
        with self._lock:
            return port in self._used

    def list(self) -> list:
        with self._lock:
            return [{"port": p, "owner": o} for p, o in sorted(self._used.items())]

    def stats(self) -> dict:
        with self._lock:
            used = len(self._used)
        return {
            "lo": self.lo,
            "hi": self.hi,
            "used": used,
            "free": (self.hi - self.lo + 1) - used,
            "violations": len(self.violations),
            "ports": self.list(),
        }

    # ---- 审计 ----

    def note_violation(self, port: int):
        import time

        self.violations.append((port, int(time.time())))
        if len(self.violations) > 50:
            self.violations = self.violations[-50:]

    def install_audit(self):
        """patch socket.socket.bind。幂等。"""
        global _patched
        with _patch_lock:
            if _patched:
                return
            pool = self
            log = self._log

            def bind(self, address):
                try:
                    if isinstance(address, (tuple, list)) and len(address) >= 2:
                        port = address[1]
                        if (
                            isinstance(port, int)
                            and pool.lo <= port <= pool.hi
                            and not pool.owns(port)
                        ):
                            pool.note_violation(port)
                            if log:
                                log.warn(
                                    f"检测到未登记的 bind {port}，"
                                    "应改用 ctx.port.acquire()"
                                )
                except Exception:
                    pass
                return _orig_bind(self, address)

            socket.socket.bind = bind
            _patched = True


_pool = None


def init(log=None) -> PortPool:
    global _pool
    if _pool is None:
        _pool = PortPool(log=log)
        _pool.install_audit()
    return _pool


def get() -> PortPool:
    return init()
