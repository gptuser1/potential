"""backup 内核 facade：打包/还原原语；备份业务已迁到 core-backup。

跑法：
    python3 tests/runtime/test_backup_facade.py
"""
import io
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(ROOT / "app/src/main/python")
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    backup,
    bus,
    desktop,
    kernel_api,
    loader,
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


root = Path(tempfile.mkdtemp(prefix="backupf-"))
plugins = root / "plugins"
data = root / "files"
plugins.mkdir()
data.mkdir(parents=True)


def make_ext(ext_id, ext_type="app", builtin=False, kernel=None):
    d = plugins / ext_id
    d.mkdir(parents=True, exist_ok=True)
    man = {
        "id": ext_id, "name": ext_id, "version": "1.0.0",
        "entry": "main", "permissions": [],
    }
    if ext_type != "app":
        man["type"] = ext_type
    if kernel is not None:
        man["kernel"] = kernel
    (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    (d / "main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")
    if builtin:
        (d / ".builtin").write_text("1.0.0", encoding="utf-8")
    return d


make_ext("demo")
make_ext("core-demo", ext_type="core", builtin=True, kernel=["backup"])

settings.init(data)
desktop.init(data)
store_mod.init(data / "store.db")
service.init()
bus.init()
k = loader.init(plugins, data)
watchdog.init(k.log, timeout=5)
kernel_api.register("backup", backup.BackupFacade(k))


def call(method, path, raw=b"", headers=None):
    p, _, q = path.partition("?")
    return server.dispatch(method, p, q, raw, headers or {})


print("\n[1] BackupFacade：打包、还原、结果留存")
facade = kernel_api.get("backup")
check("backup facade 已注册", isinstance(facade, backup.BackupFacade))

k.load_cores()
k.load("demo")
eq("core-demo 运行", k.get("core-demo").state, loader.STATE_RUNNING)
eq("demo 运行", k.get("demo").state, loader.STATE_RUNNING)

(Path(k.extdata) / "demo").mkdir(parents=True, exist_ok=True)
(Path(k.extdata) / "demo" / "kv.json").write_text(json.dumps({"n": 9}), encoding="utf-8")
store_mod.get().set("demo.score", {"v": 42}, "demo")

res = facade.create()
check("create 成功", res.get("ok") is True, str(res)[:120])
bpath = Path(res["path"])
check("备份落在 backups/", bpath.is_file() and bpath.parent.name == "backups")
raw = bpath.read_bytes()

# 破坏现场
shutil.rmtree(plugins / "demo")
(Path(k.extdata) / "demo" / "kv.json").write_text(json.dumps({"n": 1}), encoding="utf-8")
store_mod.get().set("demo.score", {"v": 0}, "demo")
k.unload("demo")

res = facade.restore("my-backup.zip", raw)
check("restore 成功", res.get("ok") is True, str(res)[:160])
eq("扩展数恢复", len(res.get("exts", [])), 2)
check("demo 代码恢复", (plugins / "demo" / "main.py").is_file())
eq("demo 数据恢复", json.loads((Path(k.extdata) / "demo/kv.json").read_text())["n"], 9)
eq("共享存储恢复", store_mod.get().get("demo.score"), {"v": 42})
eq("demo 重新加载", k.get("demo").state, loader.STATE_RUNNING)
eq("恢复后 core 扩展也加载", k.get("core-demo").state, loader.STATE_RUNNING)

last = facade.last_restore()
eq("last_restore ok", last.get("ok"), True)
eq("last_restore seq", last.get("seq"), 1)
check("last_restore 带 message", bool(last.get("message")))

print("\n[2] 失败路径与互斥")
bad = io.BytesIO()
with zipfile.ZipFile(bad, "w") as zf:
    zf.writestr("backup.json", json.dumps({"app": "potential", "version": 1}))
    zf.writestr("../evil.txt", "x")
try:
    facade.restore("evil.zip", bad.getvalue())
    check("坏 zip 应抛错", False)
except backup.BackupError_ as e:
    check("坏 zip 抛 BackupError_", "越界" in str(e) or "非法" in str(e), str(e))
last = facade.last_restore()
eq("失败结果也留存", last.get("ok"), False)
eq("失败同样递增 seq", last.get("seq"), 2)

facade._busy.acquire()
try:
    try:
        facade.create()
        check("并发 create 应被拒", False)
    except backup.BackupError_ as e:
        check("并发 create 被拒", "进行中" in str(e), str(e))
finally:
    facade._busy.release()

print("\n[3] 内核接口：生成备份已迁出，恢复原语留作急救通道")
eq("/api/backup 已移除", call("POST", "/api/backup").status, 404)
r = call("POST", "/api/restore", raw=b"not a zip", headers={"X-Filename": "x.zip"})
eq("/api/restore 仍可用（坏 zip 400）", r.status, 400)

src = (SRC / "bootstrap.py").read_text(encoding="utf-8")
check("bootstrap 注册 backup facade", 'kernel_api.register("backup"' in src)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)
shutil.rmtree(root, ignore_errors=True)
