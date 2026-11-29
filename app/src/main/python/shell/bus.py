"""进程内事件总线（Bus）。

三个决定：

1. publish 只把事件塞进队列就返回，派发在自己的线程里做。扩展在 handler 里
   再 publish 不会递归爆栈，一个慢订阅者也卡不住 HTTP 线程。
2. 订阅者抛异常一律吞掉并写日志。事件是「通知」不是「调用」，一个订阅者坏了
   不能影响其他人收到。
3. topic 只支持末尾通配：`focus.*` 匹配 `focus.done`、`focus.a.b`，`*` 匹配一切。
   中间通配（`a.*.c`）看着强，实际用不上，还会让「为什么我没收到」变成猜谜。

交付语义是 at-most-once、进程内、不持久化。进程被杀时队列里的东西就没了——
需要可靠投递的，用 Store 存状态，用 Service 拉取。
"""

import queue
import threading
import time
import traceback

from . import watchdog

MAX_QUEUE = 1024


def check_topic(topic) -> str:
    t = str(topic or "").strip()
    if not t:
        raise ValueError("topic 不能为空")
    if any(c.isspace() for c in t):
        raise ValueError(f"topic 不能含空白：{t!r}")
    if len(t) > 120:
        raise ValueError("topic 太长")
    return t


def check_pattern(pattern) -> str:
    p = check_topic(pattern)
    if p == "*":
        return p
    parts = p.split(".")
    if parts.count("*") > 1:
        raise ValueError(f"{p!r} 里有多个 *，只支持一个")
    if "*" in parts and parts[-1] != "*":
        raise ValueError(f"{p!r} 的 * 只能放在末尾（如 focus.*）")
    return p


def matches(pattern: str, topic: str) -> bool:
    if pattern == "*":
        return True
    if pattern.endswith(".*"):
        base = pattern[:-2]
        return topic == base or topic.startswith(base + ".")
    return pattern == topic


class Sub:
    __slots__ = ("id", "pattern", "fn", "owner")

    def __init__(self, sub_id, pattern, fn, owner):
        self.id = sub_id
        self.pattern = pattern
        self.fn = fn
        self.owner = owner

    def to_dict(self):
        return {"id": self.id, "pattern": self.pattern, "owner": self.owner}

    def __repr__(self):
        return f"<Sub {self.owner} {self.pattern}>"


