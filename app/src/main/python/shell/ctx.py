"""扩展在 setup(ctx) 里看到的对象。

B3 把能力面铺开：kv / fs / db / http / notify / task / port / route。
B4 加了通信三层：shared（有状态共享）/ bus（事件）/ service（调用）。
B5 把命名卷收进 ctx.vfs：一棵以 / 为根的目录树，根下的目录项就是各卷。
扩展统一用 ctx.vfs 访问文件；ctx.mount 只作为卷注册表留给管理面。

ctx.fs 不在这棵树里：它是每个扩展自己的私有数据目录，互不可见。

权限用「不声明就换成一个会抛异常的对象」的方式实现，而不是在每个方法里
判断。这样：
  - 未声明时，`ctx.http.get(...)` 抛 PermissionError，错误信息里带着
    「去 manifest.json 加 net」
  - 已声明时，跑的是真对象，没有任何一次多余的 if
  - 扩展可以 `hasattr` 之外的方式提前判断：`ctx.can("net")`

刻意不给的东西：Android API、其他扩展的内部状态、真实文件系统的任意路径。
ctx.data_dir 是扩展自己的数据目录（filesDir/extdata/<id>），与代码目录分离——
重新导入 zip 不会碰数据，导出扩展时也不会把数据带出去。

ctx.fs 是 data_dir/files（用户数据，要留着），ctx.cache 是 data_dir/cache
（可再生产物，主页「存储」里能一键清掉）。两者都是同一个 FS 类，只是根不同。
"""

from pathlib import Path

from . import bus as bus_mod
from . import mount as mount_mod
from . import platform as plat
from . import ports, sched
from . import service as service_mod
from . import store as store_mod
from . import vfs as vfs_mod
from .db import DB
from .fs import FS
from .httpclient import HttpClient
from .kv import KV
from .routes import RouteTable


class Denied:
    """未声明权限时的替身。任何用法都在调用点炸，且说明该加什么。"""

    def __init__(self, ext_id: str, perm: str):
        object.__setattr__(
            self,
            "_msg",
            f"扩展 {ext_id} 未声明 «{perm}» 权限。"
            f"在 manifest.json 的 permissions 数组里加上 \"{perm}\" 再重载。",
        )

    def __getattr__(self, name):
        raise PermissionError(object.__getattribute__(self, "_msg"))

    def __setattr__(self, name, value):
        raise PermissionError(object.__getattribute__(self, "_msg"))

    def __call__(self, *a, **kw):
        raise PermissionError(object.__getattribute__(self, "_msg"))

    def __repr__(self):
        return f"<Denied {object.__getattribute__(self, '_msg')}>"


class Notify:
    """ctx.notify("标题", "正文") 就能发。"""

    def __init__(self, ext_id: str):
        self._ext = ext_id
        self._p = plat.get()

    def __call__(self, title: str, body: str = "", tag: str = "") -> bool:
        return self.send(title, body, tag)

    def send(self, title: str, body: str = "", tag: str = "") -> bool:
        return self._p.notify(self._ext, str(title), str(body), str(tag or ""))

    def cancel(self, tag: str = "") -> None:
        self._p.cancel(self._ext, str(tag or ""))


class TaskAPI:
    """定时任务。返回 job id，可用 cancel(id) 或 cancel_all() 撤掉。

    每一次注册都在 registry 里留了撤销动作，所以扩展卸载时任务会自动清空，
    不需要在 teardown 里手动 cancel。
    """

    def __init__(self, ext):
        self._ext = ext
        self._s = sched.get()

    def every(self, interval, fn, name: str = "") -> str:
        job = self._s.every(self._ext.id, interval, fn, name)
        self._ext.registry.add("task", f"every {interval}", lambda: self._s.remove(job.id))
        return job.id

    def cron(self, expr: str, fn, name: str = "") -> str:
        job = self._s.cron(self._ext.id, expr, fn, name)
        self._ext.registry.add("task", f"cron {expr}", lambda: self._s.remove(job.id))
        return job.id

    def at(self, when, fn, name: str = "") -> str:
        job = self._s.at(self._ext.id, when, fn, name)
        self._ext.registry.add("task", f"at {when}", lambda: self._s.remove(job.id))
        return job.id

    def cancel(self, job_id: str) -> bool:
        return self._s.remove(job_id)

    def cancel_all(self) -> int:
        return self._s.remove_owner(self._ext.id)

    def list(self) -> list:
        return self._s.list(self._ext.id)


