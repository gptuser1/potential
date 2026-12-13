"""桌面主题包：manifest 类型、CSS 清洗、收集、注入、设置校验的沙箱测试。

跑法：
    python3 tests/ui/test_theme.py
    SRC=/解包目录 python3 tests/ui/test_theme.py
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
    desktop,
    loader,
    manifest as mf,
    platform,
    server,
    settings as settings_mod,
    theme,
    views,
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


root = Path(tempfile.mkdtemp(prefix="theme-"))
plugins = root / "plugins"
data = root / "files"
data.mkdir(parents=True)
for name in ("pulse", "counter", "theme-test"):
    shutil.copytree(ASSETS / name, plugins / name)

# ---------------------------------------------------------------- manifest

print("\n[1] manifest：type 与 theme 字段")

m = mf.parse(plugins / "theme-test")
eq("主题包 type=theme", m["type"], "theme")
eq("theme 指向 css", m["theme"], "theme.css")

app = mf.parse(plugins / "counter")
eq("普通扩展默认 type=app", app["type"], "app")
check("普通扩展没有 theme", not app.get("theme"))

# 不存在的 css 不阻断加载，只是没有主题
(plugins / "theme-test" / "manifest.json").write_text(
    json.dumps({**m, "theme": "nope.css"}), encoding="utf-8"
)
eq("css 不存在则 theme 置空", mf.parse(plugins / "theme-test")["theme"], None)
# 目录穿越被拒
(plugins / "theme-test" / "manifest.json").write_text(
    json.dumps({**m, "theme": "../evil.css"}), encoding="utf-8"
)
eq("穿越路径被拒", mf.parse(plugins / "theme-test")["theme"], None)
# 非法 type 回退 app
(plugins / "theme-test" / "manifest.json").write_text(
    json.dumps({**m, "type": "widget"}), encoding="utf-8"
)
eq("非法 type 回退 app", mf.parse(plugins / "theme-test")["type"], "app")
# 还原
(plugins / "theme-test" / "manifest.json").write_text(
    json.dumps({**m, "id": "theme-test", "name": "测试主题", "version": "1.0.0",
                "entry": "main", "type": "theme", "theme": "theme.css"}),
    encoding="utf-8",
)

# ---------------------------------------------------------------- CSS 清洗

print("\n[2] CSS 清洗")

raw = "body{color:red} </style><script>alert(1)</script> @import url(http://evil/x); a{width:expression(1)} b{background:javascript:x}"
clean = theme.sanitize(raw)
check("闭合标签被断开", "</style>" not in clean and "</STYLE>" not in clean.upper())
check("@import 被去掉", "@import" not in clean)
check("expression 被去掉", "expression" not in clean)
check("javascript: 被去掉", "javascript:" not in clean)
check("正常规则保留", "body{color:red}" in clean)
eq("上限截断", len(theme.sanitize("a" * 300 * 1024)), theme._MAX_CSS)

# ---------------------------------------------------------------- 收集与注入

print("\n[3] 收集主题 + 首屏注入")

k = loader.init(str(plugins), str(data))
platform.init(str(data), log=k.log, force_sandbox=True)
desktop.init(data)
settings_mod.init(str(data), log=k.log)


def get(path, query=""):
    return server.dispatch("GET", path, query, b"", {})


def post(path, body=None):
    raw = json.dumps(body or {}).encode("utf-8")
    return server.dispatch("POST", path, "", raw, {})


themes = theme.collect(k)
eq("收集到 1 个主题", len(themes), 1)
eq("主题 id", themes[0]["id"], "theme-test")

html = get("/").body.decode("utf-8")
check("首屏注入 style[data-skin]", '<style data-skin="theme-test" disabled>' in html)
check("BOOT 带主题清单", '"themes":[{"id":"theme-test"' in html)
check("注入的 css 已被清洗", "@import" not in html)
check("桌面过滤掉主题图标", "测试主题" not in html.split('<style data-skin')[0]
      or "data-id=\"theme-test\"" not in html)

# 禁用主题扩展后不再收集
post("/api/exts/theme-test/disable")
eq("禁用后收集为空", theme.collect(k), [])
check("禁用后首屏无主题 style", '<style data-skin="theme-test"' not in get("/").body.decode("utf-8"))
post("/api/exts/theme-test/enable")

# ---------------------------------------------------------------- skin 设置校验

print("\n[4] ui.skin 校验与迁移")

d = json.loads(get("/api/exts").body)
eq("skin 默认空", d["settings"]["ui"]["skin"], "")

post("/api/settings", {"ui": {"skin": "theme-test"}})
d = json.loads(get("/api/exts").body)
eq("skin 保存", d["settings"]["ui"]["skin"], "theme-test")
eq("合并保留其他项", d["settings"]["ui"]["theme"], "dark")

post("/api/settings", {"ui": {"skin": "Bad_ID!"}})
d = json.loads(get("/api/exts").body)
eq("非法 skin 回退空", d["settings"]["ui"]["skin"], "")

# ---------------------------------------------------------------- 前端切换逻辑

print("\n[5] 前端：applyUI 切 skin、桌面过滤主题包")

html = views.manage_page(
    {"exts": [], "desktop": {}, "settings": {"ui": {"skin": "theme-test"}},
     "themes": [{"id": "theme-test", "name": "测试主题"}]},
    kernel_version="0.0-test",
    theme_css='<style data-skin="theme-test" disabled>a{}</style>',
)
check("applyUI 里有 skin 切换", "getAttribute('data-skin') === skin" in html)
check("主题激活时不内联覆盖 accent", "removeProperty('--accent')" in html)
check("主题选择器存在", "pickUI('skin'" in html)
check("主题包在渲染里被过滤", "e.type !== 'theme'" in html)
check("主题插槽被替换", "__THEMES__" not in html)

print(f"\n{'=' * 52}")
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
