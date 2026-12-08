"""定时任务：interval / cron / at。

一个进程内调度器，所有扩展共用。不为每个扩展起线程池——10 个扩展各起 4 个
线程就是 40 个，而它们绝大多数时候什么也不干。

三条设计：

1. **任务定义不持久化，调度状态持久化。** 任务仍写在扩展的 setup() 里，
   重启后重新 load 扩展重建；落盘的只有按「owner+kind+spec+name」匹配的
   下次触发时间与运行统计。这样周期任务跨重启保持相位、历史计数不丢，
   又不会让代码里删掉的任务复活——没有注册就没有 job。
2. **错过的不补跑。** 手机休眠两小时后醒来，不该把两小时的每分钟任务
   一次性全执行。落后超过 60 秒就跳到下一个周期。
3. **任务在新线程执行。** 一个跑 30 秒的抓取任务不能拖住其他所有定时任务。

cron 是五字段子集：分 时 日 月 周。支持 `*` `*/n` `a,b` `a-b` `a-b/n`。
日和周的语义是 AND 而不是标准 cron 的 OR——标准行为反直觉，自用场景
写「每月 1 号」比写「每月 1 号且周一」常见得多。
"""

import json
import os
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from . import watchdog

MAX_WORKERS = 4
TICK = 0.5
LATE_LIMIT = 60.0  # 落后超过这么多秒就跳过本次
KEEP_DAYS = 30     # 落盘记录保留期：太久没再注册的任务直接丢弃

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value) -> float:
    """'30s' / '5m' / '2h' / '1d' / 90 → 秒。"""
    if isinstance(value, (int, float)):
        if value <= 0:
            raise ValueError("间隔必须大于 0")
        return float(value)

    s = str(value).strip().lower()
    if not s:
        raise ValueError("间隔不能为空")

    unit = s[-1]
    if unit in _UNITS:
        num, mul = s[:-1], _UNITS[unit]
    else:
        num, mul = s, 1

    try:
        n = float(num)
    except ValueError:
        raise ValueError(f"看不懂的间隔：{value!r}（用 30s / 5m / 2h / 1d）") from None
    if n <= 0:
        raise ValueError("间隔必须大于 0")
    return n * mul


# ---------------------------------------------------------------- cron

_CRON_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]


class Cron:

    __slots__ = ("raw", "minute", "hour", "day", "month", "weekday")

    def __init__(self, expr: str):
        self.raw = expr
        parts = str(expr).split()
        if len(parts) != 5:
            raise ValueError(
                f"cron 需要 5 个字段（分 时 日 月 周），收到 {len(parts)} 个：{expr!r}"
            )
        self.minute = _parse_field(parts[0], *_CRON_RANGES[0])
        self.hour = _parse_field(parts[1], *_CRON_RANGES[1])
        self.day = _parse_field(parts[2], *_CRON_RANGES[2])
        self.month = _parse_field(parts[3], *_CRON_RANGES[3])
        self.weekday = _parse_field(parts[4], *_CRON_RANGES[4], wrap=7)

    def match(self, dt: datetime) -> bool:
        return (
            dt.minute in self.minute
            and dt.hour in self.hour
            and dt.day in self.day
            and dt.month in self.month
            and _dow(dt) in self.weekday
        )

    def next_after(self, dt: datetime):
        """找 dt 之后（严格大于，按分钟）第一个匹配时刻，最多看 400 天。"""
        t = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(400):
            if (
                t.month in self.month
                and t.day in self.day
                and _dow(t) in self.weekday
            ):
                hours = sorted(self.hour)
                minutes = sorted(self.minute)
                for h in hours:
                    if h < t.hour:
                        continue
                    for m in minutes:
                        if h == t.hour and m < t.minute:
                            continue
                        return t.replace(hour=h, minute=m)
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
        return None

    def __repr__(self):
        return f"<Cron {self.raw}>"


def _dow(dt: datetime) -> int:
    """cron 的周日是 0，Python 的周一是 0。"""
    return (dt.weekday() + 1) % 7


def _parse_field(text: str, lo: int, hi: int, wrap: int = 0) -> set:
    out = set()
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        step = 1
        if "/" in chunk:
            chunk, _, s = chunk.partition("/")
            step = int(s)
            if step <= 0:
                raise ValueError(f"步长必须大于 0：{text!r}")

        if chunk == "*":
            start, end = lo, hi
        elif "-" in chunk:
            a, _, b = chunk.partition("-")
            start, end = int(a), int(b)
        else:
            start = end = int(chunk)

        if start > end:
            raise ValueError(f"范围起点大于终点：{chunk!r}")
        if start < lo or end > hi:
            raise ValueError(f"取值超出 {lo}-{hi}：{chunk!r}")

        out.update(range(start, end + 1, step))

    if not out:
        raise ValueError(f"空字段：{text!r}")

    if wrap:
        # 7 也当周日
        if wrap in out:
            out.discard(wrap)
            out.add(0)
    return out


