"""桌面主题包：把扩展里的 theme.css 收集起来，清洗后交给桌面注入。

设计上刻意做成只读的一趟扫描——主题不是代码，不进沙箱、不 import、不注册路由，
只是一份 CSS 文本。渲染时拼进首屏，靠 <style data-skin disabled> 承载，
切换只动 disabled 属性，零请求、零闪屏。

安全边界：主题来自用户自己安装的本地扩展，风险低，但仍做三件事：
  1. 断掉 </style 闭合，防止注入任意 HTML/脚本；
  2. 去掉 @import，防止页面加载外部资源（离线应用不该偷跑网络）；
  3. 去掉 expression / javascript: 这类老式 CSS 执行向量。
"""

import re
from pathlib import Path

_MAX_CSS = 256 * 1024  # 单个主题上限，避免首屏 HTML 被撑爆

_CLOSE_STYLE = re.compile(r"</\s*style", re.I)
_IMPORT = re.compile(r"@import\b[^;]*;?", re.I)
_EXEC = re.compile(r"(expression\s*\(|javascript\s*:)", re.I)


def sanitize(css: str) -> str:
    """把任意文本洗成可安全内联进 <style> 的 CSS。"""
    if not isinstance(css, str):
        return ""
    css = _CLOSE_STYLE.sub("<\\/style", css)
    css = _IMPORT.sub("", css)
    css = _EXEC.sub("", css)
    return css[:_MAX_CSS]


def collect(kernel) -> list:
    """从已加载扩展里收集主题，返回 [{id, name, css}, ...]。

    只收 enabled 的扩展——禁用一个主题包就等于让它在桌面上消失。
    """
    from . import settings

    enabled = settings.enabled() if settings.ready() else True
    disabled = set(settings.get()["disabled"]) if settings.ready() else set()
    out = []
    for ext_id in kernel.order:
        ext = kernel.exts.get(ext_id)
        if not ext or not ext.manifest:
            continue
        rel = ext.manifest.get("theme")
        if not rel:
            continue
        if not enabled or ext_id in disabled:
            continue
        path = Path(ext.path) / rel
        try:
            if not path.is_file():
                continue
            raw = path.read_text(encoding="utf-8")[:_MAX_CSS]
        except (OSError, UnicodeDecodeError):
            continue
        css = sanitize(raw)
        if not css.strip():
            continue
        out.append({
            "id": ext_id,
            "name": ext.manifest.get("name", ext_id),
            "css": css,
        })
    return out
