"""管理页 slot 机制：core 扩展挂设置子页、payload 下发、静态页面与共享样式。

跑法：
    python3 tests/runtime/test_slot.py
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


root = Path(tempfile.mkdtemp(prefix="slot-"))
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


def make_core(ext_id, slot, *, version="1.0.0", builtin=True):
    d = plugins / ext_id
    (d / "web").mkdir(parents=True, exist_ok=True)
    man = {
        "id": ext_id, "name": ext_id, "version": version, "entry": "main",
        "permissions": [], "type": "core", "kernel": ["storage"],
    }
    if slot is not None:
        man["settings"] = slot
    (d / "manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    (d / "main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")
    (d / "web" / "settings.html").write_text(
        "<!doctype html><body class=\"slotpage\"><div class=\"sbody\">"
        "<div class=\"sh\"><span>示例设置</span></div></div></body>",
        encoding="utf-8",
    )
    if builtin:
        (d / ".builtin").write_text(version, encoding="utf-8")
    return d


def call(method, path):
    p, _, q = path.partition("?")
    return server.dispatch(method, p, q, b"", {})


def jcall(method, path):
    r = call(method, path)
    try:
        return r.status, json.loads(r.body.decode("utf-8"))
    except ValueError:
        return r.status, {"_text": r.body.decode("utf-8", "replace")}


# ---------------------------------------------------------------- 1. 清单

print("\n[1] 清单：settings slot 校验")

d = make_core("core-one", {
    "id": "repo", "title": "扩展仓库", "icon": "⇣",
    "note": "从远端获取与更新扩展", "web": "web/settings.html", "order": 10,
})
m = mf.parse(d)
eq("解析 settings slot", m["settings"]["id"], "repo")
eq("title 保留", m["settings"]["title"], "扩展仓库")
eq("web 保留", m["settings"]["web"], "web/settings.html")
eq("order 保留", m["settings"]["order"], 10)
eq("repo slot 默认归扩展组", m["settings"]["group"], "extensions")

# 非 core 忽略 settings
d2 = plugins / "app-slot"
d2.mkdir(parents=True)
(d2 / "manifest.json").write_text(json.dumps({
    "id": "app-slot", "name": "a", "version": "1.0.0", "entry": "main",
    "permissions": [], "settings": {"id": "x", "title": "x", "web": "web/settings.html"},
}), encoding="utf-8")
(d2 / "main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")
eq("非 core 忽略 settings", mf.parse(d2)["settings"], None)
shutil.rmtree(d2)

# 非法 id / 缺文件
for bad in (
    {"id": "Bad_ID", "title": "x", "web": "web/settings.html"},
    {"id": "ok", "title": "", "web": "web/settings.html"},
    {"id": "ok", "title": "x", "web": "web/nope.html"},
    {"id": "ok", "title": "x", "web": "../x.html"},
    {"id": "ok", "title": "x", "web": "web/settings.html", "group": "weird"},
):
    dd = make_core("core-bad", bad, builtin=False)
    try:
        mf.parse(dd)
        check(f"非法 slot 应报错 {bad}", False)
    except mf.ManifestError as e:
        check(f"非法 slot 报错 {e.code}", True)
    shutil.rmtree(plugins / "core-bad")

# ---------------------------------------------------------------- 2. payload

print("\n[2] payload：settingsSlots 下发与排序")

make_core("core-two", {
    "id": "backup", "title": "备份与恢复", "icon": "⤓",
    "note": "全量备份", "web": "web/settings.html", "order": 5,
})
k.scan()
k.load_cores()

status, d = jcall("GET", "/api/exts")
eq("payload 200", status, 200)
slots = d.get("settingsSlots") or []
eq("返回 2 个 slot", len(slots), 2)
eq("按 order 排序", [s["id"] for s in slots], ["backup", "repo"])
eq("backup slot 默认归数据组", slots[0].get("group"), "data")
eq("repo slot 归扩展组", slots[1].get("group"), "extensions")
s0 = slots[0]
eq("slot 带 extId", s0["extId"], "core-two")
eq("slot 带 url", s0["url"], "/ext/core-two/web/settings.html")
check("slot 运行态可点", s0["state"] == "running" and s0["enabled"] is True
      and s0["coreTrusted"] is True, str(s0))

# 未授权的 core：slot 出现在 payload 但 state/trust 表示不可用
d3 = make_core("core-locked", {
    "id": "locked", "title": "受限模块", "web": "web/settings.html", "order": 1,
}, builtin=False)
k.scan()
k.load_cores()  # 未授权会失败
status, d = jcall("GET", "/api/exts")
slots = d.get("settingsSlots") or []
locked = [s for s in slots if s["id"] == "locked"]
eq("未授权 core 的 slot 仍下发", len(locked), 1)
eq("未授权 slot 标记待授权", locked[0].get("coreTrusted"), False)
check("未授权 slot 状态非运行", locked[0]["state"] != "running")

# ---------------------------------------------------------------- 3. 页面与样式

print("\n[3] 页面载入：扩展设置页静态文件与共享样式")

r = call("GET", "/ext/core-one/web/settings.html")
eq("设置页静态文件 200", r.status, 200)
check("返回 HTML 内容", b"slotpage" in r.body and b"settings.html" not in b"", )

r = call("GET", "/shell/ui.css")
eq("共享样式 200", r.status, 200)
check("共享样式含 slot 规则", b".slotframe" in r.body and b"slotpage" in r.body)
check("共享样式含设置页类", b".sbody" in r.body and b".setrow" in r.body)

# 前端片段：app.js 必须真的渲染 slots（静态检查源码）
js = (SRC / "shell/ui/app.js").read_text(encoding="utf-8")
check("前端渲染 settingsSlots", "DATA.settingsSlots" in js and "renderMgSlot" in js)
check("前端支持 slot: 子页路由", "MSUB.indexOf('slot:')" in js)
check("前端有 slot iframe 容器", "slotframe" in js)
check("前端按组渲染 slot", "slotRows('extensions')" in js and "slotRows('data')" in js and "slotRows('system')" in js)
check("扩展组含管理扩展与扩展仓库", "setGroup('扩展'" in js)
check("设置页不再出现内核模块分组", "setGroup('内核模块'" not in js)
check("设置页去掉来源确认提示", "装之前确认" not in js and "来源可信" not in js)
check("设置页去掉底部说教提示", "重启是进程级" not in js and "外观偏好写进设置文件" not in js)
css = (SRC / "shell/ui/app.css").read_text(encoding="utf-8")
check("CSS 有 slotwrap/iframe 样式", "#manageBody.slotwrap" in css and ".slotframe" in css)

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)

shutil.rmtree(root, ignore_errors=True)