class Bus:

    def __init__(self, log=None):
        self._log = log
        self._subs = []
        self._lock = threading.RLock()
        self._q = queue.Queue(maxsize=MAX_QUEUE)
        self._seq = 0
        self._stop = threading.Event()
        self._thread = None
        self.published = 0
        self.delivered = 0
        self.dropped = 0
        self.failed = 0

    # ---- 生命周期 ----

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="bus")
            self._thread.start()
            if self._log:
                self._log.info("事件总线已启动")

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=1.0)

    # ---- 订阅 ----

    def on(self, pattern, fn, owner: str) -> Sub:
        if not callable(fn):
            raise TypeError("订阅者必须是可调用对象")
        p = check_pattern(pattern)
        with self._lock:
            self._seq += 1
            sub = Sub(self._seq, p, fn, owner)
            self._subs.append(sub)
        return sub

    def off(self, sub) -> bool:
        with self._lock:
            try:
                self._subs.remove(sub)
                return True
            except ValueError:
                return False

    def off_owner(self, owner: str) -> int:
        with self._lock:
            keep = [s for s in self._subs if s.owner != owner]
            n = len(self._subs) - len(keep)
            self._subs = keep
        return n

    # ---- 发布 ----

    def publish(self, topic, payload=None, owner: str = "") -> int:
        t = check_topic(topic)
        with self._lock:
            subs = [s for s in self._subs if matches(s.pattern, t)]
            n = len(subs)
        if n == 0:
            # 没人听也要记一次，否则「发了但没反应」时无法判断是哪一步
            self.published += 1
            return 0

        ev = {"topic": t, "payload": payload, "from": owner, "at": time.time(), "n": n}
        self.published += 1
        try:
            self._q.put_nowait(ev)
        except queue.Full:
            # 丢最旧的一条：宁可少一次通知，也不让一个死循环的扩展把内存吃光
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(ev)
            except queue.Full:
                pass
            self.dropped += 1
            if self.dropped == 1 or self.dropped % 100 == 0:
                if self._log:
                    self._log.warn(
                        f"bus 队列已满，开始丢弃旧事件（累计 {self.dropped} 条）"
                    )
        return n

    def _loop(self):
        while not self._stop.is_set():
            try:
                ev = self._q.get(timeout=0.5)
            except queue.Empty:
                continue

            with self._lock:
                subs = [s for s in self._subs if matches(s.pattern, ev["topic"])]

            for sub in subs:
                try:
                    # 一个订阅者死循环不能把派发线程赔进去：看门狗超时后
                    # 注入 CallTimeout，这里接住，队列继续派发给下一个人。
                    watchdog.call(
                        sub.owner,
                        lambda: sub.fn(ev["payload"]),
                        what=f"bus {ev['topic']}",
                    )
                    self.delivered += 1
                except watchdog.CallTimeout:
                    self.failed += 1
                    if self._log:
                        self._log.error(
                            f"bus 订阅者 {sub.owner} 处理 {ev['topic']} 超时，已被看门狗停止"
                        )
                except BaseException:
                    self.failed += 1
                    if self._log:
                        self._log.error(
                            f"bus 订阅者 {sub.owner} 处理 {ev['topic']} 失败\n"
                            + traceback.format_exc()
                        )

    # ---- 查询 ----

    def subscribers(self, topic: str) -> list:
        t = check_topic(topic)
        with self._lock:
            subs = [s for s in self._subs if matches(s.pattern, t)]
        return [s.to_dict() for s in subs]

    def topology(self) -> list:
        """按 pattern 聚合，管理页直接用。"""
        with self._lock:
            subs = list(self._subs)
        groups = {}
        for s in subs:
            g = groups.setdefault(s.pattern, {"pattern": s.pattern, "subs": []})
            g["subs"].append(s.owner)
        out = list(groups.values())
        for g in out:
            g["count"] = len(g["subs"])
            g["subs"] = sorted(set(g["subs"]))
        out.sort(key=lambda x: x["pattern"])
        return out

    def stats(self) -> dict:
        with self._lock:
            n = len(self._subs)
        return {
            "subs": n,
            "published": self.published,
            "delivered": self.delivered,
            "dropped": self.dropped,
            "failed": self.failed,
            "queued": self._q.qsize(),
        }

    def __repr__(self):
        return f"<Bus {len(self._subs)} subs>"


# ---------------------------------------------------------------- ctx 门面


class BusAPI:
    """扩展看到的总线。订阅自动记账，卸载时由 registry 撤销。"""

    def __init__(self, ext, bus: Bus):
        self._ext = ext
        self._b = bus
        self._subs = {}

    def on(self, pattern, fn) -> str:
        sub = self._b.on(pattern, fn, self._ext.id)
        self._subs[sub.id] = sub
        self._ext.registry.add(
            "bus", f"on {sub.pattern}", lambda: self._b.off(sub)
        )
        return sub.id

    def off(self, sub_id) -> bool:
        sub = self._subs.pop(sub_id, None)
        if sub is None:
            return False
        return self._b.off(sub)

    def publish(self, topic, payload=None) -> int:
        """返回此刻匹配的订阅者数量。0 表示没人听——事件不会排队等谁上线。"""
        return self._b.publish(topic, payload, self._ext.id)

    def subscribers(self, topic) -> list:
        return self._b.subscribers(topic)

    def __repr__(self):
        return f"<BusAPI {self._ext.id} subs={len(self._subs)}>"


_bus = None


def init(log=None) -> Bus:
    global _bus
    if _bus is None:
        _bus = Bus(log)
        _bus.start()
    return _bus


def get() -> Bus:
    if _bus is None:
        raise RuntimeError("bus 尚未初始化，bootstrap.start() 必须先调用")
    return _bus


def optional():
    return _bus
