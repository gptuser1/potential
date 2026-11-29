"""调用级看门狗：一次扩展调用超时，就把它从运行时里摘出去。

三条边界必须先说清楚，否则会误以为它是「万能保险」：

1. **只覆盖注册过的调用**：扩展 HTTP handler、总线订阅者、定时任务、桌面卡片。
   setup() 里的死循环不在其中——加载锁正被那个线程持有，从别处去中断它，
   只会让「谁在加载」变成更难查的问题。
2. **只能中断回到字节码的线程**：`while True: pass`、纯 Python 递归会被立刻打断；
   阻塞在 C 扩展里（`time.sleep(60)`、某些数据库调用）的线程要等它回到解释器。
   这不是实现缺陷，是 CPython 异步异常本身的语义。
3. **不自动重启**：超时后扩展标记为 stopped，teardown + 摘模块，页面返回 503。
   用户点「重新加载」才会再跑——自动重启只会让死循环变成死循环。

实现是「按线程登记的截止时间 + 一个监控线程」：调用开始时当前线程登记 deadline，
监控线程定期扫描，过期就 dump 调用栈、用 `PyThreadState_SetAsyncExc` 注入
`CallTimeout`（继承 BaseException，扩展常见的 `except Exception` 接不住它），
再交给回调把扩展停掉。
"""

import ctypes
import sys
import threading
import time
import traceback

DEFAULT_TIMEOUT = 5.0
SCAN_INTERVAL = 0.05
STACK_LINES = 16


class CallTimeout(BaseException):
    """注入到超时线程的异常。

    继承 BaseException 是刻意的：`except Exception: pass` 是死循环扩展最常见的
    写法，用 Exception 子类注入等于没注入。代价是内核自己的裸 `except` 也要
    认得它——所以各调用点在 `except Exception` 之前先捕获 CallTimeout。
    """


class _Call:

    __slots__ = ("owner", "what", "deadline", "timeout")

    def __init__(self, owner, what, deadline, timeout):
        self.owner = owner
        self.what = what
        self.deadline = deadline
        self.timeout = timeout


class Watchdog:

    def __init__(self, log=None, on_timeout=None, timeout=None):
        self._log = log
        self._on_timeout = on_timeout or _default_timeout
        self.default_timeout = float(timeout or DEFAULT_TIMEOUT)

        self._calls = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None

        self.timeouts = 0
        self.injected = 0

    # ---- 生命周期 ----

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="watchdog"
            )
            self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)

    def set_timeout(self, seconds):
        self.default_timeout = max(0.05, float(seconds))

    # ---- 调用 ----

    def call(self, owner, fn, what="", timeout=None):
        """在当前线程执行 fn，超过 timeout 秒由监控线程中断。

        超时会以 CallTimeout 从 fn() 里抛出，调用点必须处理；正常返回不受影响。
        """
        self.start()
        limit = float(timeout or self.default_timeout)
        tid = threading.get_ident()
        rec = _Call(str(owner or ""), str(what or ""), time.monotonic() + limit, limit)
        with self._lock:
            self._calls[tid] = rec
        try:
            return fn()
        finally:
            with self._lock:
                if self._calls.get(tid) is rec:
                    self._calls.pop(tid, None)

    # ---- 监控 ----

    def _loop(self):
        while not self._stop.wait(SCAN_INTERVAL):
            now = time.monotonic()
            expired = []
            with self._lock:
                for tid, rec in list(self._calls.items()):
                    if rec.deadline <= now:
                        self._calls.pop(tid, None)
                        expired.append((tid, rec))

            for tid, rec in expired:
                self._fire(tid, rec)

    def _fire(self, tid, rec):
        stack = _stack_of(tid)
        self.timeouts += 1
        if self._log:
            self._log.error(
                f"看门狗：{rec.owner or '内核'} 的 {rec.what or '调用'} "
                f"超过 {rec.timeout:g}s，中断并停止扩展\n{stack}"
            )

        if _inject(tid, CallTimeout):
            self.injected += 1

        cb = self._on_timeout
        if cb is None:
            return

        # 回调放到独立线程：一是先让注入的异常有机会展开，二是
        # stop_extension 要拿加载锁、跑 teardown，不能堵住监控线程
        def run():
            time.sleep(0.05)
            try:
                cb(rec.owner, rec.what, rec.timeout, stack)
            except Exception:
                if self._log:
                    self._log.error("看门狗回调失败\n" + traceback.format_exc())

        threading.Thread(target=run, daemon=True, name=f"wd-stop-{rec.owner or '-'}").start()

    # ---- 查询 ----

    def stats(self) -> dict:
        with self._lock:
            active = len(self._calls)
        return {
            "timeouts": self.timeouts,
            "injected": self.injected,
            "active": active,
            "timeout": self.default_timeout,
        }

    def __repr__(self):
        return f"<Watchdog timeouts={self.timeouts} active={len(self._calls)}>"


# ---------------------------------------------------------------- 辅助


def _stack_of(tid: int) -> str:
    frame = sys._current_frames().get(tid)
    if frame is None:
        return "（线程已结束，取不到调用栈）"
    lines = traceback.format_stack(frame)
    return "".join(lines[-STACK_LINES:])


def _inject(tid: int, exc_type) -> bool:
    """把异常类塞进目标线程。返回是否真的塞进去了。

    必须在目标线程下一次执行字节码时才会生效；目标线程若正阻塞在 C 调用里，
    注入只是「挂起」，等它回到解释器。返回值 >1 表示命中了多个线程态
    （理论上不该发生），按官方建议立刻用 None 撤销。
    """
    try:
        # 不设 argtypes：撤销时必须传 NULL，只有「无声明」的调用才会把
        # Python 的 None 转成 NULL 而不是 Py_None。
        set_async = ctypes.pythonapi.PyThreadState_SetAsyncExc
        n = set_async(ctypes.c_ulong(tid), ctypes.py_object(exc_type))
    except Exception:
        return False

    if n == 0:
        return False
    if n > 1:
        try:
            set_async(ctypes.c_ulong(tid), None)
        except Exception:
            pass
        return False
    return True


def _default_timeout(owner, what, timeout, stack):
    """没显式注册回调时的兜底：停掉那个扩展。

    watchdog 被 server/bus/sched 直接 import，测试里不一定先跑 bootstrap，
    所以这里延迟 import loader，并容忍内核尚未初始化。
    """
    if not owner:
        return
    try:
        from . import loader

        k = loader.kernel()
    except Exception:
        return
    try:
        k.stop_ext(owner, f"调用超时（{timeout:g}s）：{what or '未知调用'}", detail=stack)
    except Exception:
        pass


# ---------------------------------------------------------------- 单例


_wd = None
_wd_lock = threading.Lock()


def get() -> Watchdog:
    global _wd
    with _wd_lock:
        if _wd is None:
            _wd = Watchdog()
        return _wd


def init(log=None, on_timeout=None, timeout=None) -> Watchdog:
    """bootstrap 调用一次。重复调用只更新日志/回调/默认时限。"""
    global _wd
    with _wd_lock:
        if _wd is None:
            _wd = Watchdog(log, on_timeout, timeout)
        else:
            if log is not None:
                _wd._log = log
            if on_timeout is not None:
                _wd._on_timeout = on_timeout
            if timeout is not None:
                _wd.default_timeout = max(0.05, float(timeout))
        _wd.start()
        return _wd


def set_timeout(seconds) -> None:
    get().set_timeout(seconds)


def call(owner, fn, what="", timeout=None):
    return get().call(owner, fn, what, timeout)


def stats() -> dict:
    return get().stats()
