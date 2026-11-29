"""路由表：路径参数、查询参数、请求体的统一接线。

扩展写的是普通 Python 函数，参数从请求里按名字取：

    ctx.route.get("/items/{id}", lambda id: db.query("...", (id,)))
    ctx.route.post("/items", lambda title, amount: add(title, amount))

    POST /ext/notes/api/items  {"title": "买菜", "amount": 32.5}
    → add("买菜", 32.5)

取名规则按优先级：路径参数 → 请求体字段 → 查询参数。
都不匹配且没有默认值，抛一个说清楚缺哪个参数的 TypeError，
而不是让 handler 里抛 NameError。

要拿完整请求（原始字节、headers）的函数，把参数命名为 request 或 req。
"""

import inspect
import re
import threading

_PARAM = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}|<([A-Za-z_][A-Za-z0-9_]*)>")


class Req:
    """请求对象。只在 handler 显式声明 request/req 参数时传入。"""

    __slots__ = ("params", "query", "body", "raw", "headers", "method", "path")

    def __init__(self, params, query, body, raw, headers, method, path):
        self.params = params
        self.query = query
        self.body = body
        self.raw = raw
        self.headers = headers
        self.method = method
        self.path = path

    def __repr__(self):
        return f"<Req {self.method} {self.path}>"


class Route:

    __slots__ = ("method", "path", "regex", "names", "handler")

    def __init__(self, method, path, handler):
        self.method = method
        self.path = path
        self.handler = handler
        self.names = []
        self.regex = self._compile(path)

    def _compile(self, path):
        out = ["^"]
        pos = 0
        for m in _PARAM.finditer(path):
            out.append(re.escape(path[pos:m.start()]))
            name = m.group(1) or m.group(2)
            self.names.append(name)
            out.append(f"(?P<{name}>[^/]+)")
            pos = m.end()
        out.append(re.escape(path[pos:]))
        out.append("/?$")
        return re.compile("".join(out))

    def match(self, path):
        m = self.regex.match(path)
        if not m:
            return None
        return {k: _unquote(v) for k, v in m.groupdict().items()}

    def __repr__(self):
        return f"<Route {self.method} {self.path}>"


def _unquote(s: str) -> str:
    from urllib.parse import unquote

    return unquote(s)


class RouteTable:

    def __init__(self, ext):
        self._ext = ext
        self.routes = []
        self._lock = threading.Lock()

    # ---- 注册 ----

    def _add(self, method: str, path: str, handler):
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError(f"路由路径必须以 / 开头，收到 {path!r}")
        if not callable(handler):
            raise TypeError(f"handler 必须可调用，收到 {type(handler).__name__}")

        route = Route(method.upper(), path, handler)
        with self._lock:
            self.routes.append(route)

        self._ext.registry.add(
            "route", f"{method.upper()} {path}", lambda: self._remove(route)
        )
        return handler

    def _remove(self, route):
        with self._lock:
            try:
                self.routes.remove(route)
            except ValueError:
                pass

    def get(self, path, handler):
        return self._add("GET", path, handler)

    def post(self, path, handler):
        return self._add("POST", path, handler)

    def put(self, path, handler):
        return self._add("PUT", path, handler)

    def delete(self, path, handler):
        return self._add("DELETE", path, handler)

    # ---- 匹配 ----

    def match(self, method: str, path: str):
        """返回 (handler, 路径参数) 或 (None, None)。"""
        with self._lock:
            routes = list(self.routes)
        for r in routes:
            if r.method != method:
                continue
            params = r.match(path)
            if params is not None:
                return r.handler, params
        return None, None

    def summary(self) -> list:
        with self._lock:
            return [f"{r.method} {r.path}" for r in self.routes]


def call(handler, params: dict, query: dict, body, raw: bytes, headers, method, path):
    """按参数名把请求数据喂给 handler。"""
    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return handler()

    kwargs = {}
    for name, p in sig.parameters.items():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue

        if name in ("request", "req"):
            kwargs[name] = Req(params, query, body, raw, headers, method, path)
        elif name in params:
            kwargs[name] = params[name]
        elif isinstance(body, dict) and name in body:
            kwargs[name] = body[name]
        elif name in query:
            kwargs[name] = query[name]
        elif p.default is not inspect.Parameter.empty:
            continue
        else:
            raise TypeError(
                f"handler 需要参数 «{name}»，但路径参数、请求体、查询串里都没有"
            )

    return handler(**kwargs)
