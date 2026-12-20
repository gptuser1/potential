"""扩展清单的解析与静态校验。

扫描阶段只读文件，绝不 import 扩展代码——一个坏扩展不能在任何请求到来之前
就把进程拖下水。所有检查都是静态的：字段、格式、文件是否存在。
"""

import json
import re
from pathlib import Path

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
VER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

REQUIRED = ("id", "name", "version", "entry", "permissions")

DEFAULT_COLOR = "#4C8DFF"

# 类型三元组：app（默认，桌面上占图标）/ theme（纯样式包）/ core（内核级扩展，
# 不占桌面图标，经 ctx.kernel 访问声明过的内核能力）。
EXT_TYPES = ("app", "theme", "core")

# 内核可授权的 facade 模块。core 扩展在 manifest 的 kernel 数组里按模块声明；
# 未知能力名直接判清单不合法——拼错静默失效比装不上更难发现。
KERNEL_ABILITIES = ("repo", "backup", "pkg", "storage")
MAX_KERNEL_ABILITIES = 8

# 设置页子页 slot 的 id 规则（core 扩展用 settings 字段声明）。
SLOT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# 设置页根目录的分组；slot 可显式声明，缺省按内置功能归位，未知落到系统组。
SLOT_GROUPS = ("extensions", "data", "system")
_SLOT_GROUP_DEFAULT = {
    "repo": "extensions",
    "pkgs": "extensions",
    "backup": "data",
    "store": "data",
}

# 图标能用的格式。SVG 也收，WebView 能直接渲染。
ICON_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
ICON_MAX = 512 * 1024

# 扩展声明的运行时库依赖：限制条数与单条长度，防止清单被塞进超长数组。
MAX_DEPS = 24
DEP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\s*(==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9][A-Za-z0-9._*+!-]*)?$")

# 和 server._static 的黑名单一致：这些目录不对外，图标也不例外。
_BLOCKED_DIRS = {"data", "__pycache__", ".backup", ".git"}


