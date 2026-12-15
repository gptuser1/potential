"""管理面：设置开关、管理操作、新建扩展、编辑器、全量备份恢复。

跑法：
    python3 tests/runtime/test_manage.py
    SRC=/解包目录 python3 tests/runtime/test_manage.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    backup,
    desktop,
    httpclient,
    importer,
    loader,
    manifest as mf,
    platform,
    server,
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


root = Path(tempfile.mkdtemp(prefix="b6-"))
plugins = root / "plugins"
data = root / "files"
plugins.mkdir()
data.mkdir(parents=True)


def make_ext(ext_id, name="", code="def setup(ctx):\n    pass\n"):
    d = plugins / ext_id
    d.mkdir(parents=True)
    (d / "manifest.json").write_text(
        json.dumps(
            {
                "id": ext_id,
                "name": name or ext_id,
                "version": "1.0.0",
                "entry": "main",
                "permissions": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (d / "main.py").write_text(code, encoding="utf-8")
    return d


make_ext("alpha", "Alpha")
make_ext("beta", "Beta")
make_ext(
    "demo",
    "Demo",
    "def setup(ctx):\n"
    "    def ping():\n"
    "        return {'ok': True}\n"
    "    ctx.route.get('/ping', ping)\n",
)

settings.init(data)
desktop.init(data)
store_mod.init(data / "store.db")
k = loader.init(plugins, data)


def call(method, path, payload=None, raw=None, headers=None):
    body = raw
    if body is None and payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    path, _, query = path.partition("?")
    return server.dispatch(method, path, query, body or b"", headers or {})


# 宿主能力：沙箱不是嵌入式宿主，运行时包的入口必须整体不存在
check("系统宿主没有 pkgs 能力", platform.get().capabilities()["pkgs"] is False)
check("/api/pkgs 在系统宿主返回 404", call("GET", "/api/pkgs/status").status == 404)


def jcall(method, path, payload=None, raw=None, headers=None):
    r = call(method, path, payload, raw, headers)
    try:
        return r.status, json.loads(r.body.decode("utf-8"))
    except ValueError:
        return r.status, {"_text": r.body.decode("utf-8", "replace")}


def textcall(method, path):
    r = call(method, path)
    return r.status, r.body.decode("utf-8", "replace")


# ---------------------------------------------------------------- 设置

print("\n[1] 设置：默认值、持久化、总开关与暂停恢复")

s = settings.get()
eq("默认全局启用", s["extensionsEnabled"], True)
eq("默认没有禁用项", s["disabled"], [])
eq("默认看门狗 5 秒", s["watchdogTimeout"], 5)
eq("默认卡片刷新 15 秒", s["cardRefresh"], 15)

status, d = jcall("GET", "/api/settings")
eq("GET settings 200", status, 200)
eq("API 返回默认启用", d["settings"]["extensionsEnabled"], True)

status, d = jcall(
    "POST",
    "/api/settings",
    {"watchdogTimeout": 9, "httpTimeout": 22, "cardRefresh": 30},
)
eq("保存内核参数 200", status, 200)
eq("看门狗参数写入", d["settings"]["watchdogTimeout"], 9)
eq("HTTP 参数写入", d["settings"]["httpTimeout"], 22)
eq("看门狗立即生效", watchdog.get().default_timeout, 9.0)
eq("HTTP 读取超时应用", httpclient._default_timeout(), (5, 22))
settings.init(data)
eq("内核参数跨重启保留", settings.get()["watchdogTimeout"], 9)

status, d = jcall("POST", "/api/settings", {"watchdogTimeout": 1})
eq("越界看门狗被拒 400", status, 400)
eq("非法值不生效", settings.get()["watchdogTimeout"], 9)
status, d = jcall(
    "POST",
    "/api/settings",
    {"watchdogTimeout": 5, "httpTimeout": 15, "cardRefresh": 15},
)
eq("恢复默认内核参数", watchdog.get().default_timeout, 5.0)

k.load("alpha")
k.load("beta")
eq("准备：两个扩展在跑", k.running_ids(), ["alpha", "beta"])

status, d = jcall("POST", "/api/settings", {"extensionsEnabled": False})
eq("关闭总开关 200", status, 200)
eq("响应里总开关为关", d["settings"]["extensionsEnabled"], False)
eq("关闭后全部下线", k.running_ids(), [])
eq("关闭前运行集合被记住", d["settings"]["pausedRunning"], ["alpha", "beta"])
eq("扩展列表仍返回", sorted(x["id"] for x in d["exts"]), ["alpha", "beta", "demo"])
check("列表里 enabled 为 false", all(x["enabled"] is False for x in d["exts"]))

status, html = textcall("GET", "/ext/alpha/")
eq("全局关闭时打开扩展 403", status, 403)
check("提示是全局禁用", "已全局禁用" in html or "已禁用" in html, html[:120])

status, d = jcall("POST", "/api/exts/alpha/load")
eq("全局关闭时加载被拒 409", status, 409)

settings.init(data)
eq("重启后总开关仍为关", settings.get()["extensionsEnabled"], False)
eq("重启后暂停集合仍在", settings.get()["pausedRunning"], ["alpha", "beta"])
eq("全局关闭时 restore 不加载", k.restore(), 0)

status, d = jcall("POST", "/api/settings", {"extensionsEnabled": True})
eq("重新打开总开关 200", status, 200)
eq("按快照恢复运行", k.running_ids(), ["alpha", "beta"])
eq("恢复后清空快照", settings.get()["pausedRunning"], [])

status, d = jcall("POST", "/api/exts/alpha/disable")
eq("单独禁用 alpha 200", status, 200)
eq("alpha 已下线", k.get("alpha").state, "idle")
check("alpha enabled=false", next(x for x in d["exts"] if x["id"] == "alpha")["enabled"] is False)
eq("禁用列表持久化", settings.get()["disabled"], ["alpha"])

k.unload("beta")
k.state_path.write_text(
    json.dumps({"lastRunning": ["alpha", "beta"]}), encoding="utf-8"
)
eq("restore 跳过禁用项", k.restore(), 1)
eq("beta 被恢复", k.get("beta").state, "running")
eq("alpha 仍未加载", k.get("alpha").state, "idle")

status, d = jcall("POST", "/api/exts/alpha/enable")
eq("启用 alpha 200", status, 200)
eq("启用后立即加载", k.get("alpha").state, "running")
eq("禁用列表清空", settings.get()["disabled"], [])

# ---------------------------------------------------------------- 新建

print("\n[2] 创建扩展：模板、校验、路由")

status, d = jcall("POST", "/api/exts/create", {"id": "made", "name": "新建的"})
eq("新建 200", status, 200)
eq("返回 id", d["id"], "made")
check("manifest 生成", (plugins / "made/manifest.json").is_file())
check("main.py 生成", (plugins / "made/main.py").is_file())
check("模板页生成", (plugins / "made/web/index.html").is_file())
eq("新建后自动加载", k.get("made").state, "running")
eq("清单可解析", mf.parse(plugins / "made")["name"], "新建的")

status, d = jcall("POST", "/api/exts/create", {"id": "made", "name": "撞名"})
eq("重复 id 400", status, 400)
check("错误提到已存在", "已经有" in d.get("error", ""), d)

status, d = jcall("POST", "/api/exts/create", {"id": "Bad ID", "name": "x"})
eq("非法 id 400", status, 400)

status, html = textcall("GET", "/ext/made/")
eq("新建扩展页面可打开", status, 200)
check("页面含名称", "新建的" in html, html[:120])

status, d = jcall("GET", "/ext/made/api/info")
eq("模板路由可调用", status, 200)
eq("模板路由返回", d.get("ok"), True)

# ---------------------------------------------------------------- 引导创建

print("\n[2.5] 引导创建：基本信息、代码、页面、校验")

GUIDED_MAIN = '''def setup(ctx):
    def hello():
        return {"ok": True, "hi": "wizard"}

    def card():
        return {"value": 7, "hint": "卡片"}

    ctx.route.get("/hello", hello)
    ctx.route.get("/card", card)
'''
GUIDED_WEB = "<!doctype html><html><body><h1>wizard-page</h1></body></html>\n"

status, d = jcall("POST", "/api/exts/create", {
    "id": "guided",
    "name": "引导的",
    "description": "按步骤生成",
    "color": "#FF8800",
    "permissions": ["net", "task"],
    "main": GUIDED_MAIN,
    "html": GUIDED_WEB,
    "card": True,
})
eq("引导创建 200", status, 200)
eq("引导创建返回 id", d["id"], "guided")
eq("引导创建后运行", k.get("guided").state, "running")

man = mf.parse(plugins / "guided")
eq("引导说明写入清单", man["description"], "按步骤生成")
eq("引导颜色写入清单", man["color"], "#FF8800")
eq("引导权限写入清单", man["permissions"], ["net", "task"])
eq("引导页面写入清单", man["web"], "web/index.html")
eq("引导卡片写入清单", man["desktop"]["card"], "/card")
check("引导入口代码写入", "/hello" in (plugins / "guided/main.py").read_text(encoding="utf-8"))

status, d = jcall("GET", "/ext/guided/api/hello")
eq("引导路由可调用", status, 200)
eq("引导路由返回", d.get("hi"), "wizard")

status, html = textcall("GET", "/ext/guided/")
eq("引导页面可打开", status, 200)
check("引导页面内容生效", "wizard-page" in html, html[:120])

status, cards = jcall("GET", "/api/cards")
row = next((x for x in cards["cards"] if x["id"] == "guided"), {})
eq("引导卡片取值", row.get("value"), 7)

status, d = jcall("POST", "/api/exts/create", {
    "id": "guided-backend",
    "name": "纯后台",
    "web": False,
    "main": GUIDED_MAIN,
})
eq("无页面创建 200", status, 200)
eq("无页面清单无 web", mf.parse(plugins / "guided-backend")["web"], None)
status, html = textcall("GET", "/ext/guided-backend/")
eq("无页面访问提示 200", status, 200)
check("无页面提示文案", "没有" in html or "界面" in html, html[:120])

status, d = jcall("POST", "/api/exts/create", {
    "id": "bad-main", "name": "坏代码", "main": "def setup(ctx)\n",
})
eq("坏代码 400", status, 400)
status, d = jcall("POST", "/api/exts/create", {
    "id": "no-setup", "name": "缺入口", "main": "x = 1\n",
})
eq("缺 setup 400", status, 400)
status, d = jcall("POST", "/api/exts/create", {
    "id": "bad-perm", "name": "坏权限", "permissions": ["network"],
})
eq("未知权限 400", status, 400)
status, d = jcall("POST", "/api/exts/create", {
    "id": "bad-html", "name": "坏页面", "html": "",
})
eq("空页面 400", status, 400)
check(
    "失败不留下目录",
    not any((plugins / i).exists() for i in ("bad-main", "no-setup", "bad-perm", "bad-html")),
)

for ext_id in ("guided", "guided-backend"):
    status, _ = jcall("DELETE", f"/api/exts/{ext_id}?keepData=0")
    eq(f"清理 {ext_id}", status, 200)

# ---------------------------------------------------------------- 编辑

print("\n[3] 编辑器：读写、备份、回滚、路径限制")

status, d = jcall("GET", "/api/exts/made/file?path=main.py")
eq("读取 main.py 200", status, 200)
check("内容含 setup", "def setup" in d["text"], d.get("text", "")[:80])
eq("可编辑文件列表", d["files"], ["main.py", "manifest.json", "web/index.html"])

original = d["text"]

status, d = jcall("GET", "/api/exts/made/file?path=web/index.html")
eq("读取页面 200", status, 200)
check("页面内容含模板", "创建扩展" in d["text"], d.get("text", "")[:80])

page = "<!doctype html><html><body><h1>edited page</h1></body></html>\n"
status, d = jcall(
    "POST", "/api/exts/made/file", {"path": "web/index.html", "text": page}
)
eq("保存页面 200", status, 200)
eq("保存页面后扩展运行", d["ext"]["state"], "running")
status, html = textcall("GET", "/ext/made/")
eq("页面请求 200", status, 200)
check("页面内容已更新", "edited page" in html, html[:120])

status, d = jcall(
    "POST",
    "/api/exts/made/file",
    {"path": "main.py", "text": "def setup(ctx):\n    raise RuntimeError('boom')\n"},
)
eq("保存坏代码 200", status, 200)
eq("坏代码让扩展报错", d["ext"]["state"], "error")
check("保存前已备份", bool(d.get("backup")), d)

status, d = jcall("GET", "/api/exts/made/backups")
eq("备份列表 200", status, 200)
check("至少有 1 份备份", len(d["backups"]) >= 1, d)

status, d = jcall(
    "GET", "/api/exts/made/file?path=../beta/manifest.json"
)
eq("越界路径 400", status, 400)

status, d = jcall(
    "POST", "/api/exts/made/file", {"path": "web/app.js", "text": "x"}
)
eq("非白名单文件 400", status, 400)

status, d = jcall(
    "POST", "/api/exts/made/file", {"path": "main.py", "text": original}
)
eq("恢复代码后重新运行", d["ext"]["state"], "running")

status, d = jcall(
    "POST",
    "/api/exts/made/file",
    {"path": "manifest.json", "text": "{ not json"},
)
eq("保存坏清单 200", status, 200)
eq("坏清单标记 invalid", d["ext"]["state"], "invalid")
status, html = textcall("GET", "/ext/made/")
eq("invalid 扩展页面 503", status, 503)

status, backups = jcall("GET", "/api/exts/made/backups")
stamp = backups["backups"][-1]["id"]  # 最早一份 = 原始可用版本
status, d = jcall("POST", "/api/exts/made/restore", {"stamp": stamp})
eq("回滚 200", status, 200)
eq("回滚后重新运行", k.get("made").state, "running")
eq("回滚后清单恢复", mf.parse(plugins / "made")["id"], "made")

# ---------------------------------------------------------------- 备份

print("\n[4] 全量备份与恢复：内容、替换、防穿越")

(Path(k.extdata) / "made" / "kv.json").write_text(
    json.dumps({"n": 7}), encoding="utf-8"
)
store_mod.get().set("made.score", {"v": 42}, "made")
desktop.save(order=["made", "alpha", "beta"], hidden=["beta"])

d = backup.create(k)
eq("生成备份成功", d.get("ok"), True)
bpath = Path(d["path"])
check("备份文件存在", bpath.is_file(), bpath)
check("备份在 plugins 同级 backups/", bpath.parent.name == "backups", bpath)
eq("备份扩展数", len(d["exts"]), 4)

with zipfile.ZipFile(bpath) as zf:
    names = set(zf.namelist())
for want in (
    "backup.json",
    "plugins/made/manifest.json",
    "extdata/made/kv.json",
    "desktop.json",
    "state.json",
    "settings.json",
    "store.db",
):
    check(f"备份含 {want}", want in names, sorted(names)[:8])

# 改动现场：删掉 made、改桌面、改共享存储
status, d = jcall("DELETE", "/api/exts/made?keepData=0")
eq("删除 made 200", status, 200)
desktop.save(order=["alpha"], hidden=[])
store_mod.get().set("made.score", {"v": 1}, "made")
settings.set_ext_enabled("alpha", False)

raw = bpath.read_bytes()
status, d = jcall(
    "POST", "/api/restore", raw=raw, headers={"X-Filename": "my-backup.zip"}
)
eq("从备份恢复 200", status, 200)
check("恢复报告扩展数", len(d.get("exts", [])) == 4, d)
check("代码恢复", (plugins / "made/main.py").is_file())
eq("数据恢复", json.loads((Path(k.extdata) / "made/kv.json").read_text())["n"], 7)
eq("共享存储恢复", store_mod.get().get("made.score"), {"v": 42})
eq("桌面顺序恢复", desktop.layout(["made", "alpha", "beta"])[0][0], "made")
eq("隐藏项恢复", desktop.layout(["made", "alpha", "beta"])[1], ["beta"])
eq("设置恢复：alpha 重新可用", settings.is_ext_enabled("alpha"), True)
eq("恢复后 made 自动加载", k.get("made").state, "running")

bad = io.BytesIO()
with zipfile.ZipFile(bad, "w") as zf:
    zf.writestr("backup.json", json.dumps({"app": "potential", "version": 1}))
    zf.writestr("../evil.txt", "x")
status, d = jcall(
    "POST", "/api/restore", raw=bad.getvalue(), headers={"X-Filename": "evil.zip"}
)
eq("zip slip 400", status, 400)

status, d = jcall(
    "POST", "/api/restore", raw=b"not a zip", headers={"X-Filename": "x.zip"}
)
eq("坏 zip 400", status, 400)

# ---------------------------------------------------------------- 页面

print("\n[5] 页面：管理与编辑器入口")

status, html = textcall("GET", "/")
check("页面含设置入口", "mgGo('exts')" in html)
check("页面含分组导航", "setGroup(" in html and "运行时" in html)
check("页面含创建扩展", "创建扩展" in html)
check("页面不含新建扩展", "新建扩展" not in html)
check("页面含内核参数", "saveKernelSettings" in html)
check("页面含设置 slot 渲染", "settingsSlots" in html and "renderMgSlot" in html)
check("设置根不再有内核模块分组", "setGroup('内核模块'" not in html)
check("设置根不再有说教提示", "装之前确认" not in html)
check("日志面板是模态框", 'class="sheet modal" id="log"' in html)
check("模态框层级高于普通面板", ".sheet.modal{" in html and "z-index:70" in html)
check("页面含编辑器", "历史备份" in html and "保存" in html)
check("页面保留恢复回调", "__restoreResult" in html)
check("页面含关于页", "关于 Potential" in html and "renderMgAbout" in html)
check("关于页含程序信息", "ablogo" in html and "CPython" in html)
check("关于页含外链", "github.com/gptuser1/potential" in html)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)

shutil.rmtree(root, ignore_errors=True)
