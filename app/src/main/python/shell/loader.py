"""扩展的扫描、加载、卸载、重载。

三条不在代码里写但必须记住的规则：

1. sys.path 用 append 不用 insert。扩展模块名不该遮蔽标准库——
   有人在 plugins/ 里丢一个 json.py，insert 会让整个内核崩掉。
2. 重载前必须删 __pycache__。Python 的缓存校验用 mtime + size，
   同一秒内改两次同长度代码，会命中旧 pyc，表现为「改了没生效」。
3. 卸载要把 <id> 和 <id>.* 全部从 sys.modules 摘掉，只 reload 主模块
   不会重载子模块，是「改了还是旧的」的第二大来源。
"""

import importlib
import json
import os
import shutil
import sys
import threading
import types
import time
import traceback
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import coretrust
from . import manifest as mf
from . import sched as scheduler_mod
from . import settings
from .ctx import Ctx
from .logs import ExtLog
from .registry import Registry

# App 唯一版本号。真机由 bootstrap.start(version_name=...) 用 APK 的
# versionName（ci-build 注入）覆盖；这里的值只是沙箱/直接起内核时的回退。
KERNEL_VERSION = "0.8.0"

STATE_IDLE = "idle"
STATE_LOADING = "loading"
STATE_RUNNING = "running"
STATE_ERROR = "error"
STATE_INVALID = "invalid"
STATE_STOPPED = "stopped"


class Extension:

    def __init__(self, ext_id: str, path: Path, log: ExtLog, data_dir: Path = None):
        self.id = ext_id
        self.path = path
        self.log = log
        # 数据与代码分离：data_dir 在 filesDir/extdata/<id>，不在 plugins/<id> 里。
        # 这样重新导入 zip 不会碰数据，导出扩展也不会把数据带出去。
        self.data_dir = Path(data_dir) if data_dir else (path / "data")

        self.manifest = None
        self.manifest_mtime = 0.0

        self.state = STATE_IDLE
        self.error = None
        self.error_detail = None
        self.deps_state = None   # 最近一次依赖检查结果，供 payload 展示

        self.registry = Registry(ext_id)
        self.ctx = None
        self.module = None
        self.load_ms = 0.0
        self.loaded_at = 0.0

    @property
    def web_entry(self):
        return (self.manifest or {}).get("web")

    @property
    def icon_path(self):
        """图标文件，没有就 None。

        每次现算而不是缓存：换了图标只要重扫目录就能看到，
        多几次 stat 比多一个需要手动失效的缓存划算。
        """
        if not self.manifest:
            return None
        found = mf.icon_file(self.path, self.manifest)
        return found[0] if found else None

    def to_dict(self) -> dict:
        m = self.manifest or {}
        icon_path = self.icon_path
        icon_tag = ""
        if icon_path:
            parts = []
            for dark in (False, True):
                found = mf.icon_file(self.path, self.manifest or {}, dark=dark)
                if found:
                    try:
                        st = found[0].stat()
                        parts.append(f"{st.st_mtime_ns:x}-{st.st_size:x}")
                    except OSError:
                        pass
            icon_tag = "-".join(dict.fromkeys(parts))
        return {
            "id": self.id,
            "name": m.get("name", self.id),
            "version": m.get("version", ""),
            "entry": m.get("entry", ""),
            "type": m.get("type", "app"),
            "kernel": m.get("kernel", []),
            "settings": m.get("settings"),
            "web": m.get("web"),
            "theme": m.get("theme"),
            "icon": m.get("icon"),
            "color": m.get("color", "#4C8DFF"),
            "description": m.get("description", ""),
            "permissions": m.get("permissions", []),
            "deps": m.get("deps", []),
            "depsState": getattr(self, "deps_state", None),
            "desktop": m.get("desktop", {}),
            "shortcuts": m.get("shortcuts", []),
            "hasIcon": bool(icon_path),
            "iconTag": icon_tag,
            "state": self.state,
            "error": self.error,
            "errorDetail": self.error_detail,
            "loadMs": self.load_ms,
            "registrations": self.registry.summary(),
            "hasWeb": bool(m.get("web")),
        }

    def __repr__(self):
        return f"<Ext {self.id} {self.state}>"


