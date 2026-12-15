"""内核级扩展：类型与能力校验、ctx.kernel 门控、加载时序、授权与导入确认。

跑法：
    python3 tests/runtime/test_core.py
"""
import json
import shutil
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(ROOT / "app/src/main/python")
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    bus,
    coretrust,
    desktop,
    importer,
    kernel_api,
    loader,
    manifest as mf,
    server,
    service,
    settings,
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


root = Path(tempfile.mkdtemp(prefix="core-"))
plugins = root / "plugins"
data = root / "files"
plugins.mkdir()
data.mkdir(parents=True)

settings.init(data)
desktop.init(data)
store_mod.init(data / "store.db")
service.init()
bus.init()
k = loader.init(plugins, data)
watchdog.init(k.log, timeout=5)


def make_ext(ext_id, *, ext_type="app", kernel=None, version="1.0.0",
             permissions=None, code="def setup(ctx):\n    pass\n",
             builtin=False):
    d = plugins / ext_id
    d.mkdir(parents=True, exist_ok=True)
    man = {
        "id": ext_id,
        "name": ext_id,
        "version": version,
        "entry": "main",
        "permissions": permissions or [],
    }
    if ext_type != "app":
        man["type"] = ext_type
    if kernel is not None:
        man["kernel"] = kernel
    (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    (d / "main.py").write_text(code, encoding="utf-8")
    if builtin:
        (d / ".builtin").write_text(version, encoding="utf-8")
    return d


def call(method, path, payload=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
    p, _, q = path.partition("?")
    return server.dispatch(method, p, q, body, {})


def jcall(method, path, payload=None):
    r = call(method, path, payload)
    try:
        return r.status, json.loads(r.body.decode("utf-8"))
    except ValueError:
        return r.status, {"_text": r.body.decode("utf-8", "replace")}


# ---------------------------------------------------------------- 1. manifest

print("\n[1] 清单：type=core 与 kernel 能力校验")

d = make_ext("core-demo", ext_type="core", kernel=["storage", "backup"],
             permissions=["service"],
             code=(
                 "def setup(ctx):\n"
                 "    def ping():\n"
                 "        return {'ok': True}\n"
                 "    ctx.service.provide('demo.ping', {'ping': ping})\n"
                 "    def check():\n"
                 "        return {'can': ctx.kernel.can('storage'),\n"
                 "                'has': ctx.kernel.storage is not None}\n"
                 "    ctx.route.get('/check', check)\n"
             ))
man = mf.parse(d)
eq("解析出 core 类型", man["type"], "core")
eq("kernel 能力保留", man["kernel"], ["storage", "backup"])

d_bad = make_ext("core-bad", ext_type="core", kernel=["nope"])
try:
    mf.parse(d_bad)
    check("未知能力应报错", False)
except mf.ManifestError as e:
    check("未知能力报错", e.code == "unknown-kernel", e.code)
shutil.rmtree(d_bad)

d_app_k = make_ext("app-k", kernel=["storage"])
eq("非 core 忽略 kernel 字段", mf.parse(d_app_k)["kernel"], [])
shutil.rmtree(plugins / "app-k")

# ---------------------------------------------------------------- 2. 门控

print("\n[2] ctx.kernel 门控（类型 / 声明 / facade 是否注册）")

a_app = kernel_api.KernelAccess("x", [], "app")
try:
    a_app.storage
    check("非 core 访问应抛 PermissionError", False)
except PermissionError:
    check("非 core 访问抛 PermissionError", True)

a_core = kernel_api.KernelAccess("x", ["backup"], "core")
try:
    a_core.storage
    check("未声明能力应抛 PermissionError", False)
except PermissionError:
    check("未声明能力抛 PermissionError", True)
check("can 反映声明", a_core.can("backup") and not a_core.can("storage"))

try:
    a_core.backup
    check("未注册 facade 应抛 RuntimeError", False)
except RuntimeError:
    check("声明的能力未注册 facade 抛 RuntimeError", True)

sentinel = object()
kernel_api.register("backup", sentinel)
check("注册后可取到 facade", a_core.backup is sentinel)
kernel_api.unregister("backup")

# ---------------------------------------------------------------- 3. 授权

print("\n[3] core 加载授权：未确认拒绝、确认后加载、版本变化重确认")

k.scan()
eq("load_cores 尝试加载 core-demo", k.load_cores(), 1)
ext = k.get("core-demo")
eq("未授权 core 加载失败", ext.state, loader.STATE_ERROR)
check("错误提示待授权", "需要确认内核级扩展授权" in (ext.error or ""), ext.error)
eq("未授权 core 不应在服务表里", [
    s for s in service.get().list() if s["name"] == "demo.ping"
], [])

coretrust.approve(k, "core-demo", "1.0.0", ["storage", "backup"], source="test")
k.reload("core-demo")
ext = k.get("core-demo")
eq("授权后加载成功", ext.state, loader.STATE_RUNNING)
check("core 的 service 已注册", any(
    s["name"] == "demo.ping" for s in service.get().list()
))

# 版本变化 -> 重新要求确认
man_path = plugins / "core-demo" / "manifest.json"
m = json.loads(man_path.read_text(encoding="utf-8"))
m["version"] = "1.0.1"
man_path.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
k.scan()
k.load("core-demo")
ext = k.get("core-demo")
eq("版本变化需重新确认", ext.state, loader.STATE_ERROR)
check("提示再次待授权", "需要确认内核级扩展授权" in (ext.error or ""))

coretrust.approve(k, "core-demo", "1.0.1", ["storage", "backup"], source="test")
k.reload("core-demo")
eq("重新确认后运行", k.get("core-demo").state, loader.STATE_RUNNING)

# 内置种子免确认
make_ext("core-seed", ext_type="core", kernel=["storage"], builtin=True,
         code="def setup(ctx):\n    pass\n")
k.scan()
k.load("core-seed")
eq("种子 core 免确认直接运行", k.get("core-seed").state, loader.STATE_RUNNING)

# ---------------------------------------------------------------- 4. 时序

print("\n[4] 加载时序：core 先于 app，app 可直接消费 core 的 service")

make_ext("app-user", permissions=["service"],
         code=(
             "def setup(ctx):\n"
             "    def ping():\n"
             "        return ctx.use('demo.ping').ping()\n"
             "    ctx.route.get('/ping', ping)\n"
         ))
k.scan()
nc = k.load_cores()
check("load_cores 不加载 app 类",
      k.get("app-user").state == loader.STATE_IDLE)
eq("core 已在跑", k.get("core-demo").state, loader.STATE_RUNNING)
k.load("app-user")
eq("app 在 core 之后加载成功", k.get("app-user").state, loader.STATE_RUNNING)
status, d = jcall("GET", "/ext/app-user/api/ping")
eq("app 调 core service 成功", status, 200)
check("service 返回 ok", "ok" in str(d))

# core 扩展的 route 里访问 kernel facade
kernel_api.register("storage", object())
status, d = jcall("GET", "/ext/core-demo/api/check")
eq("core 的 /check 可访问", status, 200)
check("ctx.kernel 声明能力可取到 facade", d.get("can") is True and d.get("has") is True, str(d))
kernel_api.unregister("storage")

# ---------------------------------------------------------------- 5. 导入确认

print("\n[5] 导入 core zip：先 need_confirm，再 confirm")

buf = BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("core-zip/manifest.json", json.dumps({
        "id": "core-zip", "name": "core-zip", "version": "1.0.0",
        "entry": "main", "permissions": [], "type": "core", "kernel": ["storage"],
    }))
    z.writestr("core-zip/main.py", "def setup(ctx):\n    pass\n")
zbytes = buf.getvalue()

res = importer.install_from_bytes(k, "core-zip.zip", zbytes)
check("未确认返回 need_confirm", res.get("need_confirm") is True)
check("带一次性 token", isinstance(res.get("token"), str) and len(res["token"]) == 32)
eq("未确认不落盘", (plugins / "core-zip").exists(), False)
eq("core 信息含能力清单", res["core"]["kernel"], ["storage"])

status, d = jcall("POST", "/api/import/confirm", {"token": res["token"]})
eq("confirm 接口 200", status, 200)
check("confirm 后安装成功", d.get("ok") is True)
check("插件目录已存在", (plugins / "core-zip").exists())
eq("安装后 core 运行", k.get("core-zip").state, loader.STATE_RUNNING)

status, d = jcall("POST", "/api/import/confirm", {"token": res["token"]})
eq("token 不可复用 400", status, 400)

# 普通 app zip 不需要确认
buf = BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("plain-app/manifest.json", json.dumps({
        "id": "plain-app", "name": "plain-app", "version": "1.0.0",
        "entry": "main", "permissions": [],
    }))
    z.writestr("plain-app/main.py", "def setup(ctx):\n    pass\n")
res = importer.install_from_bytes(k, "plain-app.zip", buf.getvalue())
check("普通扩展直接安装", res.get("ok") is True and not res.get("need_confirm"))

# ---------------------------------------------------------------- 6. 授权 API

print("\n[6] /api/exts/<id>/approve-core")

mp = plugins / "core-zip" / "manifest.json"
m = json.loads(mp.read_text(encoding="utf-8"))
m["version"] = "2.0.0"
mp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
k.scan()
k.load("core-zip")
eq("更新后先被拦下", k.get("core-zip").state, loader.STATE_ERROR)

status, d = jcall("POST", "/api/exts/core-zip/approve-core")
eq("approve-core 200", status, 200)
check("返回 ok", d.get("ok") is True, str(d)[:120])
eq("授权后运行", k.get("core-zip").state, loader.STATE_RUNNING)

status, d = jcall("POST", "/api/exts/plain-app/approve-core")
eq("非 core 调 approve-core 400", status, 400)

# 列表接口带 coreTrusted
status, d = jcall("GET", "/api/exts")
exts = {e["id"]: e for e in d.get("exts", [])}
check("列表含 kernel 字段", "kernel" in exts.get("core-zip", {}))
eq("列表 coreTrusted=true", exts.get("core-zip", {}).get("coreTrusted"), True)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)

shutil.rmtree(root, ignore_errors=True)
