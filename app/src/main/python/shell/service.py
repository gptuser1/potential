"""跨扩展能力调用（Service）。

提供方注册一个对象，调用方拿到代理：
    ctx.service.provide("ledger", {"add": add, "total": total})
    ledger = ctx.use("ledger")
    ledger.add(10)

四个决定：

1. 同步调用，直接跑在调用方线程。这是「调用」不是「通知」，返回值必须立刻拿到。
2. 同名服务重复注册直接报错，不静默覆盖。谁提供什么必须唯一；否则调用方
   拿到的是谁全凭加载顺序，这种不确定性只会让排错变成猜。
3. 提供方未注册时抛 ServiceNotFound，错误里带服务名和当前可用清单。不做等待：
   等待会把 HTTP 线程挂住，而调用方通常能自己重试。
4. 代理不绑定对象，每次调用按名字现查。提供方重载后，调用方手里的代理
   继续有效——否则每次对方改代码，所有人都得重新 use 一遍。
"""

import threading
import traceback

NAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-._")


class ServiceNotFound(LookupError):
    """服务不存在或已下线。"""


class ServiceError(RuntimeError):
    """服务调用失败（提供方抛出、方法不存在、重名注册等）。"""


def check_name(name) -> str:
    n = str(name or "").strip()
    if not n or len(n) > 64:
        raise ServiceError(f"服务名不合法：{name!r}")
    if not set(n.lower()) <= NAME_OK or not n[0].isalpha():
        raise ServiceError(
            f"服务名只能用小写字母、数字、点、连字符、下划线，且以字母开头：{n!r}"
        )
    return n


def _public_callables(obj) -> list:
    if isinstance(obj, dict):
        return sorted(k for k, v in obj.items() if callable(v) and not k.startswith("_"))
    out = []
    for name in dir(obj):
        if name.startswith("_"):
            continue
        try:
            if callable(getattr(obj, name)):
                out.append(name)
        except Exception:
            continue
    return sorted(out)


class Services:

    def __init__(self, log=None):
        self._log = log
        self._entries = {}
        self._lock = threading.RLock()

    # ---- 注册 ----

    def provide(self, name, obj, owner: str) -> dict:
        n = check_name(name)
        if obj is None:
            raise ServiceError("服务对象不能是 None")

        methods = _public_callables(obj)
        if not callable(obj) and not methods:
            raise ServiceError(
                f"{n} 既不可调用，也没有任何公开方法；调用方拿到它没有意义"
            )

        with self._lock:
            old = self._entries.get(n)
            if old is not None:
                raise ServiceError(
                    f"服务 {n} 已由 {old['owner']} 提供，不能重复注册"
                )
            self._entries[n] = {
                "name": n,
                "obj": obj,
                "owner": owner,
                "methods": methods,
                "calls": 0,
                "errors": 0,
            }
        return {"name": n, "owner": owner, "methods": methods}

    def withdraw(self, name, owner: str) -> bool:
        n = check_name(name)
        with self._lock:
            e = self._entries.get(n)
            if e is None or e["owner"] != owner:
                return False
            del self._entries[n]
            return True

    def withdraw_owner(self, owner: str) -> int:
        with self._lock:
            names = [n for n, e in self._entries.items() if e["owner"] == owner]
            for n in names:
                del self._entries[n]
        return len(names)

    # ---- 调用 ----

    def get(self, name):
        n = check_name(name)
        with self._lock:
            e = self._entries.get(n)
        if e is None:
            raise ServiceNotFound(
                f"服务 {n!r} 未注册。当前可用："
                + (", ".join(sorted(self._entries)) or "（无）")
            )
        return e["obj"]

    def call(self, name, method, *args, **kwargs):
        n = check_name(name)
        with self._lock:
            e = self._entries.get(n)
            if e is None:
                avail = ", ".join(sorted(self._entries)) or "（无）"
                raise ServiceNotFound(f"服务 {n!r} 未注册。当前可用：{avail}")
            obj = e["obj"]
            e["calls"] += 1

        try:
            if method == "__call__":
                if not callable(obj):
                    raise ServiceError(f"服务 {n} 不是一个可调用对象")
                return obj(*args, **kwargs)

            if isinstance(obj, dict):
                fn = obj.get(method)
            else:
                fn = getattr(obj, method, None)

            if not callable(fn):
                raise ServiceError(
                    f"服务 {n} 没有方法 {method!r}；可用："
                    + (", ".join(_public_callables(obj)) or "（无）")
                )
            return fn(*args, **kwargs)
        except (ServiceError, ServiceNotFound):
            raise
        except Exception as exc:
            with self._lock:
                entry = self._entries.get(n)
                if entry is not None:
                    entry["errors"] += 1
            if self._log:
                self._log.error(
                    f"服务 {n}.{method} 调用失败\n" + traceback.format_exc()
                )
            raise ServiceError(f"{n}.{method} 抛出 {type(exc).__name__}: {exc}") from exc

    # ---- 查询 ----

    def methods(self, name) -> list:
        n = check_name(name)
        with self._lock:
            e = self._entries.get(n)
        return list(e["methods"]) if e else []

    def list(self) -> list:
        with self._lock:
            rows = [
                {
                    "name": e["name"],
                    "owner": e["owner"],
                    "methods": list(e["methods"]),
                    "calls": e["calls"],
                    "errors": e["errors"],
                }
                for e in self._entries.values()
            ]
        rows.sort(key=lambda x: x["name"])
        return rows

    def __repr__(self):
        return f"<Services {len(self._entries)}>"


