import json
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from shell import (
    backup,
    bus,
    desktop,
    kernel_api,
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
    storage,
    store,
    vfsbridge,
    watchdog,
)

_server = None
_port = 0
_lock = threading.Lock()

# 桌面启动器每次启动生成的一次性令牌。为空表示不校验（Android 只有 WebView 一个入口，
# 由壳自己保证边界）。非空时首次带 ?t= 访问会换一个 HttpOnly Cookie，之后的请求凭它。
_token = ""
_COOKIE = "potential_token"


def set_token(token: str) -> None:
    global _token
    _token = str(token or "")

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
        qs = parse_qs(query)
        via_query = bool(_token) and (qs.get("t") or [""])[0] == _token

        if not self._authorized(qs):
            payload = json.dumps(
                {"ok": False, "error": "无效的访问令牌，请使用启动器打印的地址"},
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(403)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            if with_body:
                self.wfile.write(payload)
            return

        try:
            resp = server.dispatch(self.command, path, query, body, self.headers)
        except Exception:
            payload = traceback.format_exc().encode("utf-8")
            resp = server.Response(
                500, payload, "text/plain; charset=utf-8", server.NO_STORE
            )

        if via_query:
            # 地址栏里的 t 只用于第一次访问，之后一律凭 Cookie，避免令牌留在历史记录里。
            resp.headers["Set-Cookie"] = (
                f"{_COOKIE}={_token}; Path=/; HttpOnly; SameSite=Strict"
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

    def _authorized(self, qs) -> bool:
        """令牌为空时不校验；否则认 Header、?t= 或首次访问换来的 Cookie。"""
        if not _token:
            return True
        if self.headers.get("X-Token") == _token:
            return True
        if (qs.get("t") or [""])[0] == _token:
            return True
        for part in (self.headers.get("Cookie") or "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == _COOKIE and value == _token:
                return True
        return False


def start(plugins_dir: str = "", data_dir: str = "", preferred: int = 31000,
          tries: int = 10, version_name: str = "", caps=None) -> int:
    """初始化内核并绑定 127.0.0.1，端口冲突时在 preferred..preferred+tries 内顺延。

    plugins_dir 与 data_dir 由宿主传入真实路径：
      Android: getExternalFilesDir("plugins") / filesDir
      桌面启动器: <数据目录>/plugins / <数据目录>
    version_name 是 App 的 versionName（ci-build 注入），是App唯一版本号；
    caps 是启动器声明的宿主能力，只对系统宿主生效。
    """
    global _server, _port

    with _lock:
        if _server is not None:
            return _port

        kernel = loader.init(plugins_dir or ".", data_dir or ".")
        # 内核能力 facade：core 扩展经 ctx.kernel.repo 安装 zip / 检查依赖。
        kernel_api.register("repo", repo.RepoFacade(kernel))
        # core 扩展经 ctx.kernel.backup 生成/恢复全量备份。
        kernel_api.register("backup", backup.BackupFacade(kernel))
        # core 扩展经 ctx.kernel.pkg / ctx.kernel.storage 提供管理面。
        kernel_api.register("pkg", pkgmgr.PkgFacade())
        kernel_api.register("storage", storage.StorageFacade(kernel))
        klog = kernel.log
        # 全 App 只有一个版本：ci-build 打进 APK 的 versionName。kotlin 读到后
        # 传进来，覆盖 loader 的沙箱默认值，让 /state、备份、ctx.kernel 全对齐。
        if version_name:
            loader.KERNEL_VERSION = version_name

        # 能力层的三个全局对象。都在这里初始化，不用各处 lazy get——
        # lazy get 会让「谁先调用谁决定日志去哪」这种偶然性进到运行时。
        platform.init(data_dir or ".", log=klog, force_system=bool(caps), caps=caps)
        # 挂载卷的后端要等宿主选完（SAF / 本地目录）再注入。
        mount.init(data_dir or ".", io=platform.get().mount_io(), log=klog)
        # 虚拟路径桥：让脚本里 open('/<卷名>/...') 落到 ctx.vfs，而不是真机上
        # 不存在的绝对路径（matplotlib savefig 等库都走内置 open）。必须在
        # 扩展 restore 之前装好；只拦已挂载卷的虚拟路径，其余原样透传。
        vfsbridge.install()
        # 运行时包：建目录骨架 + 恢复声明。原生库预加载和 sys.path 挂载在
        # _restore 之前做，让扩展 setup 里就能 import 已安装的包。
        pkgmgr.init(data_dir or ".", log=klog)
        _mount_runtime_site(klog)
        sched.init(klog, Path(data_dir or ".") / "tasks.json")
        ports.init(klog)
        # 设置要先于看门狗：用户可配置的调用时限在 settings.json 里。
        # 看门狗仍要在扩展恢复之前就绪：restore 里慢 setup 之后的调用
        # 都该受同一个时限约束。
        settings.init(data_dir or ".", klog)
        watchdog.init(klog, timeout=settings.get()["watchdogTimeout"])

        # 桌面布局：用户拖出来的顺序，属于内核而不是任何扩展
        desktop.init(data_dir or ".", klog)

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


def start_from_host(plugins_dir: str, data_dir: str, version_name: str) -> int:
    """宿主（Kotlin）入口：只传路径和 APK 版本，端口策略留在内核侧。"""
    return start(plugins_dir, data_dir, version_name=version_name)


def _mount_runtime_site(klog):
    """把运行时安装的 site 挂进解释器，并预加载它的原生依赖。

    sys.path 用 append：stdlib / 内置 requests+pillow / app / plugins 都排在前面，
    运行时包只填缺口，不覆盖基线库。预加载交给 pkgmgr.preload_native，
    与安装流程共用同一份匹配规则（含 .so.3 这类带版本后缀的库）。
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
        native = pkgmgr.preload_native(p)
        klog.info(
            f"运行时包：site 已挂载（{len(native['loaded'])} 个原生库已加载，"
            f"{len(native['failed'])} 个失败：{', '.join(native['failed']) or '无'}）"
        )
    except Exception:
        klog.error("运行时包 site 挂载失败\n" + traceback.format_exc())


def _restore():
    try:
        k = loader.kernel()
        # 内核级扩展先同步加载，保证应用扩展的 setup 里能消费它们的 service。
        nc = k.load_cores()
        if nc:
            k.log.info(f"已加载 {nc} 个内核级扩展")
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