class MountAPI:
    """命名挂载卷。get(name) 返回一个和 FS 同构的卷对象。

    配置和 treeUri 都在内核手里，这里只暴露卷名；扩展拿到的 Volume 与
    ctx.fs 接口一致，但读的是用户授权的文件夹。
    """

    def __init__(self):
        self._m = mount_mod.get()

    def names(self) -> list:
        return self._m.names()

    def has(self, name) -> bool:
        return self._m.has(name)

    def get(self, name):
        return self._m.get(name)

    def list(self) -> list:
        return self._m.list()


class PortAPI:
    """31001–31999 区间内申请端口。停止时自动归还。"""

    def __init__(self, ext):
        self._ext = ext
        self._p = ports.get()

    def acquire(self, preferred: int = None) -> int:
        port = self._p.acquire(self._ext.id, preferred)
        self._ext.registry.add("port", str(port), lambda: self._p.release(port, self._ext.id))
        return port

    def release(self, port: int) -> bool:
        return self._p.release(port, self._ext.id)

    def list(self) -> list:
        return [x for x in self._p.list() if x["owner"] == self._ext.id]


class Ctx:

    def __init__(self, ext, kernel_version: str):
        self.id = ext.id
        self.kernel = kernel_version
        self.log = ext.log
        self.data_dir = str(ext.data_dir)
        self.platform = plat.get()

        manifest = ext.manifest or {}
        self.permissions = tuple(manifest.get("permissions") or [])
        perms = set(self.permissions)

        # ---- 内置：不需要声明 ----
        self.kv = KV(ext.data_dir, ext.log)
        self.fs = FS(Path(ext.data_dir) / "files")
        self.db = DB(ext.data_dir, ext.log)

        # 可再生的中间产物放这里（缩略图、转码结果、抓下来的临时页面）。
        # 和 files/ 的区别只有一个：主页「存储」里有一键清缓存，删了不该心疼。
        self.cache_dir = str(Path(ext.data_dir) / "cache")
        self.cache = FS(self.cache_dir)
        self.route = RouteTable(ext)
        self.device = dict(self.platform.device())

        # ---- 需声明 ----
        self.http = self._gate(perms, "net", lambda: HttpClient(ext.log))
        self.notify = self._gate(perms, "notify", lambda: Notify(ext.id))
        self.task = self._gate(perms, "task", lambda: TaskAPI(ext))
        self.port = self._gate(perms, "port", lambda: PortAPI(ext))
        self.mount = self._gate(perms, "storage", lambda: MountAPI())
        self.vfs = self._gate(perms, "storage", lambda: vfs_mod.get())

        # 通信三层。shared 有状态（跨扩展共享），bus 无状态，service 同步调用。
        self.shared = self._gate(
            perms, "shared", lambda: store_mod.StoreAPI(ext, store_mod.get())
        )
        self.bus = self._gate(
            perms, "bus", lambda: bus_mod.BusAPI(ext, bus_mod.get())
        )
        self.service = self._gate(
            perms, "service", lambda: service_mod.ServiceAPI(ext, service_mod.get())
        )

        self._ext = ext

    def use(self, name):
        """取别人的服务。等价于 ctx.service.use(name)，按 SPEC 的名字留一个短入口。"""
        return self.service.use(name)

    def list_services(self) -> list:
        """FR-4.6：现在有哪些服务、谁提供、有哪些方法。"""
        return self.service.list()

    def list_subscribers(self, topic) -> list:
        """FR-4.6：某个具体 topic 此刻会被谁收到。"""
        return self.bus.subscribers(topic)

    def _gate(self, perms: set, name: str, factory):
        if name in perms:
            return factory()
        return Denied(self.id, name)

    def can(self, perm: str) -> bool:
        """扩展自查某项权限有没有声明。"""
        return perm in self.permissions

    # ---- 生命周期 ----

    def close(self):
        """卸载时调用。registry 的撤销已经处理了 route/task/port，
        这里只关掉持有系统资源的东西（数据库连接、HTTP 连接池、SAF 流）。

        用 __dict__ 取而不是 getattr：未声明权限时 http 是一个 Denied，
        它的 __getattr__ 会抛 PermissionError——连 close 都走不完的扩展
        会卡在卸载中途。这里只关心「真的存在且能关」的对象。
        """
        for name in ("db", "http"):
            obj = self.__dict__.get(name)
            if obj is None or isinstance(obj, Denied):
                continue
            closer = getattr(obj, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        # 兜底关闭该扩展打开过的 SAF 流（未 close 的句柄不能泄漏到下一次加载）
        try:
            from . import mount as mount_mod
            mount_mod.close_streams()
        except Exception:
            pass

    def __repr__(self):
        return (
            f"<Ctx {self.id} kernel={self.kernel} perms={','.join(self.permissions) or '-'}>"
        )
