"""存储管理与清理：沙箱端到端测试。

覆盖：统计口径、四类清理、删除扩展的保留/不保留、临时目录、HTTP API、页面渲染。
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
ASSETS = Path(os.environ.get("ASSETS", ROOT / "tests/fixtures/extensions"))
sys.path.insert(0, str(SRC))

from shell import importer, loader, platform, ports, sched, server, storage  # noqa: E402

FAILS = []
PASSES = []


def check(name, cond, extra=""):
    if cond:
        PASSES.append(name)
        print(f"  ok   {name}")
    else:
        FAILS.append(f"{name} {extra}")
        print(f"  FAIL {name} {extra}")


def ext_row(ov, ext_id):
    for e in ov["exts"]:
        if e["id"] == ext_id:
            return e
    raise AssertionError(f"overview 里没有 {ext_id}")


def eq(name, a, b):
    check(name, a == b, f"({a!r} != {b!r})")


root = Path(tempfile.mkdtemp(prefix="b35-"))
plugins = root / "plugins"
data = root / "files"
data.mkdir(parents=True)
shutil.copytree(ASSETS / "lab", plugins / "lab")
shutil.copytree(ASSETS / "webby", plugins / "webby")

k = loader.init(str(plugins), str(data))
platform.init(str(data), log=k.log, force_system=True)
sched.init(k.log)
ports.init(k.log)

print("\n[1] 加载与写入")
k.load("lab")
eq("lab 已加载", k.get("lab").state, "running")
ctx = k.get("lab").ctx

ctx.kv.set("k", {"a": 1})
ctx.fs.write_text("note.txt", "x" * 3000)
ctx.cache.write_bytes("deps.png", b"\x89PNG" + b"z" * 5000)
ctx.db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
ctx.db.executemany("INSERT INTO t (v) VALUES (?)", [("a" * 500,), ("b" * 500,)])
check("ctx.cache_dir 在 data_dir 下", str(ctx.cache_dir).startswith(str(k.get("lab").data_dir)))

print("\n[2] 统计口径")
ov = storage.overview(k)
lab = ext_row(ov, "lab")
check("code > 0", lab["code"] > 0, lab["code"])
check("kv > 0", lab["kv"] > 0, lab["kv"])
check("db > 0（含 wal）", lab["db"] > 0, lab["db"])
check("files > 0", lab["files"] > 0, lab["files"])
check("cache > 0", lab["cache"] > 0, lab["cache"])
check("data 不含 cache", lab["data"] >= lab["kv"] + lab["files"], f'{lab["data"]} vs {lab["kv"]}+{lab["files"]}')
eq("total = code + data + cache + log", lab["total"], lab["code"] + lab["data"] + lab["cache"] + lab["log"])
parts = ov["parts"]
eq("parts 合计 = total", sum(parts.values()), ov["total"])
check("路径齐全", all(ov["paths"].get(x) for x in ("plugins", "data", "extdata", "logs", "tmp", "backups")))
check("磁盘信息可读（可空）", isinstance(ov["disk"], dict))

print("\n[3] StorageFacade：统计原语，/api/storage 已迁出")
resp = server.dispatch("GET", "/api/storage", "", b"", {})
eq("/api/storage 已移除 404", resp.status, 404)
facade = storage.StorageFacade(k)
body = facade.overview()
check("ok", body.get("ok") is True)
check("含 exts", len(body["exts"]) == 2, [e["id"] for e in body["exts"]])

print("\n[4] 清缓存")
before = storage.overview(k)
lab_before = ext_row(before, "lab")
r = storage.clear_cache(k.get("lab"))
eq("freed 等于清前 cache", r["freed"], lab_before["cache"])
check("cache 归零", ext_row(storage.overview(k), "lab")["cache"] == 0)
check("cache 目录保留", (Path(k.get("lab").data_dir) / "cache").is_dir())
check("kv 未被清", ext_row(storage.overview(k), "lab")["kv"] > 0)

print("\n[5] 清数据（先 unload）")
k.unload("lab")
ext = k.get("lab")
r = storage.clear_data(k, ext)
check("freed > 0", r["freed"] > 0, r["freed"])
after = ext_row(storage.overview(k), "lab")
eq("kv 归零", after["kv"], 0)
eq("db 归零", after["db"], 0)
eq("files 归零", after["files"], 0)
eq("cache 归零", after["cache"], 0)
check("代码还在", after["code"] > 0)
eq("状态 idle", ext.state, "idle")
eq("日志文件还在（清数据不动日志）", Path(k.logs_dir, "lab.log").is_file(), True)

print("\n[6] 残留数据")
(k.extdata / "ghost").mkdir()
(k.extdata / "ghost" / "kv.json").write_text('{"x":1}', encoding="utf-8")
Path(k.logs_dir, "ghost.log").write_text("old", encoding="utf-8")
ov = storage.overview(k)
check("识别残留", [o["id"] for o in ov["orphans"]] == ["ghost"], ov["orphans"])
check("识别残留日志", [o["id"] for o in ov["orphanLogs"]] == ["ghost"], ov["orphanLogs"])
r = storage.clear_orphans(k)
check("释放 > 0", r["freed"] > 0)
check("目录已删", not (k.extdata / "ghost").exists())
check("日志已删", not Path(k.logs_dir, "ghost.log").exists())
check("业务扩展未受影响", (k.extdata / "lab").is_dir())

print("\n[7] 删除扩展：保留数据")
k.load("lab")
ctx = k.get("lab").ctx
ctx.kv.set("keep", "me")
r = storage.delete_ext(k, "lab", keep_data=True)
check("ok", r["ok"] is True)
check("keepData", r["keptData"] is True)
check("代码目录已删", not (plugins / "lab").exists())
check("数据目录保留", (k.extdata / "lab" / "kv.json").is_file())
check("扩展已从内核移除", k.get("lab") is None)
check("变残留", "lab" in [o["id"] for o in storage.overview(k)["orphans"]])
check("日志已删", not Path(k.logs_dir, "lab.log").exists())

print("\n[8] 删除扩展：连数据一起")
k.scan()
k.load("webby")
(k.extdata / "webby" / "files").mkdir(parents=True, exist_ok=True)
(k.extdata / "webby" / "files" / "a.txt").write_text("hi", encoding="utf-8")
r = storage.delete_ext(k, "webby", keep_data=False)
check("ok", r["ok"] is True)
check("数据目录已删", not (k.extdata / "webby").exists())
check("删除不存在的扩展不抛异常", storage.delete_ext(k, "nope")["ok"] is False)

print("\n[9] 临时目录")
(k.tmp_dir / "import-abc").mkdir(parents=True, exist_ok=True)
(k.tmp_dir / "import-abc" / "x").write_bytes(b"1" * 100)
ov = storage.overview(k)
eq("统计到临时文件", ov["tmp"]["bytes"], 100)
r = storage.clear_tmp(k)
eq("释放", r["freed"], 100)
check("目录保留", k.tmp_dir.is_dir())

print("\n[10] 导入 zip")
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    for p in (ASSETS / "lab").rglob("*"):
        if p.is_file():
            z.write(p, str(Path("lab") / p.relative_to(ASSETS / "lab")))
data_bytes = buf.getvalue()
res = importer.install_from_bytes(k, "lab.zip", data_bytes)
check("导入成功", res["ok"] is True, res)
check("导入后临时目录已空", list(k.tmp_dir.iterdir()) == [], list(k.tmp_dir.iterdir()))
check("重新导入后自动加载", k.get("lab").state == "running", k.get("lab").state)

print("\n[11] HTTP API：清理与删除")
r = facade.clear("tmp")
check("facade clear tmp ok", r.get("ok") is True and "freed" in r, r)
try:
    facade.clear("nope")
    check("未知范围报错", False)
except ValueError:
    check("未知范围报错", True)
resp = server.dispatch("POST", "/api/exts/lab/clear-cache", "", b"", {})
eq("清缓存 200", resp.status, 200)
check("返回 freed 字段", "freed" in json.loads(resp.body))
resp = server.dispatch("POST", "/api/exts/lab/clear-data", "", b"", {})
eq("清数据 200", resp.status, 200)
check("清数据后已停止", json.loads(resp.body)["ext"]["state"] == "idle")
resp = server.dispatch("DELETE", "/api/exts/lab", "keepData=0", b"", {})
eq("删除 200", resp.status, 200)
check("删除后数据也没了", not (k.extdata / "lab").exists())
resp = server.dispatch("DELETE", "/api/exts/lab", "keepData=0", b"", {})
eq("再删返回 404", resp.status, 404)

print("\n[12] 页面渲染")
html = server.dispatch("GET", "/", "", b"", {}).body.decode("utf-8")
check("内核页面不再硬编码存储二级页",
      "mgGo('store')" not in html and "function mgStoreLoad" not in html)
check("设置页仍渲染内核模块 slot",
      "settingsSlots" in html and "renderMgSlot" in html)
check("模板占位符全部替换",
      not any(t in html for t in ("__CSS__", "__JS__", "__VERSION__", "__PLUGINS_DIR__")))

print("\n[13] 日志清理")
k.scan()
k.load("lab") if k.get("lab") and k.get("lab").state == "idle" else None
Path(k.logs_dir, "stranger.log").write_text("x" * 50, encoding="utf-8")
before = storage.overview(k)["parts"]["logs"]
r = storage.clear_logs(k)
check("freed >= 50", r["freed"] >= 50, r["freed"])
check("陌生日志被删", not Path(k.logs_dir, "stranger.log").exists())
check("内核日志还在（被清空但文件在）", Path(k.logs_dir, "_kernel.log").is_file())

print("\n[14] 备份清理")
bp = k.backup_dir / "lab" / "20250101-000000"
bp.mkdir(parents=True)
(bp / "main.py").write_text("# old", encoding="utf-8")
ov = storage.overview(k)
check("备份计数", ov["backup"]["count"] >= 1, ov["backup"])
r = storage.clear_backups(k)
check("清理后 0", storage.overview(k)["backup"]["count"] == 0)
check("备份根目录删掉", not k.backup_dir.exists())

shutil.rmtree(root, ignore_errors=True)

print(f"\n{'='*54}")
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
for f in FAILS:
    print("  ✗", f)
sys.exit(1 if FAILS else 0)