class _RWLock:
    """读优先的读写锁：加载共享，扫描/卸载/重载独占。

    多个扩展的 import/setup 拿读锁并行跑；扫描或卸载拿写锁，等在途加载
    结束。写者重入、以及写者内部再触发加载（reload）都按线程 id 放行，
    否则 reload() 会自己把自己锁死。
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._readers = 0
        self._writer = False
        self._owner = None
        self._depth = 0
        self._waiting = 0

    @contextmanager
    def read(self):
        me = threading.get_ident()
        reentrant = False
        with self._cond:
            if self._writer and self._owner == me:
                # 写者内部再触发 load（reload）：已经独占，直接放行；
                # 不能在这里 yield，否则整个加载过程都攥着 Condition。
                reentrant = True
            else:
                while self._writer or self._waiting:
                    self._cond.wait()
                self._readers += 1
        try:
            yield
        finally:
            if not reentrant:
                with self._cond:
                    self._readers -= 1
                    if self._readers == 0:
                        self._cond.notify_all()

    @contextmanager
    def write(self):
        me = threading.get_ident()
        with self._cond:
            if self._writer and self._owner == me:
                self._depth += 1
            else:
                self._waiting += 1
                while self._writer or self._readers:
                    self._cond.wait()
                self._waiting -= 1
                self._writer = True
                self._owner = me
                self._depth = 1
        try:
            yield
        finally:
            with self._cond:
                self._depth -= 1
                if self._depth == 0:
                    self._writer = False
                    self._owner = None
                    self._cond.notify_all()


class Kernel:

    def __init__(self, plugins_dir, data_dir):
        self.plugins_dir = Path(plugins_dir)
        self.data_dir = Path(data_dir)
        self.logs_dir = self.data_dir / "logs"
        self.extdata = self.data_dir / "extdata"
        self.tmp_dir = self.data_dir / "tmp"
        self.backup_dir = self.plugins_dir / ".backup"
        self.state_path = self.data_dir / "state.json"

        self.exts = {}
        self.order = []
        self._lock = threading.RLock()
        self._rw = _RWLock()
        self._path_lock = threading.Lock()
        self._state_file_lock = threading.Lock()
        self._path_ready = False
        self._running = set()

        self.started_at = time.time()
        self.load_count = 0
        self.error_count = 0

        try:
            self.extdata.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        self._reset_tmp()

        # 内核自己的日志：调度器、端口审计、恢复流程都往这里写
        self.log = ExtLog(self.logs_dir / "_kernel.log", "_kernel")

    def _reset_tmp(self):
        """导入 zip 的解压目录。进程启动时清空：它只在一次导入内有意义，
        上一次崩溃留下的半截目录除了占地方没有别的用处。"""
        try:
            if self.tmp_dir.is_dir():
                shutil.rmtree(self.tmp_dir, ignore_errors=True)
            self.tmp_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    # ---- 路径 ----

    def _ensure_path(self):
        with self._path_lock:
            if self._path_ready:
                return
            p = str(self.plugins_dir)
            if p not in sys.path:
                sys.path.append(p)
            self._path_ready = True

    def _log_for(self, ext_id: str) -> ExtLog:
        return ExtLog(self.logs_dir / f"{ext_id}.log", ext_id)

    @staticmethod
    def _migrate_data(legacy_root: Path, target: Path):
        """把 0.2.x 的 plugins/<id>/data 搬到 extdata/<id>。

        只在目标不存在时整体搬。目标已存在说明已经搬过（或者用户建过），
        不做合并——合并只会带来「哪份是准的」这种说不清的问题。
        """
        legacy = legacy_root / "data"
        if not legacy.is_dir() or target.exists():
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(legacy), str(target))
        except (OSError, shutil.Error):
            pass

    # ---- 扫描 ----

    def scan(self) -> list:
        # 扫描会改 self.exts 并卸载失效扩展，必须等在途加载结束。
        with self._rw.write():
            return self._scan()

    def _scan(self) -> list:
        """重扫 plugins/。只做静态校验，不 import。"""
        with self._lock:
            try:
                self.plugins_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

            found = {}
            try:
                entries = sorted(self.plugins_dir.iterdir())
            except OSError:
                entries = []

            for d in entries:
                name = d.name
                if name.startswith(".") or not d.is_dir():
                    continue

                ext = self.exts.get(name)
                if ext is None:
                    data_home = self.extdata / name
                    self._migrate_data(d, data_home)
                    ext = Extension(name, d, self._log_for(name), data_home)

                changed = self._probe(ext)
                if changed and ext.state in (STATE_RUNNING, STATE_ERROR):
                    # 清单被改过，旧模块可能已经不匹配，先卸再加载
                    self._unload_locked(ext.id)
                    self._probe(ext)

                found[name] = ext

            for gone in [i for i in self.exts if i not in found]:
                self._unload_locked(gone)
                ext = self.exts[gone]
                if ext.state != STATE_INVALID:
                    ext.log.info("目录已移除，扩展下线")

            self.exts = found
            self.order = sorted(found)
            return list(self.order)

    def _probe(self, ext: Extension) -> bool:
        """静态校验，返回清单是否发生了变化。"""
        mf_path = ext.path / "manifest.json"
        try:
            mtime = mf_path.stat().st_mtime
        except OSError:
            mtime = 0.0

        changed = abs(mtime - ext.manifest_mtime) > 1e-6
        ext.manifest_mtime = mtime

        try:
            ext.manifest = mf.parse(ext.path)
            if ext.state == STATE_INVALID:
                ext.state = STATE_IDLE
                ext.error = None
                ext.error_detail = None
        except mf.ManifestError as e:
            ext.state = STATE_INVALID
            ext.error = e.message
            ext.error_detail = None
            ext.manifest = None
            ext.log.error(f"清单校验失败 [{e.code}] {e.message}")
        return changed

    # ---- 加载 ----

    def load(self, ext_id: str):
        # 读锁只挡「扫描 / 卸载 / 重载」，不挡其它扩展的加载：启动恢复时
        # 多个扩展的 import 与 setup 可以并行。全局 _lock 只保护状态切换。
        with self._rw.read():
            with self._lock:
                ext = self.exts.get(ext_id)
                if ext is None:
                    return None
                # 禁用是持久状态：被禁用的扩展不 import、不跑 setup，
                # 也不能因为一次页面访问就被惰性拉起来。
                if settings.ready() and not settings.is_ext_enabled(ext_id):
                    return ext
                if ext.state in (STATE_RUNNING, STATE_INVALID, STATE_LOADING, STATE_ERROR):
                    return ext
                if ext.manifest is None:
                    return ext

                # 内核级扩展授权门控：内置种子（.builtin）免确认；其余 core
                # 在版本或 kernel 能力变化后必须由用户重新确认授权。
                if not coretrust.is_trusted(self, ext):
                    ext.state = STATE_ERROR
                    ext.error = "需要确认内核级扩展授权"
                    ext.error_detail = (
                        "该扩展声明为内核级（core），需在管理页确认授权后才会加载"
                    )
                    return ext

                # 运行时库依赖门控：声明的库未装齐则不 import、不跑 setup。
                # 这是最后一道防线，防止绕过设置页直接调 /load 或页面访问触发惰性加载。
                from . import pkgmgr
                dep = pkgmgr.check_deps(ext.manifest.get("deps", []))
                if not dep["ok"]:
                    ext.state = STATE_ERROR
                    ext.error = "缺少运行时库：" + "、".join(
                        dep["missing"] + dep["unknown"]
                    )
                    ext.error_detail = "请在 设置 → 运行时包 安装后重试"
                    ext.deps_state = dep
                    return ext
                ext.deps_state = dep

                self._ensure_path()
                self.load_count += 1
                ext.state = STATE_LOADING
                ext.error = None
                ext.error_detail = None
                t0 = time.perf_counter()

                mod_name = f"{ext.id}.{ext.manifest['entry']}"

                self._purge_modules(ext.id)
                self._purge_pycache(ext.path)

            try:
                self._ensure_package(ext)
                mod = importlib.import_module(mod_name)
                setup = getattr(mod, "setup", None)
                if not callable(setup):
                    raise RuntimeError(
                        f"{mod_name} 里没有 setup(ctx) 函数——每个扩展都必须定义它"
                    )

                ext.ctx = Ctx(ext, KERNEL_VERSION)
                ext.module = mod
                ext.path.mkdir(parents=True, exist_ok=True)
                ext.data_dir.mkdir(parents=True, exist_ok=True)

                setup(ext.ctx)

                with self._lock:
                    ext.state = STATE_RUNNING
                    ext.loaded_at = time.time()
                    self._running.add(ext.id)
                    self._save_state()
                ext.log.info(
                    f"已加载 {ext.manifest['version']} · 注册 {ext.registry.count()} 项"
                )
            except (Exception, SystemExit) as e:
                tb = traceback.format_exc()
                # setup 可能半途失败：端口已 bind、线程已起，但后续抛异常。
                # 必须像 unload 一样给扩展一次收尾机会，否则残留的 socket/线程
                # 会占着资源；叠加 STATE_ERROR 曾被 load 守卫放行，下次加载会
                # 撞 EADDRINUSE，把真正的错误（如权限缺失）盖住。
                if ext.ctx is not None and ext.module is not None:
                    teardown = getattr(ext.module, "teardown", None)
                    if callable(teardown):
                        try:
                            teardown(ext.ctx)
                        except Exception:
                            ext.log.warn("teardown 抛出异常\n" + traceback.format_exc())
                self._rollback(ext)
                if ext.ctx is not None:
                    ext.ctx.close()
                # teardown 已收尾过，清掉引用避免下次 reload 时 unload 再调一次。
                self._purge_modules(ext.id)
                ext.ctx = None
                ext.module = None
                with self._lock:
                    ext.state = STATE_ERROR
                    ext.error = f"{type(e).__name__}: {e}"
                    ext.error_detail = tb
                    self.error_count += 1
                    self._save_state()
                ext.log.error(f"加载失败 {ext.error}\n{tb}")
            finally:
                ext.load_ms = round((time.perf_counter() - t0) * 1000, 1)
            return ext

    def ensure_loaded(self, ext_id: str):
        ext = self.exts.get(ext_id)
        if ext is None:
            return None
        # stopped 是看门狗/用户主动停的结果，不是「还没加载」。
        # 页面访问不能把它惰性拉起来，否则「不自动重启」只是句空话。
        if ext.state == STATE_STOPPED:
            return ext
        if ext.state == STATE_IDLE:
            return self.load(ext_id)
        return ext

    def stop_ext(self, ext_id: str, reason: str = "", detail: str = "") -> bool:
        # 停扩展属于破坏性操作：等正在加载的 setup 结束后再动。
        with self._rw.write():
            return self._stop_ext(ext_id, reason, detail)

    def _stop_ext(self, ext_id: str, reason: str = "", detail: str = "") -> bool:
        """把正在运行的扩展停掉并标记 stopped。看门狗超时与手动停止共用。

        与 unload 的区别只有一个：状态。unload 回到 idle（下次访问惰性加载），
        stop 回到 stopped（只认手动 load/reload/enable）。
        """
        with self._lock:
            ext = self.exts.get(ext_id)
            if ext is None:
                return False
            if ext.state in (STATE_STOPPED, STATE_IDLE, STATE_INVALID):
                return False

            self._unload_locked(ext_id)
            ext.state = STATE_STOPPED
            ext.error = reason or "已停止"
            ext.error_detail = detail or None
            self._save_state()
            ext.log.error(f"扩展已停止：{ext.error}")
            return True

    # ---- 卸载 ----

    def unload(self, ext_id: str) -> int:
        with self._rw.write():
            with self._lock:
                return self._unload_locked(ext_id)

    def _unload_locked(self, ext_id: str) -> int:
        ext = self.exts.get(ext_id)
        if ext is None:
            return 0

        # 先给扩展一次自己清理的机会：线程、临时文件、外部连接
        if ext.ctx is not None and ext.module is not None:
            teardown = getattr(ext.module, "teardown", None)
            if callable(teardown):
                try:
                    teardown(ext.ctx)
                except Exception:
                    ext.log.warn("teardown 抛出异常\n" + traceback.format_exc())

        n = self._rollback(ext)
        if ext.ctx is not None:
            ext.ctx.close()
        self._purge_modules(ext.id)

        # 故意保留 ext.module 的引用到清零为止，避免 GC 时序上出现半死对象
        ext.ctx = None
        ext.module = None
        ext.loaded_at = 0.0
        self._running.discard(ext_id)
        self._save_state()
        if ext.state != STATE_INVALID:
            ext.state = STATE_IDLE
        return n

    def _rollback(self, ext: Extension) -> int:
        n, errors = ext.registry.rollback()
        if errors:
            ext.log.warn(
                f"撤销 {n} 项时有 {len(errors)} 项失败：" + "; ".join(errors[:5])
            )
        return n

    def reload(self, ext_id: str):
        # 写锁重入，内部 unload/load 不会再等自己。
        with self._rw.write():
            self.unload(ext_id)
            return self.load(ext_id)

    # ---- 模块卫生 ----

    @staticmethod
    def _ensure_package(ext: Extension):
        """把扩展 id 钉成一个路径指向扩展目录的包。

        不能只靠 sys.path 里的 plugins 目录：那里是 append，排在 site-packages
        之后，扩展叫 counter、json、test 时会先命中同名的第三方或标准库模块，
        表现为「代码没错，import 进来的却是别人的东西」。用一个合成包占住
        sys.modules[<id>]，子模块按 __path__ 找，与全局搜索顺序无关。
        """
        init = ext.path / "__init__.py"
        if init.is_file():
            spec = importlib.util.spec_from_file_location(
                ext.id, str(init), submodule_search_locations=[str(ext.path)]
            )
            pkg = importlib.util.module_from_spec(spec)
            sys.modules[ext.id] = pkg
            try:
                spec.loader.exec_module(pkg)
            except BaseException:
                sys.modules.pop(ext.id, None)
                raise
            return

        pkg = types.ModuleType(ext.id)
        pkg.__path__ = [str(ext.path)]
        pkg.__package__ = ext.id
        sys.modules[ext.id] = pkg

    @staticmethod
    def _purge_modules(ext_id: str):
        prefix = ext_id + "."
        stale = [n for n in list(sys.modules) if n == ext_id or n.startswith(prefix)]
        for n in stale:
            sys.modules.pop(n, None)
        importlib.invalidate_caches()

    @staticmethod
    def _purge_pycache(root: Path):
        try:
            for cache in root.rglob("__pycache__"):
                shutil.rmtree(cache, ignore_errors=True)
        except OSError:
            pass

    # ---- 运行集合的持久化 ----
    #
    # 只记「哪些扩展上次在跑」，不记任务定义。任务写在 setup() 里，
    # 重新 load 就自然重建。这样代码里删掉的任务不会在表里复活。

    def _save_state(self):
        # 并行恢复时多个 load 会同时收尾，共用同一个 tmp 名会互相踩。
        with self._state_file_lock:
            try:
                tmp = self.state_path.with_name("state.json.tmp")
                payload = json.dumps(
                    {"lastRunning": sorted(self._running), "at": int(time.time())},
                    ensure_ascii=False,
                )
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, self.state_path)
            except OSError:
                pass

    def load_cores(self) -> int:
        """加载全部 type=core 的内核级扩展。

        在 app 扩展 restore 之前调用：core 提供的 service/facade 必须先就位，
        应用扩展的 setup 才能通过 ctx.use 消费。不受 lastRunning 限制——
        内核级扩展是系统组件，除全局禁用/单独禁用外默认随启动加载。
        """
        if settings.ready() and not settings.enabled():
            return 0
        n = 0
        for ext_id in list(self.order):
            ext = self.exts.get(ext_id)
            if not ext or not ext.manifest:
                continue
            if ext.manifest.get("type") != "core":
                continue
            if ext.state != STATE_IDLE:
                continue
            if settings.ready() and not settings.is_ext_enabled(ext_id):
                continue
            if self.load(ext_id) is not None:
                n += 1
        return n

    def restore(self) -> int:
        """重启后把上次在跑的扩展重新加载，定时任务随之恢复。

        setup 里的 import 与网络/文件准备是 I/O 密集型，用有界线程池并行
        恢复；内核的读锁允许不同扩展同时加载。失败的跳过——启动阶段一个
        坏扩展不能把整个内核卡住。全局禁用或单个禁用时不恢复：用户关掉
        的东西不该被一次重启打开。
        """
        if settings.ready() and not settings.enabled():
            return 0
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0

        ids = [i for i in (data.get("lastRunning") or []) if isinstance(i, str)]
        todo = []
        for ext_id in ids:
            ext = self.exts.get(ext_id)
            if ext is None or ext.state != STATE_IDLE:
                continue
            if settings.ready() and not settings.is_ext_enabled(ext_id):
                continue
            todo.append(ext_id)
        if not todo:
            return 0

        n = 0
        with ThreadPoolExecutor(
            max_workers=min(4, len(todo)), thread_name_prefix="restore"
        ) as pool:
            futures = [pool.submit(self.load, ext_id) for ext_id in todo]
            for fut in as_completed(futures):
                try:
                    if fut.result() is not None:
                        n += 1
                except Exception:
                    continue
        return n

    # ---- 查询 ----

    def running_ids(self) -> list:
        return sorted(self._running)

    def get(self, ext_id: str):
        return self.exts.get(ext_id)

    def list_exts(self) -> list:
        return [self.exts[i].to_dict() for i in self.order if i in self.exts]

    def stats(self) -> dict:
        running = sum(1 for e in self.exts.values() if e.state == STATE_RUNNING)
        failed = sum(1 for e in self.exts.values() if e.state == STATE_ERROR)
        invalid = sum(1 for e in self.exts.values() if e.state == STATE_INVALID)
        stopped = sum(1 for e in self.exts.values() if e.state == STATE_STOPPED)
        return {
            "total": len(self.exts),
            "running": running,
            "failed": failed,
            "invalid": invalid,
            "stopped": stopped,
            "loadCount": self.load_count,
            "errorCount": self.error_count,
            "pluginsDir": str(self.plugins_dir),
        }


_kernel = None


def kernel() -> Kernel:
    if _kernel is None:
        raise RuntimeError("kernel 尚未初始化，bootstrap.start() 必须先调用")
    return _kernel


def init(plugins_dir, data_dir) -> Kernel:
    global _kernel
    if _kernel is None:
        _kernel = Kernel(plugins_dir, data_dir)
        _kernel.scan()
    return _kernel