class Handle:
    """调用方手里的代理。每次取方法都按名字现查，提供方重载后仍有效。"""

    def __init__(self, services: Services, name: str):
        object.__setattr__(self, "_svc", services)
        object.__setattr__(self, "_name", name)

    @property
    def name(self) -> str:
        return object.__getattribute__(self, "_name")

    def methods(self) -> list:
        return self._svc.methods(self._name)

    def __getattr__(self, method):
        if method.startswith("_"):
            raise AttributeError(method)
        svc = object.__getattribute__(self, "_svc")
        name = object.__getattribute__(self, "_name")

        def call(*args, **kwargs):
            return svc.call(name, method, *args, **kwargs)

        call.__name__ = method
        return call

    def __call__(self, *args, **kwargs):
        svc = object.__getattribute__(self, "_svc")
        name = object.__getattribute__(self, "_name")
        return svc.call(name, "__call__", *args, **kwargs)

    def __repr__(self):
        return f"<Service {object.__getattribute__(self, '_name')}>"


# ---------------------------------------------------------------- ctx 门面


class ServiceAPI:
    """ctx.service：注册用 provide，取用走 ctx.use(name)。"""

    def __init__(self, ext, services: Services):
        self._ext = ext
        self._s = services

    def provide(self, name, obj) -> dict:
        res = self._s.provide(name, obj, self._ext.id)
        self._ext.registry.add(
            "service", res["name"], lambda: self._s.withdraw(res["name"], self._ext.id)
        )
        return res

    def withdraw(self, name) -> bool:
        return self._s.withdraw(name, self._ext.id)

    def use(self, name) -> Handle:
        # 先确认存在，让错误在 use 处就暴露；后续调用仍会现查
        self._s.get(name)
        return Handle(self._s, name)

    def list(self) -> list:
        return self._s.list()

    def __repr__(self):
        return f"<ServiceAPI {self._ext.id}>"


_services = None


def init(log=None) -> Services:
    global _services
    if _services is None:
        _services = Services(log)
    return _services


def get() -> Services:
    if _services is None:
        raise RuntimeError("service 尚未初始化，bootstrap.start() 必须先调用")
    return _services


def optional():
    return _services
