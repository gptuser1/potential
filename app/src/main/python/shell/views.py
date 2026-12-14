"""内核页面。CSS / JS / HTML 骨架拆在 shell/ui/ 下，运行时读成字符串。

以前担心 Chaquopy 读不到 assets，所以把整页塞进 Python 字符串。实际上
放在 Python 源码目录里的数据文件会一起打进 APK，并解压到 __file__ 旁边，
标准 open() 就能读（Chaquopy 文档 android-data 一节）。页面长到三千多行后，
拆成 ui/app.css、ui/app.js、ui/head.html 反而没有打包风险，还能直接用
node --check 等工具检查；assets 那条老路仍然不用走。

B5 起这页是桌面：上面宫格，下面卡片。管理入口收进右上角的「⋯」里——
桌面上的东西越少，它越像一个能天天用的应用。
"""

from pathlib import Path

_UI = Path(__file__).with_name("ui")
CSS = (_UI / "app.css").read_text(encoding="utf-8")
JS = (_UI / "app.js").read_text(encoding="utf-8")
_HEAD = (_UI / "head.html").read_text(encoding="utf-8")
# 旧 WebView 专用的降级页：只用 ES5 和基础 CSS，不加载 app.css / app.js。
LITE = (_UI / "lite.html").read_text(encoding="utf-8")


def lite_page() -> str:
    return LITE


def manage_page(payload: dict, kernel_version: str, theme_css: str = "") -> str:
    """payload 是 server._ext_payload 的结果，直接嵌进页面。

    首屏不再等一次 XHR：桌面在 HTML 到达时就已经画好，点图标不会点空。
    theme_css 是各主题包 <style data-skin disabled>…</style> 的拼接，进来后
    按 ui.skin 由 JS 切换 disabled，切换不重新拉页面。
    kernel_version 保留是为了调用方签名稳定；版本号只在「关于」页显示，
    桌面标题旁不再放。
    """
    import json as _json

    boot = _json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # </script> 出现在数据里会提前闭合脚本块
    boot = boot.replace("</", "<\\/")

    head = (
        _HEAD.replace("__CSS__", CSS)
        .replace("__THEMES__", theme_css or "")
    )
    return head.replace(
        "<script>__JS__</script>",
        "<script>window.__BOOT__=" + boot + ";</script>\n<script>" + JS + "</script>",
    )


_ERROR_CSS = """
:root{--bg:#0B0D10;--panel:#151A20;--line:#252C35;--text:#E8ECF2;
--dim:#7F8B99;--err:#FF5C5C;--warn:#FFB020}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text)}
body{
  font:15px/1.6 -apple-system,"Noto Sans SC",system-ui,sans-serif;
  display:flex;flex-direction:column;justify-content:center;
  padding:34px 24px calc(34px + env(safe-area-inset-bottom));
}
h1{font-size:19px;margin:0 0 6px;font-weight:600}
p{margin:0 0 18px;color:var(--dim);font-size:13.5px}
pre{
  background:var(--panel);border:1px solid var(--line);border-radius:12px;
  padding:13px 15px;font:12px/1.7 ui-monospace,Menlo,monospace;
  color:#FFA3A3;white-space:pre-wrap;word-break:break-word;
  max-height:50vh;overflow:auto;margin:0 0 18px;
}
button{
  font:inherit;padding:11px;border-radius:11px;width:100%;
  background:rgba(255,176,32,.12);border:1px solid rgba(255,176,32,.35);
  color:#FFD48A;cursor:pointer;
}
a.back{display:block;text-align:center;margin-top:14px;color:var(--dim);
font-size:13px;text-decoration:none}
"""


def _shell(title: str, body: str) -> str:
    return f"""<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark"><title>{title}</title>
<style>{_ERROR_CSS}</style></head><body>{body}</body></html>"""


def broken_page(ext_id: str, message: str, detail: str = "") -> str:
    import html as _html

    tail = detail[-1800:] if detail else ""
    body = f"""
<h1>扩展加载失败</h1>
<p><code>{ext_id}</code> 的配置或代码有误</p>
<pre>{_html.escape(message)}
{_html.escape(tail) if tail else ''}</pre>
<button onclick="fetch('/api/exts/{ext_id}/reload',{{method:'POST'}})
  .then(()=>location.reload())">重新加载</button>
<a class="back" href="/">返回桌面</a>"""
    return _shell(f"{ext_id} · 出错", body)


def no_web_page(ext) -> str:
    m = ext.manifest or {}
    regs = ext.registry.summary()
    reg_txt = "\n".join(f"  {k} × {v}" for k, v in regs.items()) or "  （无）"
    body = f"""
<h1>{m.get('name', ext.id)}</h1>
<p>这个扩展没有界面（manifest 未声明 web），只在后台运行。</p>
<pre>状态  {ext.state}
版本  {m.get('version', '?')}
加载  {ext.load_ms} ms
{reg_txt}</pre>
<a class="back" href="/">返回桌面</a>"""
    return _shell(m.get("name", ext.id), body)


def disabled_page(ext_id: str, name: str = "", global_off: bool = False) -> str:
    import html as _html

    title = _html.escape(name or ext_id)
    why = (
        "扩展总开关已关闭，所有扩展停止运行。"
        if global_off
        else "这个扩展已被禁用，不会加载或后台执行。"
    )
    body = f"""
<h1>{title} 已禁用</h1>
<p>{why}</p>
<pre>id    {_html.escape(ext_id)}
状态  disabled</pre>
<a class="back" href="/">返回桌面</a>
<p style="margin-top:14px;font-size:12px">在桌面右上角「⋯ → 管理扩展」中重新启用。</p>"""
    return _shell(f"{ext_id} · 已禁用", body)


def stopped_page(ext_id: str, reason: str = "") -> str:
    import html as _html

    body = f"""
<h1>扩展已停止</h1>
<p>看门狗因单次执行超时中断调用，扩展已标记为 <code>stopped</code>，
不会自动重启；修复后请手动重新加载。</p>
<pre>{_html.escape(reason or "调用超时")}</pre>
<button onclick="fetch('/api/exts/{ext_id}/reload',{{method:'POST'}})
  .then(()=>location.reload())">重新加载</button>
<a class="back" href="/">返回桌面</a>"""
    return _shell(f"{ext_id} · 已停止", body)


def not_found_page(ext_id: str) -> str:
    body = f"""
<h1>未找到扩展</h1>
<p>在 <code>plugins/</code> 中找不到 <code>{ext_id}</code></p>
<a class="back" href="/">返回桌面</a>"""
    return _shell("未找到", body)


def with_host_caps(html: str, caps: dict) -> str:
    """把宿主能力清单注入页面头部。

    页面据此显隐「选目录 / 重启内核 / 清缓存」这类原生按钮，而不是靠
    猜自己跑在哪个平台。清单来自 platform.Host.capabilities()。
    """
    import json

    script = "<script>window.__hostCaps=%s</script>" % json.dumps(
        caps or {}, ensure_ascii=False
    )
    return html.replace("<head>", "<head>" + script, 1)
