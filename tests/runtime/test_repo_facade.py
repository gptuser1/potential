"""repo 内核 facade：安装原语、依赖检查；仓库业务已迁到 core-repo。

跑法：
    python3 tests/runtime/test_repo_facade.py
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
    desktop,
    kernel_api,
    loader,
    manifest as mf,
    repo,
    server,
    service,
    settings,
    store as store_mod,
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


root = Path(tempfile.mkdtemp(prefix="repof-"))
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
kernel_api.register("repo", repo.RepoFacade(k))


def make_zip(ext_id, ext_type="app", kernel=None):
    buf = BytesIO()
    man = {
        "id": ext_id, "name": ext_id, "version": "1.0.0",
        "entry": "main", "permissions": [],
    }
    if ext_type != "app":
        man["type"] = ext_type
    if kernel is not None:
        man["kernel"] = kernel
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{ext_id}/manifest.json", json.dumps(man))
        z.writestr(f"{ext_id}/main.py", "def setup(ctx):\n    pass\n")
    return buf.getvalue()


def call(method, path):
    p, _, q = path.partition("?")
    return server.dispatch(method, p, q, b"", {})


print("\n[1] RepoFacade")
facade = repo.RepoFacade(k)
eq("facade 是同一个", kernel_api.get("repo") is not None, True)

dep = facade.check_deps([])
check("check_deps 空依赖 ok", dep.get("ok") is True, str(dep))

res = facade.install_zip("demo-1.0.0.zip", make_zip("demo"))
check("安装普通 zip 成功", res.get("ok") is True and res.get("id") == "demo", str(res)[:120])
eq("安装后扩展在运行", k.get("demo").state, loader.STATE_RUNNING)

res = facade.install_zip("core-x-1.0.0.zip", make_zip("core-x", "core", ["repo"]))
check("安装 core zip 先要确认", res.get("need_confirm") is True and res.get("token"))
eq("未确认不落盘", (plugins / "core-x").exists(), False)

res = facade.install_zip("core-x-1.0.0.zip", make_zip("core-x", "core", ["repo"]), confirm=True)
check("confirm=True 直接安装并授权", res.get("ok") is True, str(res)[:120])
eq("core 安装后运行", k.get("core-x").state, loader.STATE_RUNNING)

print("\n[2] 内核不再暴露仓库业务 API")
r = call("GET", "/api/repo")
eq("/api/repo 已移除 404", r.status, 404)
src = (SRC / "bootstrap.py").read_text(encoding="utf-8")
check("bootstrap 注册 repo facade", 'kernel_api.register("repo"' in src)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)

shutil.rmtree(root, ignore_errors=True)