class ManifestError(Exception):
    """清单不合法。code 供程序判断，message 直接给人看。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def parse(ext_dir: Path, require_dir_name: bool = True) -> dict:
    """解析并校验 <ext_dir>/manifest.json，返回规范化后的字典。

    require_dir_name=False 用于 zip 导入：解压后的临时目录名是随机的，
    不能拿来和 id 比对。安装时会按 id 重命名，那之后的前置条件才成立。
    """
    path = ext_dir / "manifest.json"

    if not path.is_file():
        raise ManifestError("no-manifest", "缺少 manifest.json")

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ManifestError("bad-encoding", "manifest.json 必须是 UTF-8 编码")
    except OSError as e:
        raise ManifestError("unreadable", f"读不到 manifest.json：{e.strerror}")

    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise ManifestError(
            "bad-json", f"JSON 语法错误：第 {e.lineno} 行第 {e.colno} 列，{e.msg}"
        )

    if not isinstance(raw, dict):
        raise ManifestError("bad-type", "manifest.json 顶层必须是一个对象")

    missing = [k for k in REQUIRED if k not in raw]
    if missing:
        raise ManifestError("missing-field", "缺少必填字段：" + "、".join(missing))

    ext_id = raw["id"]
    if not isinstance(ext_id, str) or not ID_RE.match(ext_id):
        raise ManifestError(
            "bad-id", "id 只能用小写字母、数字、连字符，须以字母或数字开头，最长 63"
        )
    if require_dir_name and ext_id != ext_dir.name:
        raise ManifestError(
            "id-mismatch", f"id「{ext_id}」与目录名「{ext_dir.name}」不一致"
        )

    name = raw["name"]
    if not isinstance(name, str) or not name.strip():
        raise ManifestError("bad-name", "name 不能为空")

    version = raw["version"]
    if not isinstance(version, str) or not VER_RE.match(version):
        raise ManifestError("bad-version", "version 需为 1.2.3 形式")

    entry = raw["entry"]
    if not isinstance(entry, str) or not entry.strip():
        raise ManifestError("bad-entry", "entry 不能为空")
    entry = entry.strip()
    if not _entry_exists(ext_dir, entry):
        raise ManifestError("no-entry", f"找不到入口文件 {entry.replace('.', '/')}.py")

    perms = raw["permissions"]
    if not isinstance(perms, list) or not all(isinstance(p, str) for p in perms):
        raise ManifestError("bad-permissions", "permissions 必须是字符串数组")

    # deps：可选，运行时库依赖。只做格式校验；白名单与"是否已装"由 pkgmgr
    # 在门控时判断（manifest 层不 import pkgmgr，避免扫描阶段耦合）。
    deps = _deps(raw.get("deps"))

    web = raw.get("web")
    if web is not None:
        if not isinstance(web, str) or not web.strip():
            raise ManifestError("bad-web", "web 必须是非空的相对路径")
        web = web.strip().lstrip("/")
        if not (ext_dir / web).is_file():
            raise ManifestError("no-web", f"找不到界面文件 {web}")

    color = raw.get("color")
    if not isinstance(color, str) or not COLOR_RE.match(color):
        color = DEFAULT_COLOR

    # 类型：app（默认，普通扩展，桌面上占图标）/ theme（纯样式包，不占图标）
    # / core（内核级扩展，不占桌面图标，声明 kernel 能力）。
    ext_type = raw.get("type", "app")
    if ext_type not in EXT_TYPES:
        ext_type = "app"

    # 内核能力声明：只有 core 类型生效；非数组或未知能力名判清单不合法。
    abilities = _kernel_abilities(raw.get("kernel"), ext_type)

    # 设置页子页 slot：同样只有 core 类型生效，声明内核设置页里的一个子页。
    settings_slot = _settings_slot(raw.get("settings"), ext_type, ext_dir)

    # 主题包：theme 指向一份 CSS，桌面生成时注入并覆盖默认样式。
    # 指向不存在的文件不阻断加载（和 icon 一样），只是没有主题效果。
    theme = _rel(raw.get("theme"))
    if theme and (".." in Path(theme).parts or not (ext_dir / theme).is_file()):
        theme = None

    return {
        "id": ext_id,
        "name": name.strip(),
        "version": version,
        "entry": entry,
        "type": ext_type,
        "kernel": abilities,
        "settings": settings_slot,
        "web": web,
        "theme": theme,
        "icon": _rel(raw.get("icon")),
        "iconDark": _rel(raw.get("iconDark")),
        "color": color,
        "description": str(raw.get("description") or "").strip(),
        "permissions": list(perms),
        "deps": deps,
        "desktop": _desktop(raw.get("desktop")),
        "shortcuts": _shortcuts(raw.get("shortcuts")),
    }


def _kernel_abilities(raw, ext_type: str) -> list:
    """内核能力声明。仅 core 扩展有效；非 core 忽略该字段。

    严格校验：不是字符串数组、超过上限、或含未知能力名都直接报错，
    避免拼写错误导致静默拿不到权限。
    """
    if ext_type != "core" or raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ManifestError("bad-kernel", "kernel 必须是字符串数组")
    if len(raw) > MAX_KERNEL_ABILITIES:
        raise ManifestError("bad-kernel", f"kernel 最多声明 {MAX_KERNEL_ABILITIES} 项能力")
    out = []
    for name in raw:
        if name not in KERNEL_ABILITIES:
            raise ManifestError(
                "unknown-kernel",
                f"未知内核能力「{name}」，可用：" + "、".join(KERNEL_ABILITIES),
            )
        if name not in out:
            out.append(name)
    return out


def _settings_slot(raw, ext_type: str, ext_dir: Path):
    """core 扩展在管理页设置里挂一个二级子页（slot）。

    形如 {"id": "repo", "title": "扩展仓库", "icon": "⇣", "note": "...",
          "web": "web/settings.html", "order": 10}。
    非 core 忽略；结构错误或 web 文件不存在直接判清单不合法。
    """
    if ext_type != "core" or raw is None:
        return None
    if not isinstance(raw, dict):
        raise ManifestError("bad-settings-slot", "settings 必须是对象")
    sid = raw.get("id")
    if not isinstance(sid, str) or not SLOT_ID_RE.match(sid):
        raise ManifestError(
            "bad-settings-slot",
            "settings.id 只能用小写字母、数字、连字符，最长 32",
        )
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ManifestError("bad-settings-slot", "settings.title 不能为空")
    web = _rel(raw.get("web"))
    if not web or not web.lower().endswith((".html", ".htm")):
        raise ManifestError(
            "bad-settings-slot", "settings.web 必须是扩展内的 .html 相对路径"
        )
    if ".." in Path(web).parts or not (ext_dir / web).is_file():
        raise ManifestError("bad-settings-slot", f"找不到设置页文件 {web}")
    icon = raw.get("icon")
    icon = icon.strip()[:8] if isinstance(icon, str) else ""
    note = raw.get("note")
    note = note.strip()[:80] if isinstance(note, str) else ""
    group = raw.get("group")
    if group is None:
        group = _SLOT_GROUP_DEFAULT.get(sid, "system")
    elif not isinstance(group, str) or group.strip() not in SLOT_GROUPS:
        raise ManifestError(
            "bad-settings-slot",
            "settings.group 只能是 " + " / ".join(SLOT_GROUPS),
        )
    else:
        group = group.strip()
    order = raw.get("order")
    if not isinstance(order, (int, float)) or isinstance(order, bool):
        order = 100
    order = max(-999, min(999, int(order)))
    return {
        "id": sid,
        "title": title.strip()[:32],
        "icon": icon,
        "note": note,
        "web": web,
        "group": group,
        "order": order,
    }


def _deps(raw) -> list:
    """运行时库依赖声明。格式不对就整条丢掉，不让一个坏 deps 阻断扩展加载。

    允许的形态和 pip spec 一致：包名[==版本]，和设置页 install 的输入同步。
    白名单/是否已装由 pkgmgr.check_deps 在门控阶段判断。
    """
    out = []
    if not isinstance(raw, list):
        return out
    for item in raw[:MAX_DEPS]:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if not s or len(s) > 120 or not DEP_RE.match(s):
            continue
        if s not in out:
            out.append(s)
    return out


def _shortcuts(raw) -> list:
    """长按菜单里的直达项。写错了就丢掉那一条，不让整个扩展装不上。

    上限 12 条：菜单是弹出来点的，不是列表页。
    """
    out = []
    if not isinstance(raw, list):
        return out
    for it in raw[:12]:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        path = str(it.get("path") or "/").strip()
        if not path.startswith("/"):
            path = "/" + path
        out.append({"name": name[:24], "path": path[:200]})
    return out


def _desktop(raw) -> dict:
    """桌面提示：卡片端点、分组。

    只是「建议」，真正的位置由用户拖动决定（存在 desktop.json）。
    """
    if not isinstance(raw, dict):
        return {}
    out = {}
    card = raw.get("card")
    if isinstance(card, str) and card.startswith("/"):
        out["card"] = card[:200]
    group = raw.get("group")
    if isinstance(group, str) and group.strip():
        out["group"] = group.strip()[:20]
    return out


def icon_file(ext_dir: Path, m: dict, dark: bool = False):
    """找出扩展的图标，返回 (Path, mime)；没有就 None。

    manifest 的 icon 优先，其次是几个约定文件名——让「放个 icon.png 就有图标」
    成立，不用为了一个图标去改清单。

    dark=True 时优先找深色变体：manifest 的 iconDark、与亮色候选同名的
    `<stem>-dark<suffix>`，以及约定的 icon-dark.*；都没有就回退亮色图标。
    """
    cands = []
    if m.get("icon"):
        cands.append(m["icon"])
    cands += ["icon.png", "icon.webp", "icon.svg", "web/icon.png", "web/icon.svg"]

    try:
        root = ext_dir.resolve()
    except OSError:
        return None

    if dark:
        dcands = []
        if m.get("iconDark"):
            dcands.append(m["iconDark"])
        for rel in cands:
            p = Path(rel)
            dcands.append(str(p.with_name(f"{p.stem}-dark{p.suffix}")))
        dcands += [
            "icon-dark.png", "icon-dark.webp", "icon-dark.svg",
            "web/icon-dark.png", "web/icon-dark.webp", "web/icon-dark.svg",
        ]
        found = _icon_find(ext_dir, root, dcands)
        if found:
            return found
    return _icon_find(ext_dir, root, cands)


def _icon_find(ext_dir: Path, root: Path, cands):
    for rel in cands:
        try:
            p = (ext_dir / rel).resolve()
            rel_parts = p.relative_to(root).parts
        except (OSError, ValueError):
            # 越界或不可读，跳过这一个候选，不整体失败
            continue
        if any(part in _BLOCKED_DIRS for part in rel_parts):
            continue
        ctype = ICON_TYPES.get(p.suffix.lower())
        if not ctype:
            continue
        try:
            if p.is_file() and p.stat().st_size <= ICON_MAX:
                return p, ctype
        except OSError:
            continue
    return None


def _entry_exists(ext_dir: Path, entry: str) -> bool:
    rel = entry.replace(".", "/")
    if (ext_dir / f"{rel}.py").is_file():
        return True
    if (ext_dir / rel / "__init__.py").is_file():
        return True
    # 允许 entry 直接写 "main.py"
    if entry.endswith(".py") and (ext_dir / entry).is_file():
        return True
    return False


def _rel(v):
    if not isinstance(v, str) or not v.strip():
        return None
    return v.strip().lstrip("/")
