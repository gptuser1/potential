"""稳定性：看门狗、缓存口径、no-store，以及 Kotlin 侧的静态接线。

跑法：
    python3 tests/runtime/test_watchdog.py
    SRC=/解包目录 python3 tests/runtime/test_watchdog.py

看门狗真正能验证的是「Python 侧能否中断并摘掉扩展」；启动图、进程重启、
WebView 缓存清理依赖 Android 运行时，这里用源码静态断言守住接线，
真机动作见 docs/STATUS.md 的真机待验清单。
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    bus,
    desktop,
    loader,
    sched,
    server,
    service,
    settings,
    storage,
    store as store_mod,
    watchdog,
)

FAILS = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  ok   {name}")
    else:
        FAILS.append(f"{name} {extra}")
        print(f"  FAIL {name} {extra}")


def eq(name, a, b):
    check(name, a == b, f"({a!r} != {b!r})")


def wait_for(fn, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


root = Path(tempfile.mkdtemp(prefix="b7-"))
plugins = root / "plugins"
data = root / "files"
plugins.mkdir()
data.mkdir(parents=True)


def make_ext(ext_id, code="def setup(ctx):\n    pass\n", perms=None, web=""):
    d = plugins / ext_id
    d.mkdir(parents=True)
    manifest = {
        "id": ext_id,
        "name": ext_id,
        "version": "1.0.0",
        "entry": "main",
        "permissions": perms or [],
    }
    if web:
        manifest["web"] = "web/index.html"
    (d / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (d / "main.py").write_text(code, encoding="utf-8")
    if web:
        (d / "web").mkdir()
        (d / "web" / "index.html").write_text(web, encoding="utf-8")
    return d


SPIN = "def spin():\n    while True:\n        pass\n"

make_ext(
    "ok",
    "def setup(ctx):\n"
    "    ctx.route.get('/ping', lambda: {'ok': True, 'from': 'ok'})\n",
    web="<h1>hello-b7</h1>",
)
make_ext("spin", SPIN + "def setup(ctx):\n    ctx.route.get('/spin', spin)\n")
make_ext(
    "subspin",
    SPIN
    + "def setup(ctx):\n"
    "    ctx.bus.on('demo.spin', lambda payload: spin())\n",
    perms=["bus"],
)
make_ext(
    "oksub",
    "SEEN = []\n"
    "def setup(ctx):\n"
    "    ctx.bus.on('ok.demo', lambda payload: SEEN.append(payload))\n",
    perms=["bus"],
)
make_ext(
    "tasker",
    SPIN + "def setup(ctx):\n    ctx.task.every(0.2, spin)\n",
    perms=["task"],
)
make_ext("idle")

settings.init(data)
desktop.init(data)
store_mod.init(data / "store.db")
service.init()
bus.init()
sched.init()
k = loader.init(plugins, data)
watchdog.init(timeout=0.3)
k.load("ok")


def call(method, path, payload=None, raw=None, headers=None):
    body = raw
    if body is None and payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    path, _, query = path.partition("?")
    return server.dispatch(method, path, query, body or b"", headers or {})


def jcall(method, path, payload=None):
    r = call(method, path, payload)
    try:
        return r.status, json.loads(r.body.decode("utf-8"))
    except ValueError:
        return r.status, {"_text": r.body.decode("utf-8", "replace")}


def textcall(method, path):
    r = call(method, path)
    return r.status, r.body.decode("utf-8", "replace")


# ---------------------------------------------------------------- HTTP 看门狗

print("\n[1] 看门狗：HTTP 单次调用超时 → 504 → stopped")

status, d = jcall("GET", "/ext/spin/api/spin")
eq("死循环调用返回 504", status, 504)
eq("响应标记 timeout", d.get("timeout"), True)
eq("响应 state=stopped", d.get("state"), "stopped")
check("扩展被标记 stopped", wait_for(lambda: k.get("spin").state == "stopped"))
check("停止原因写进 error", "超时" in (k.get("spin").error or ""), k.get("spin").error)
check("调用栈写进 errorDetail", bool(k.get("spin").error_detail))

eq("ensure_loaded 不会拉起 stopped", k.ensure_loaded("spin").state, "stopped")
eq("stop_ext 对未加载扩展无效", k.stop_ext("idle"), False)

status, html = textcall("GET", "/ext/spin/")
eq("stopped 扩展页面 503", status, 503)
check("页面说明已停止", "扩展已停止" in html, html[:120])
check("页面提供重新加载", "重新加载" in html)

k.state_path.write_text(
    json.dumps({"lastRunning": ["spin", "ok"]}), encoding="utf-8"
)
eq("restore 跳过 stopped", k.restore(), 0)
eq("restore 后仍是 stopped", k.get("spin").state, "stopped")

status, d = jcall("POST", "/api/exts/spin/reload")
eq("手动重载 200", status, 200)
eq("手动重载后 running", d["ext"]["state"], "running")

status, d = jcall("GET", "/ext/ok/api/ping")
eq("正常扩展不受影响", status, 200)
eq("正常扩展返回内容", d.get("from"), "ok")

status, d = jcall("GET", "/api/watchdog-missing")
eq("未知 API 仍是 404", status, 404)

# ---------------------------------------------------------------- 总线

print("\n[2] 看门狗：总线订阅者超时，派发线程存活")

k.load("oksub")
k.load("subspin")
eq("demo.spin 有 1 个订阅者", len(bus.get().subscribers("demo.spin")), 1)

n = bus.get().publish("demo.spin", {"x": 1}, "tester")
eq("发布命中 1 个订阅者", n, 1)
check("订阅者超时后扩展被停止", wait_for(lambda: k.get("subspin").state == "stopped"))
check("总线派发线程仍活着", bus.get()._thread.is_alive())
eq("超时订阅已被撤销", len(bus.get().subscribers("demo.spin")), 0)

bus.get().publish("ok.demo", 42, "tester")
ok_mod = sys.modules.get("oksub.main")
check("其他订阅者仍能收到事件", wait_for(lambda: ok_mod is not None and ok_mod.SEEN == [42]))
eq("另一订阅者扩展仍在运行", k.get("oksub").state, "running")
check("bus failed 计数增加", bus.get().stats()["failed"] >= 1)

# ---------------------------------------------------------------- 定时任务

print("\n[3] 看门狗：定时任务超时，调度线程存活")

k.load("tasker")
check("任务超时后扩展被停止", wait_for(lambda: k.get("tasker").state == "stopped"))
check("调度线程仍活着", sched.get()._thread.is_alive())

# ---------------------------------------------------------------- 缓存头

print("\n[4] 禁用缓存：所有响应都带 no-store")

cases = [
    ("首页", "GET", "/"),
    ("状态 API", "GET", "/api/state"),
    ("拓扑 API", "GET", "/api/topology"),
    ("扩展列表", "GET", "/api/exts"),
    ("扩展页面", "GET", "/ext/ok/"),
    ("扩展 API", "GET", "/ext/ok/api/ping"),
    ("扩展图标 404", "GET", "/ext/ok/icon"),
    ("不存在的扩展", "GET", "/ext/nope"),
    ("stopped 页", "GET", "/ext/spin/"),
    ("管理动作", "POST", "/api/exts/ok/load"),
]
for name, method, path in cases:
    r = call(method, path)
    cc = (r.headers.get("Cache-Control") or "").lower()
    check(f"{name} 无缓存", "no-store" in cc, f"{r.status} {r.headers}")

check(
    "没有 ETag / Last-Modified",
    all(
        call(m, p).headers.get("ETag") is None
        and call(m, p).headers.get("Last-Modified") is None
        for _n, m, p in cases
    ),
)

# ---------------------------------------------------------------- 体积口径

print("\n[5] WebView 缓存体积：统计、200 MB 阈值、总量口径")

wv_cache = root / "app_webview" / "Default" / "Cache"
wv_cache.mkdir(parents=True)
(wv_cache / "blob").write_bytes(b"x" * 1234)

ov = storage.overview(k)
eq("webview 体积", ov["webview"]["bytes"], 1234)
eq("parts.webview 与顶层一致", ov["parts"]["webview"], 1234)
eq("parts 合计 = total", sum(ov["parts"].values()), ov["total"])
check("未超 200 MB 不告警", ov["webview"]["over200MB"] is False)
check("webview 路径指向 app_webview", ov["webview"]["path"].endswith("app_webview"))

big = wv_cache / "big.bin"
with open(big, "wb") as f:
    f.truncate(201 * 1024 * 1024)
ov = storage.overview(k)
check("超过 200 MB 告警", ov["webview"]["over200MB"] is True)
big.unlink()

d = storage.overview(k)
eq("overview 返回 webview", d["webview"]["bytes"], 1234)
eq("overview parts 含 webview", d["parts"]["webview"], 1234)

# ---------------------------------------------------------------- 页面

print("\n[6] 页面：重启入口、缓存入口、停止态文案")

status, html = textcall("GET", "/")
eq("首页 200", status, 200)
check("有重启运行时入口", "重启运行时" in html)
check("有 stopped 文案", "已停止" in html)
check("页面走内核重启接口", "/api/host/restart_kernel" in html)
check("页面走内核清缓存接口", "/api/host/clear_web_cache" in html)
check("页面从宿主能力清单取开关", "window.__hostCaps && window.__hostCaps[name]" in html)

# ---------------------------------------------------------------- Kotlin 接线

print("\n[7] Kotlin 接线：进程重启 / 缓存清理 / 启动图 / 启动日志")

kt = (ROOT / "app/src/main/java/com/potential/shell/MainActivity.kt").read_text(encoding="utf-8")
app = (ROOT / "app/src/main/java/com/potential/shell/ShellApp.kt").read_text(encoding="utf-8")
boot = (SRC / "bootstrap.py").read_text(encoding="utf-8")

check("WebView 走 LOAD_NO_CACHE", "LOAD_NO_CACHE" in kt)
host_kt = (ROOT / "app/src/main/java/com/potential/shell/HostBridge.kt").read_text(encoding="utf-8")
check("原子桥暴露 restartKernel", "fun restartKernel()" in host_kt)
check("重启走进程重建", "makeRestartActivityTask" in kt and "exit(0)" in kt)
check("原子桥暴露 clearWebCache", "fun clearWebCache()" in host_kt)
check(
    "清缓存覆盖 Cookie / Storage / WebViewDatabase",
    all(x in kt for x in ("CookieManager", "WebStorage", "WebViewDatabase")),
)
check("清理 app_webview 目录", '"app_webview"' in kt)
check("原生启动图", "buildSplash" in kt and "hideSplash" in kt)
check("记录 WebView 版本", "getCurrentWebViewPackage" in kt)
check("记录冷启动耗时", "startup ${ms}ms" in kt)
check("Python 在 Application 预热", "PyRuntime.startAsync" in app)
check("看门狗在 bootstrap 初始化", "watchdog.init" in boot)
check(
    "先起 HTTP 再恢复扩展",
    boot.index("threading.Thread(target=_restore") > boot.index("_server, _port = srv, p"),
)

# ---------------------------------------------------------------- 统计

print("\n[8] 看门狗统计")

st = watchdog.stats()
check("记录到至少 3 次超时", st["timeouts"] >= 3, st)
check("至少注入 3 次", st["injected"] >= 3, st)
eq("没有遗留活跃登记", st["active"], 0)
eq("默认时限是测试值", st["timeout"], 0.3)

status, d = jcall("GET", "/api/state")
check("/api/state 暴露看门狗", d["watchdog"]["timeouts"] >= 3, d.get("watchdog"))
eq("状态里有 stopped 计数", d["stats"]["stopped"], 2)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)

shutil.rmtree(root, ignore_errors=True)