# ---------------------------------------------------------------- job


class Job:

    __slots__ = (
        "id", "owner", "kind", "spec", "fn", "name",
        "next_at", "last_at", "runs", "errors", "last_error", "alive",
    )

    def __init__(self, job_id, owner, kind, spec, fn, next_at, name=""):
        self.id = job_id
        self.owner = owner
        self.kind = kind          # interval / cron / at
        self.spec = spec          # 原始表达式或秒数
        self.fn = fn
        self.name = name
        self.next_at = next_at
        self.last_at = 0.0
        self.runs = 0
        self.errors = 0
        self.last_error = ""
        self.alive = True

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "owner": self.owner,
            "kind": self.kind,
            "spec": Scheduler._spec_text(self.kind, self.spec),
            "name": self.name,
            "nextAt": int(self.next_at),
            "lastAt": int(self.last_at),
            "runs": self.runs,
            "errors": self.errors,
            "lastError": self.last_error,
        }


# ---------------------------------------------------------------- 调度器


class Scheduler:

    def __init__(self, log=None, path=None):
        self._log = log
        self._jobs = {}
        self._seq = 0
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="job")
        self._path = Path(path) if path else None
        # 还没被 setup() 重新注册的旧记录。匹配到的会被 pop 出来挂到 Job 上，
        # 剩下的继续留在文件里，避免「先加载的扩展把后加载扩展的记录冲掉」。
        self._saved = self._load_records()

    # ---- 持久化 ----

    @staticmethod
    def _spec_text(kind, spec) -> str:
        # Cron 对象没有 __str__，直接 str() 会变成带内存地址的 repr，
        # 既无法跨进程匹配，也会把 /api/tasks 的输出弄脏。
        return str(getattr(spec, "raw", spec)) if kind == "cron" else str(spec)

    @classmethod
    def _key(cls, owner, kind, spec, name) -> str:
        return "\x1f".join((owner, kind, cls._spec_text(kind, spec), name or ""))

    def _load_records(self) -> dict:
        if self._path is None:
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        now = time.time()
        kept = {}
        for rec in raw.get("jobs") or []:
            try:
                key = self._key(
                    str(rec["owner"]), str(rec["kind"]),
                    str(rec["spec"]), str(rec.get("name") or ""),
                )
                next_at = float(rec.get("nextAt") or 0)
                last_at = float(rec.get("lastAt") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            if max(next_at, last_at) < now - KEEP_DAYS * 86400:
                continue
            kept[key] = rec
        return kept

    def _snapshot(self) -> list:
        """当前 job + 尚未重新注册的旧记录，合并成一份可落盘列表。"""
        with self._lock:
            rows = [j.to_dict() for j in self._jobs.values()]
            keys = {self._key(r["owner"], r["kind"], r["spec"], r.get("name"))
                    for r in rows}
            rows.extend(
                rec for key, rec in self._saved.items() if key not in keys
            )
        return rows

    def _persist(self):
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_name(self._path.name + ".tmp")
            data = {"version": 1, "savedAt": int(time.time()),
                    "jobs": self._snapshot()}
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp, self._path)
        except OSError:
            # 落盘失败不能影响调度本身：内存里的任务照常跑。
            if self._log:
                self._log.warn("任务状态写入失败\n" + traceback.format_exc())

    def attach(self, path):
        """内核启动晚于 init() 时补上落盘路径（测试里通常不调用）。"""
        with self._lock:
            if self._path is None and path:
                self._path = Path(path)
                self._saved.update(self._load_records())

    # ---- 生命周期 ----

    def start(self):
        with self._lock:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="sched")
            self._thread.start()
            if self._log:
                self._log.info("调度器已启动")

    def stop(self):
        # 先落盘当前状态，再清内存：下一次启动靠它恢复相位与统计。
        self._persist()
        self._stop.set()
        with self._lock:
            self._jobs.clear()
        try:
            self._pool.shutdown(wait=False)
        except Exception:
            pass

    # ---- 注册 ----

    def every(self, owner: str, interval, fn, name: str = "") -> Job:
        seconds = parse_duration(interval)
        return self._add(owner, "interval", seconds, fn, time.time() + seconds, name)

    def cron(self, owner: str, expr: str, fn, name: str = "") -> Job:
        spec = Cron(expr)
        nxt = spec.next_after(datetime.now())
        if nxt is None:
            raise ValueError(f"cron 永远不触发：{expr!r}")
        return self._add(owner, "cron", spec, fn, nxt.timestamp(), name)

    def at(self, owner: str, when, fn, name: str = "") -> Job:
        if isinstance(when, datetime):
            ts = when.timestamp()
            if ts <= time.time():
                raise ValueError(f"时间已过：{when}")
            return self._add(owner, "at", when, fn, ts, name)

        s = str(when).strip()
        if ":" in s and len(s) <= 8:
            parts = s.split(":")
            hh, mm = int(parts[0]), int(parts[1])
            ss = int(parts[2]) if len(parts) > 2 else 0
            if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
                raise ValueError(f"时间不合法：{when!r}")
            now = datetime.now()
            target = now.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            return self._add(owner, "at", s, fn, target.timestamp(), name)

        raise ValueError(f"看不懂的时间：{when!r}（用 'HH:MM' 或 datetime）")

    def _add(self, owner, kind, spec, fn, next_at, name) -> Job:
        if not callable(fn):
            raise TypeError("任务回调必须可调用")
        key = self._key(owner, kind, spec, name)
        with self._lock:
            rec = self._saved.pop(key, None)
            self._seq += 1
            job = Job(f"{owner}#{self._seq}", owner, kind, spec, fn, next_at, name)
            if rec:
                # 只恢复还没到期的触发点；已经过期的按新周期起算，
                # 避免关机/休眠后一次性补跑一堆。at 任务过期就丢弃，
                # 是否重新排期交给扩展自己决定。
                saved_next = float(rec.get("nextAt") or 0)
                if saved_next > time.time():
                    job.next_at = saved_next
                job.last_at = float(rec.get("lastAt") or 0)
                job.runs = int(rec.get("runs") or 0)
                job.errors = int(rec.get("errors") or 0)
                job.last_error = str(rec.get("lastError") or "")
            self._jobs[job.id] = job
        self._persist()
        return job

    def remove(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if job:
                job.alive = False
                self._saved.pop(self._key(job.owner, job.kind, job.spec, job.name), None)
        self._persist()
        return job is not None

    def remove_owner(self, owner: str) -> int:
        with self._lock:
            gone = [j for j in self._jobs.values() if j.owner == owner]
            for j in gone:
                self._jobs.pop(j.id, None)
                j.alive = False
                self._saved.pop(self._key(j.owner, j.kind, j.spec, j.name), None)
        if gone:
            self._persist()
        return len(gone)

    def list(self, owner: str = None) -> list:
        with self._lock:
            jobs = list(self._jobs.values())
        if owner:
            jobs = [j for j in jobs if j.owner == owner]
        return [j.to_dict() for j in jobs]

    def count(self) -> int:
        with self._lock:
            return len(self._jobs)

    # ---- 主循环 ----

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                if self._log:
                    self._log.error("调度器异常\n" + traceback.format_exc())
            self._stop.wait(TICK)

    def _tick(self):
        now = time.time()
        due = []
        changed = False
        with self._lock:
            for job in list(self._jobs.values()):
                if job.next_at > now:
                    continue
                late = now - job.next_at
                if late > LATE_LIMIT and job.kind != "at":
                    # 休眠/卡顿导致的积压：跳到下一个周期，不补跑
                    self._reschedule(job, now)
                    changed = True
                    continue
                due.append(job)

        for job in due:
            self._fire(job)
        if due or changed:
            self._persist()

    def _fire(self, job: Job):
        job.runs += 1
        job.last_at = time.time()

        if job.kind == "at":
            job.alive = False
            with self._lock:
                self._jobs.pop(job.id, None)

        try:
            self._pool.submit(self._run, job)
        except RuntimeError:
            job.alive = False
            return

        if job.kind != "at":
            self._reschedule(job, time.time())

    def _reschedule(self, job: Job, now: float):
        if job.kind == "interval":
            job.next_at = now + job.spec
        elif job.kind == "cron":
            nxt = job.spec.next_after(datetime.fromtimestamp(now))
            job.next_at = nxt.timestamp() if nxt else now + 86400

    def _run(self, job: Job):
        try:
            # 定时任务在固定 4 个线程的池里跑，一个死循环会永久占住一格；
            # 看门狗超时后注入 CallTimeout，池线程回收，扩展被标记 stopped。
            watchdog.call(
                job.owner, job.fn, what=f"task {job.name or job.id}"
            )
        except watchdog.CallTimeout:
            job.errors += 1
            job.last_error = "调用超时"
            if self._log:
                self._log.error(
                    f"任务 {job.name or job.id} 超过 "
                    f"{watchdog.get().default_timeout:g}s，已被看门狗中断"
                )
        except BaseException as e:
            job.errors += 1
            job.last_error = f"{type(e).__name__}: {e}"
            if self._log:
                self._log.error(
                    f"任务 {job.name or job.id} 执行失败\n" + traceback.format_exc()
                )

    def __repr__(self):
        return f"<Scheduler {self.count()} jobs>"


_scheduler = None


def init(log=None, path=None) -> Scheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = Scheduler(log, path)
        _scheduler.start()
    elif path is not None:
        _scheduler.attach(path)
    return _scheduler


def get() -> Scheduler:
    return init()
