"""桌面：布局、卡片、图标、深链的沙箱测试。

跑法：
    python3 tests/ui/test_desktop.py
    SRC=/解包目录 ASSETS=/解包目录/builtin python3 tests/ui/test_desktop.py   # 验证打包后的 pyc

本地默认使用 tests/fixtures/extensions 下的夹具，不再依赖 APK 内置扩展。
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
ASSETS = Path(os.environ.get("ASSETS", ROOT / "tests/fixtures/extensions"))
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    bus as bus_mod,
    desktop,
    loader,
    manifest as mf,
    platform,
    server,
    service as service_mod,
    settings as settings_mod,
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


root = Path(tempfile.mkdtemp(prefix="b5-"))
plugins = root / "plugins"
data = root / "files"
data.mkdir(parents=True)
for name in ("pulse", "counter", "webby", "lab"):
    shutil.copytree(ASSETS / name, plugins / name)

# ---------------------------------------------------------------- 布局

print("\n[1] 桌面布局：排序、补位、隐藏、持久化")
desktop.init(data / "files_tmp")
eq("空布局按 id 排", desktop.layout(["b", "a"])[0], ["a", "b"])

desktop.save(order=["b", "a"])
eq("保存后按存的顺序", desktop.layout(["a", "b"])[0], ["b", "a"])
eq("新装的补在末尾", desktop.layout(["a", "b", "c"])[0], ["b", "a", "c"])
eq("未知 id 不影响输出", desktop.layout(["a", "b"])[0], ["b", "a"])

desktop.hide("a")
eq("隐藏后看不见", desktop.visible(["a", "b"]), ["b"])
eq("order 仍保留隐藏项", desktop.layout(["a", "b"])[0], ["b", "a"])
desktop.show("a")
eq("恢复后回原位", desktop.visible(["a", "b"]), ["b", "a"])

desktop.move_to_front("a")
eq("置顶", desktop.layout(["a", "b"])[0], ["a", "b"])

# 重启：同一个目录重新 init
desktop.save(order=["b", "a"], hidden=["a"])
desktop.init(data / "files_tmp")
eq("重启后顺序还在", desktop.layout(["a", "b"])[0], ["b", "a"])
eq("重启后隐藏还在", desktop.visible(["a", "b"]), ["b"])

desktop.drop("a")
eq("删除后清掉位置", desktop.layout(["a", "b"])[0], ["b", "a"])
check("删除后不留隐藏项", desktop.layout(["a", "b"])[1] == [], desktop.layout(["a", "b"]))

bad = json.loads('{"order": "not-a-list", "hidden": [1, 2, {}]}')
(data / "files_tmp" / "desktop.json").write_text(json.dumps(bad), encoding="utf-8")
desktop.init(data / "files_tmp")
eq("坏数据当空处理", desktop.layout(["a"])[0], ["a"])

# ---------------------------------------------------------------- 清单

print("\n[2] 清单：快捷方式与桌面字段的规范化")


def write_ext(name, manifest):
    d = root / "probe" / name
    d.mkdir(parents=True)
    (d / "main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")
    (d / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return d


base = {
    "id": "probe1",
    "name": "探针",
    "version": "1.0.0",
    "entry": "main",
    "permissions": [],
}
d1 = write_ext(
    "probe1",
    {
        **base,
        "shortcuts": [
            {"name": "新建", "path": "new"},
            {"name": "", "path": "/x"},
            "不是对象",
            {"name": "很长" * 20, "path": "/" + "a" * 400},
        ],
        "desktop": {"card": "card", "group": "  工具  "},
    },
)
m = mf.parse(d1)
eq("无斜杠的 path 补上斜杠", m["shortcuts"][0]["path"], "/new")
eq("空名字被丢掉", len([s for s in m["shortcuts"] if not s["name"]]), 0)
eq("非对象被丢掉", len(m["shortcuts"]), 2)
check("名字截断到 24", len(m["shortcuts"][1]["name"]) == 24, len(m["shortcuts"][1]["name"]))
check("路径截断到 200", len(m["shortcuts"][1]["path"]) == 200)
eq("card 必须以 / 开头，否则丢掉", m["desktop"].get("card"), None)
eq("group 去掉两端空白", m["desktop"].get("group"), "工具")

d2 = write_ext(
    "probe2",
    {**base, "id": "probe2", "desktop": {"card": "/card", "group": ""}},
)
m2 = mf.parse(d2)
eq("合法的 card 保留", m2["desktop"].get("card"), "/card")
eq("空 group 不保留", m2["desktop"].get("group"), None)

# deps：格式过滤，坏条目丢弃、去重、合法保留
d3 = write_ext("probe3", {
    **base, "id": "probe3",
    "deps": ["matplotlib", "numpy==1.26.2", "bad name", "", 123, "matplotlib"],
})
m3 = mf.parse(d3)
eq("deps 合法项保留并去重", m3["deps"], ["matplotlib", "numpy==1.26.2"])
d4 = write_ext("probe4", {**base, "id": "probe4"})
eq("无 deps 默认为空", mf.parse(d4)["deps"], [])
d5 = write_ext("probe5", {**base, "id": "probe5", "deps": "matplotlib"})
eq("deps 非数组默认为空", mf.parse(d5)["deps"], [])

# ---------------------------------------------------------------- 图标

print("\n[3] 图标：manifest 指定、约定优先、越界与私有目录")
png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
(d2 / "icon.png").write_bytes(png)
found = mf.icon_file(d2, m2)
check("约定文件名被找到", found is not None and found[0].name == "icon.png")
eq("mime 正确", found[1], "image/png")

(d2 / "logo.svg").write_text("<svg/>", encoding="utf-8")
m2b = {**m2, "icon": "logo.svg"}
eq("manifest 指定优先", mf.icon_file(d2, m2b)[0].name, "logo.svg")

# 深色变体：约定 -dark 优先，manifest iconDark 可指定，缺失时回退浅色
(d2 / "logo-dark.svg").write_text("<svg/>", encoding="utf-8")
eq("深色变体按 -dark 约定找到",
   mf.icon_file(d2, m2b, dark=True)[0].name, "logo-dark.svg")
eq("manifest iconDark 优先",
   mf.icon_file(d2, {**m2b, "iconDark": "icon.png"}, dark=True)[0].name, "icon.png")
eq("没有深色变体时回退浅色",
   mf.icon_file(d2, {**m2, "icon": "icon.png"}, dark=True)[0].name, "icon.png")

# 以下用 probe1：它没有任何约定文件，才能看到「拒绝」本身，
# 而不是被 icon.png 兜底掩盖
check("越界的 icon 被拒", mf.icon_file(d1, {**m, "icon": "../../../etc/passwd"}) is None)
(d1 / "data").mkdir(exist_ok=True)
(d1 / "data" / "secret.png").write_bytes(png)
check("私有目录的 icon 被拒",
      mf.icon_file(d1, {**m, "icon": "data/secret.png"}) is None)
(d1 / "big.png").write_bytes(b"x" * (600 * 1024))
check("超大 icon 被拒", mf.icon_file(d1, {**m, "icon": "big.png"}) is None)
check("写错路径时回退到约定文件",
      mf.icon_file(d2, {**m2, "icon": "nope.png"})[0].name == "icon.png")

# ---------------------------------------------------------------- 内核

print("\n[4] 内核 API：桌面、卡片、图标、深链")
k = loader.init(str(plugins), str(data))
platform.init(str(data), log=k.log, force_system=True)
desktop.init(data)
store_mod.init(data / "store.db", k.log)
bus_mod.init(k.log)
service_mod.init(k.log)
settings_mod.init(str(data), log=k.log)


def get(path, query=""):
    return server.dispatch("GET", path, query, b"", {})


def post(path, body=None):
    raw = json.dumps(body or {}).encode("utf-8")
    return server.dispatch("POST", path, "", raw, {})


r = get("/api/exts")
d = json.loads(r.body)
ids = [e["id"] for e in d["exts"]]
eq("扩展都扫到了", len(ids), 4)
eq("首屏带了布局", d["desktop"]["order"], ids)
check("扩展带 hasIcon/iconTag/shortcuts 字段",
      all(k in d["exts"][0] for k in ("hasIcon", "iconTag", "shortcuts")))
eq("webby 的快捷方式有 3 条",
   len([e for e in d["exts"] if e["id"] == "webby"][0]["shortcuts"]), 3)

r = post("/api/desktop", {"order": ["pulse", "counter", "webby", "lab"]})
d = json.loads(r.body)
eq("保存顺序生效", d["desktop"]["order"][:2], ["pulse", "counter"])

print("\n[4b] 个性化 ui：默认值、合并、校验")
d = json.loads(get("/api/exts").body)
ui0 = d["settings"]["ui"]
eq("主题默认深色", ui0["theme"], "dark")
eq("视图默认宫格", ui0["view"], "grid")
eq("强调色默认蓝", ui0["accent"], "#4C8DFF")
check("ui 字段齐全",
      all(k in ui0 for k in ("theme","view","density","font","accent","cards","collapsed")))

r = post("/api/settings", {"ui": {"theme": "black", "view": "list", "accent": "#FFB020"}})
eq("ui 保存成功", r.status, 200)
ui1 = json.loads(r.body)["settings"]["ui"]
eq("主题切到纯黑", ui1["theme"], "black")
eq("视图切到列表", ui1["view"], "list")
eq("强调色更新", ui1["accent"], "#FFB020")
eq("未改项保持默认", ui1["font"], "normal")

r = post("/api/settings", {"ui": {"density": "compact"}})
ui2 = json.loads(r.body)["settings"]["ui"]
eq("合并更新保留主题", ui2["theme"], "black")
eq("密度更新", ui2["density"], "compact")

r = post("/api/settings", {"ui": {"theme": "light", "accent": "#000000"}})
ui3 = json.loads(r.body)["settings"]["ui"]
eq("非法主题回退", ui3["theme"], "dark")
eq("非法强调色回退", ui3["accent"], "#4C8DFF")

r = post("/api/settings", {"ui": {"bogus": 1}})
eq("未知 ui 项被拒", r.status, 400)

html = get("/").body.decode("utf-8")
check("设置根有个性化入口", "mgGo('pers')" in html)
check("个性化页渲染函数存在", "function renderMgPers" in html)
check("宫格/列表切换存在", "['grid','list'], ['宫格','列表']" in html)

r = post("/api/desktop", {"hidden": ["lab"]})
d = json.loads(r.body)
eq("隐藏生效", d["desktop"]["hidden"], ["lab"])
r = post("/api/desktop", {"hidden": []})

# 卡片：没加载的只有占位
r = get("/api/cards")
cards = json.loads(r.body)["cards"]
eq("两张卡片", len(cards), 2)
eq("未加载不带 value", "value" in cards[0], False)
eq("未加载状态是 idle", cards[0]["state"], "idle")

k.load("pulse")
k.load("counter")
post("/ext/pulse/api/fire")
import time  # noqa: E402

time.sleep(0.3)

cards = json.loads(get("/api/cards").body)["cards"]
by_id = {c["id"]: c for c in cards}
eq("脉冲卡片有数字", by_id["pulse"].get("value"), 1)
eq("计数器卡片有数字", by_id["counter"].get("value"), 1)
check("卡片带提示语", "n=1" in by_id["counter"].get("hint", ""), by_id["counter"])

# 图标
r = get("/api/exts/webby/icon")
eq("有图标返回 200", r.status, 200)
eq("图标 mime", r.ctype, "image/png")
r = get("/api/exts/lab/icon")
eq("没图标返回 404", r.status, 404)

# 深链：带查询串的页面、老写法、目录补 index
r = get("/ext/webby/", "tab=2")
eq("首页 200", r.status, 200)
check("首页是 HTML", r.ctype.startswith("text/html"))
r = get("/ext/webby/web/index.html")
eq("带 web/ 前缀的老路径仍可用", r.status, 200)
r = get("/ext/webby/")
eq("根路径落到 web_entry", r.status, 200)

r = get("/ext/webby/main.py")
eq("源码不对外", r.status, 403)
r = get("/ext/webby/../../etc/passwd")
check("越界被拒", r.status in (403, 404), r.status)
r = get("/ext/webby/data/kv.json")
eq("私有目录不对外", r.status, 403)

r = get("/ext/nosuch/")
eq("不存在的扩展给页面", r.status, 404)
check("404 是 HTML", r.ctype.startswith("text/html"))

# ---------------------------------------------------------------- 联动

print("\n[5] 删除扩展后，桌面位置也清掉")
r = server.dispatch("DELETE", "/api/exts/lab", "keepData=1", b"", {})
eq("删除成功", json.loads(r.body).get("ok"), True)
d = json.loads(get("/api/exts").body)
check("桌面里没有 lab 了", "lab" not in d["desktop"]["order"], d["desktop"])
check("扩展列表里也没有", "lab" not in [e["id"] for e in d["exts"]])

print("\n" + "=" * 60)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  ! " + f)
    sys.exit(1)
