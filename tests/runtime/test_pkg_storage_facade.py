"""pkg / storage 内核 facade：原语保留，管理面路由已迁到 core-pkg / core-storage。

跑法：
    python3 tests/runtime/test_pkg_storage_facade.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(ROOT / "app/src/main/python")
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    bus,
    desktop,
    kernel_api,
    loader,
    pkgmgr,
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


root = Path(tempfile.mkdtemp(prefix="pkgst-"))
plugins = root / "plugins"
data = root / "files"
plugins.mkdir()
data.mkdir(parents=True)

d = plugins / "demo"
d.mkdir()
(d / "manifest.json").write_text(json.dumps({
    "id": "demo", "name": "Demo", "version": "1.0.0",
    "entry": "main", "permissions": [],
}), encoding="utf-8")
(d / "main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")

settings.init(data)
desktop.init(data)
store_mod.init(data / "store.db")
service.init()
bus.init()
k = loader.init(plugins, data)
watchdog.init(k.log, timeout=5)
pkgmgr.init(str(data), k.log)
kernel_api.register("pkg", pkgmgr.PkgFacade())
kernel_api.register("storage", storage.StorageFacade(k))
k.load("demo")


def call(method, path, payload=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    p, _, q = path.partition("?")
    return server.dispatch(method, p, q, body, {})


print("\n[1] facade 注册与基本原语")
pf = kernel_api.get("pkg")
sf = kernel_api.get("storage")
check("pkg facade 已注册", isinstance(pf, pkgmgr.PkgFacade))
check("storage facade 已注册", isinstance(sf, storage.StorageFacade))
eq("系统宿主不支持 pkgs", pf.supported(), False)

specs, err = pf.validate_specs(["numpy==1.26.2", "lxml"])
eq("validate_specs 通过", err, "")
eq("validate_specs 返回列表", specs, ["numpy==1.26.2", "lxml"])

st = pf.status()
check("status 含已装列表", isinstance(st.get("installed"), list))
cfg = pf.config_state()
check("config_state ok", cfg.get("ok") is True and "index" in cfg.get("config", {}))

ov = sf.overview()
check("overview ok", ov.get("ok") is True)
check("overview 含 demo", any(x["id"] == "demo" for x in ov.get("exts", [])))
r = sf.clear("tmp")
check("clear tmp ok", r.get("ok") is True and "freed" in r, r)
try:
    sf.clear("nope")
    check("未知清理范围报错", False)
except ValueError:
    check("未知清理范围报错", True)

print("\n[2] 内核不再暴露管理面路由")
eq("/api/storage 已移除", call("GET", "/api/storage").status, 404)
eq("/api/pkgs/status 已移除", call("GET", "/api/pkgs/status").status, 404)

r = call("GET", "/api/exts")
d1 = json.loads(r.body.decode("utf-8"))
eq("不带 usage 不统计体积", d1.get("extUsage"), {})
r = call("GET", "/api/exts?usage=1")
d2 = json.loads(r.body.decode("utf-8"))
check("usage=1 返回扩展体积", "demo" in (d2.get("extUsage") or {}),
      list((d2.get("extUsage") or {}).keys()))
check("体积含 code/total", all(
    k2 in d2["extUsage"]["demo"] for k2 in ("code", "total", "cache")))

src = (SRC / "bootstrap.py").read_text(encoding="utf-8")
check("bootstrap 注册 pkg facade", 'kernel_api.register("pkg"' in src)
check("bootstrap 注册 storage facade", 'kernel_api.register("storage"' in src)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)
shutil.rmtree(root, ignore_errors=True)
