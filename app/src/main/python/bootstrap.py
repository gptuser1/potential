import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from shell import (
    bus,
    desktop,
    loader,
    mount,
    pkgmgr,
    platform,
    ports,
    repo,
    sched,
    server,
    service,
    settings,
    store,
    watchdog,
)

_server = None
_port = 0
_lock = threading.Lock()

MAX_BODY = 40 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):

    protocol_version = "HTTP/1.1"
    server_version = "Shell"
    sys_version = ""

    def _dispatch(self, with_body=True):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0

        if n > MAX_BODY:
            self.send_response(413)
            self.send_header("Content-Length", "0")
            # 与其他响应同一口径：任何一层都不交给 WebView 缓存
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return

        body = b""
        if n > 0:
            try:
                body = self.rfile.read(n)
            except OSError:
                return

        path, _, query = self.path.partition("?")

        try:
            resp = server.dispatch(self.command, path, query, body, self.headers)
        except Exception:
            payload = traceback.format_exc().encode("utf-8")
            resp = server.Response(
                500, payload, "text/plain; charset=utf-8", server.NO_STORE
            )

        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.ctype)
            self.send_header("Content-Length", str(len(resp.body)))
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            if with_body and resp.body:
                self.wfile.write(resp.body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch(with_body=False)

    def do_POST(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def log_message(self, fmt, *args):
        # 访问日志一律不写 stderr，扩展自己的日志走 ExtLog
        pass


def start(plugins_dir: str = "", data_dir: str = "", preferred: int = 31000,
          tries: int = 10) -> int:
    """初始化内核并绑定 127.0.0.1，端口冲突时在 31000–31009 内顺延。

    plugins_dir 与 data_dir 由 Kotlin 侧传入真实路径：
      plugins_dir = getExternalFilesDir("plugins")
      data_dir    = filesDir
    """
    global _server, _port

    with _lock:
        if _server is not None:
            return _port

        kernel = loader.init(plugins_dir or ".", data_dir or ".")
        klog = kernel.log

        # 能力层的三个全局对象。都在这里初始化，不用各处 lazy get——
        # lazy get 会让「谁先调用谁决定日志去哪」这种偶然性进到运行时。
        platform.init(data_dir or ".", log=klog, force_sandbox=False)
        # 挂载卷的后端要等 platform 选完（真机 SAF / 沙箱本地目录）再注入。
        mount.init(data_dir or ".", io=platform.get().mount_io(), log=klog)
        # 运行时包：建目录骨架 + 恢复声明。原生库预加载和 sys.path 挂载在
        # _restore 之前做，让扩展 setup 里就能 import 已安装的包。
        pkgmgr.init(data_dir or ".", log=klog)
        _mount_runtime_site(klog)
        sched.init(klog)
        ports.init(klog)
        # 设置要先于看门狗：用户可配置的调用时限在 settings.json 里。
        # 看门狗仍要在扩展恢复之前就绪：restore 里慢 setup 之后的调用
        # 都该受同一个时限约束。
        settings.init(data_dir or ".", klog)
        watchdog.init(klog, timeout=settings.get()["watchdogTimeout"])

        # 桌面布局：用户拖出来的顺序，属于内核而不是任何扩展
        desktop.init(data_dir or ".", klog)
        # 远端仓库配置：只读本地配置，不在这里发网络请求
        repo.init(data_dir or ".", klog)

        # 通信三层的单例。store 落盘，bus 起派发线程，service 只是张表。
        store.init(Path(data_dir or ".") / "store.db", klog)
        bus.init(klog)
        service.init(klog)

        for p in range(preferred, preferred + tries):
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", p), _Handler)
            except OSError:
                continue

            srv.daemon_threads = True
            threading.Thread(
                target=srv.serve_forever, daemon=True, name="http"
            ).start()

            _server, _port = srv, p

            # 先让 HTTP 起来，再恢复上次运行的扩展。
            # 反过来的话，一个有慢 setup 的扩展会让首屏白等好几秒。
            threading.Thread(target=_restore, daemon=True, name="restore").start()
            return p

    raise RuntimeError(f"no free port in {preferred}..{preferred + tries}")


def _mount_runtime_site(klog):
    """把运行时安装的 site 挂进解释器，并预加载它的原生依赖。

    sys.path 用 append：stdlib / 内置 requests+pillow / app / plugins 都排在前面，
    运行时包只填缺口，不覆盖基线库。预加载用 RTLD_GLOBAL，让 numpy 这类
    DT_NEEDED 指向 libopenblas.so 的扩展能找到符号。
    """
    try:
        st = pkgmgr.status()
        site = st.get("site") if st.get("ok") else None
        if not site:
            return
        from pathlib import Path
        p = Path(site)
        if not p.is_dir():
            return
        if str(p) not in sys.path:
            sys.path.append(str(p))
        # 用 pkgmgr 的预加载逻辑（多轮按序，失败留痕）。
        import ctypes
        libs = sorted(p.glob("chaquopy/lib/*.so"))
        pending = list(libs)
        while pending:
            progressed = False
            for lib in pending[:]:
                try:
                    ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
                    pending.remove(lib)
                    progressed = True
                except OSError:
                    pass
            if not progressed:
                break
        klog.info(f"运行时包：site 已挂载（{len(libs)} 个 .so，{len(pending)} 个未加载）")
    except Exception:
        klog.error("运行时包 site 挂载失败\n" + traceback.format_exc())


def _restore():
    try:
        k = loader.kernel()
        n = k.restore()
        if n:
            k.log.info(f"已恢复 {n} 个上次运行的扩展")
    except Exception:
        traceback.print_exc()


def py_version() -> str:
    import platform

    return platform.python_version()


def kernel_info() -> str:
    k = loader.kernel()
    return (
        f"kernel={loader.KERNEL_VERSION} exts={len(k.exts)} "
        f"plugins={k.plugins_dir}"
    )
