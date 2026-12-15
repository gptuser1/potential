"""从 zip 安装扩展。

手机上唯一的扩展投放入口。整个流程在 Python 侧完成，Kotlin 只负责把
用户在文件选择器里挑中的字节读出来——解压、校验、备份、替换都在这里，
好处是这些逻辑在 PC 上也能测。

zip 的形态允许两种：
  convert.zip  →  convert/manifest.json ...
  x.zip        →  manifest.json ...
（即：有一层与 id 同名的目录，或者直接是扩展内容）
"""

import ast
import html
import json
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from . import coretrust
from . import manifest as mf

MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_FILES = 3000
MAX_UNPACKED = 96 * 1024 * 1024
MAX_EDIT_BYTES = 512 * 1024
KEEP_BACKUPS = 10


class ImportError_(Exception):
    """导入失败，message 直接展示给用户。"""


def _tmp(kernel) -> str:
    """所有临时文件落在 filesDir/tmp，而不是系统 tempdir。

    Android 上 tempfile 的默认目录取决于 TMPDIR 有没有被设置，指向哪里
    不确定；用一个自己建的、启动时清空的目录，删起来才说得清。
    """
    p = Path(kernel.tmp_dir)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(p)


def _pending_dir(kernel) -> Path:
    p = Path(_tmp(kernel)) / "pending"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _park_pending(kernel, filename: str, data: bytes, man: dict) -> str:
    """把待确认的 core zip 暂存到 tmp/pending，返回一次性 token。

    放 tmp 而不是长期目录：进程重启时 boot 会清空 tmp，未确认的暂存自动作废，
    不会留下可被复用的安装包。
    """
    token = uuid.uuid4().hex
    d = _pending_dir(kernel)
    (d / (token + ".zip")).write_bytes(data)
    (d / (token + ".json")).write_text(
        json.dumps({"filename": filename, "id": man["id"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return token


def take_pending(kernel, token: str):
    """取回并消费暂存的 zip，返回 (filename, data)；无效 token 返回 None。"""
    if not isinstance(token, str) or len(token) != 32:
        return None
    if any(c not in "0123456789abcdef" for c in token):
        return None
    d = _pending_dir(kernel)
    z, m = d / (token + ".zip"), d / (token + ".json")
    try:
        meta = json.loads(m.read_text(encoding="utf-8"))
        data = z.read_bytes()
    except (OSError, ValueError):
        return None
    finally:
        for p in (z, m):
            try:
                p.unlink()
            except OSError:
                pass
    return str(meta.get("filename") or "upload.zip"), data


def install_from_bytes(kernel, filename: str, data: bytes, confirm: bool = False) -> dict:
    if not data:
        raise ImportError_("文件是空的")
    if len(data) > MAX_ZIP_BYTES:
        raise ImportError_(f"zip 太大（{len(data) // 1048576} MB），上限 32 MB")
    if not filename.lower().endswith(".zip"):
        filename += ".zip"

    tmp_root = Path(tempfile.mkdtemp(prefix="import-", dir=_tmp(kernel)))
    try:
        archive = tmp_root / "src.zip"
        archive.write_bytes(data)

        with tempfile.TemporaryDirectory(prefix="unzip-", dir=_tmp(kernel)) as td:
            stage = Path(td)
            _extract(archive, stage)

            root = _locate_root(stage)
            if root is None:
                raise ImportError_("zip 里既没有 manifest.json，也没有含 manifest.json 的子目录")

            try:
                man = mf.parse(root, require_dir_name=False)
            except mf.ManifestError as e:
                raise ImportError_(f"清单不合法：{e.message}")

            ext_id = man["id"]

            # 内核级扩展：安装/更新（代码变了）必须经用户确认。未确认时暂存 zip
            # 并返回提示，前端确认后调 /api/import/confirm 用 token 取回继续。
            if man.get("type") == "core":
                if not confirm:
                    token = _park_pending(kernel, filename, data, man)
                    return {
                        "ok": False,
                        "need_confirm": True,
                        "token": token,
                        "core": {
                            "id": ext_id,
                            "name": man["name"],
                            "version": man["version"],
                            "kernel": man.get("kernel", []),
                            "source": "zip",
                        },
                        "message": "内核级扩展需要确认授权",
                    }
                # 先记授权再落盘，_install_dir 里的 reload 才会过信任门控。
                coretrust.approve(kernel, ext_id, man["version"],
                                  man.get("kernel", []), source="zip")

            if root.name != ext_id:
                # 名为 convert.zip 但里面是别的 id：以 manifest 为准，重命名
                renamed = stage / ext_id
                if renamed.exists():
                    shutil.rmtree(renamed, ignore_errors=True)
                if root == stage:
                    # 内容直接铺在解压根目录，没法把 stage 移进它自己，
                    # 只能反过来：新建一个以 id 命名的子目录，把内容搬进去
                    renamed.mkdir()
                    for item in list(stage.iterdir()):
                        if item == renamed:
                            continue
                        shutil.move(str(item), str(renamed / item.name))
                else:
                    shutil.move(str(root), str(renamed))
                root = renamed

            return _install_dir(kernel, ext_id, root, filename, man)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _extract(archive: Path, dest: Path):
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile:
        raise ImportError_("不是有效的 zip 文件（可能扩展名被改了）")

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise ImportError_(f"文件太多（{len(infos)} 个），上限 {MAX_FILES}")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise ImportError_("解压后超过 96 MB，不像是一个扩展")

        dest_root = dest.resolve()
        for info in infos:
            rel = Path(info.filename.replace("\\", "/"))
            if rel.is_absolute() or ".." in rel.parts:
                raise ImportError_(f"zip 里有非法路径：{info.filename}")
            if rel.parts and rel.parts[0] in ("__MACOSX",):
                continue

            target = (dest / rel).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError:
                raise ImportError_(f"zip 里有越界路径：{info.filename}")

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 64 * 1024)


def _locate_root(stage: Path):
    """找到真正的扩展根目录。"""
    if (stage / "manifest.json").is_file():
        return stage
    subs = [d for d in stage.iterdir() if d.is_dir() and not d.name.startswith(".")]
    if len(subs) == 1 and (subs[0] / "manifest.json").is_file():
        return subs[0]
    for d in subs:
        if (d / "manifest.json").is_file():
            return d
    return None


def _install_dir(kernel, ext_id: str, src: Path, filename: str, man: dict) -> dict:
    plugins = kernel.plugins_dir
    plugins.mkdir(parents=True, exist_ok=True)
    target = plugins / ext_id

    backup = None
    if target.exists():
        backup = _backup(kernel, ext_id)

    # data/ 不随包覆盖：扩展的私有数据属于用户，不属于 zip
    preserved = None
    if (target / "data").is_dir():
        preserved = Path(tempfile.mkdtemp(prefix="data-", dir=_tmp(kernel)))
        shutil.copytree(target / "data", preserved / "data")

    try:
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target)

        if preserved and (preserved / "data").is_dir():
            shutil.copytree(preserved / "data", target / "data", dirs_exist_ok=True)
    except OSError as e:
        if backup:
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(backup, target)
        raise ImportError_(f"写入失败：{e.strerror}，已回退到安装前状态")
    finally:
        if preserved:
            shutil.rmtree(preserved, ignore_errors=True)

    kernel.scan()
    ext = kernel.get(ext_id)
    if ext is not None:
        kernel.reload(ext_id)
        ext = kernel.get(ext_id)

    return {
        "ok": True,
        "id": ext_id,
        "name": man["name"],
        "version": man["version"],
        "message": f"已安装 {man['name']} {man['version']}",
        "backup": str(backup) if backup else None,
        "state": ext.state if ext else "unknown",
        "ext": ext.to_dict() if ext else None,
    }


def _backup(kernel, ext_id: str):
    """装之前留一份，装坏了能退回去。"""
    target = kernel.plugins_dir / ext_id
    dest = kernel.backup_dir / ext_id / _stamp()
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(target, dest, ignore=shutil.ignore_patterns("__pycache__"))
    except (OSError, shutil.Error):
        return None

    # 只留最近 KEEP_BACKUPS 份
    try:
        olds = sorted(
            (d for d in dest.parent.iterdir() if d.is_dir()), key=lambda p: p.name
        )
        for d in olds[:-KEEP_BACKUPS]:
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass
    return dest


def _stamp() -> str:
    """秒级时间戳加毫秒后缀：编辑器连续保存两次时不会撞进同一个目录。"""
    now = time.time()
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + \
        f"-{int(now * 1000) % 1000:03d}"


def list_backups(kernel, ext_id: str) -> list:
    root = kernel.backup_dir / ext_id
    if not root.is_dir():
        return []
    return sorted(
        (
            {
                "id": d.name,
                "path": str(d),
                "files": _count_files(d),
            }
            for d in root.iterdir()
            if d.is_dir()
        ),
        key=lambda x: x["id"],
        reverse=True,
    )


def _count_files(root: Path) -> int:
    n = 0
    try:
        for p in Path(root).rglob("*"):
            if p.is_file():
                n += 1
    except OSError:
        pass
    return n


def restore_backup(kernel, ext_id: str, stamp: str) -> dict:
    if not stamp or stamp in (".", "..") or "/" in stamp or "\\" in stamp:
        raise ImportError_("备份名不合法")
    src = kernel.backup_dir / ext_id / stamp
    try:
        src.resolve().relative_to(kernel.backup_dir.resolve())
    except (OSError, ValueError):
        raise ImportError_("备份名不合法")
    if not src.is_dir():
        raise ImportError_(f"找不到备份 {stamp}")
    target = kernel.plugins_dir / ext_id
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(src, target)
    kernel.scan()
    kernel.reload(ext_id)
    return {"ok": True, "message": f"已恢复到 {stamp}"}


# ---------------------------------------------------------------- 新建与编辑


def entry_rel(ext) -> str:
    """扩展入口文件在扩展目录里的相对路径。"""
    entry = (ext.manifest or {}).get("entry") or "main"
    if entry.endswith(".py"):
        return entry
    return entry.replace(".", "/") + ".py"


def editable_paths(ext) -> list:
    out = [entry_rel(ext), "manifest.json"]
    web = (ext.manifest or {}).get("web")
    if web:
        out.append(web)
    return [p for i, p in enumerate(out) if p not in out[:i]]


def _edit_target(ext, rel: str) -> Path:
    """把编辑器传来的路径钉死在入口 .py、清单和清单声明的页面上。

    不接受任意路径：管理页是给用户改代码的，不是文件管理器；
    限定这三个文件，越界与符号链接都没有可乘之机。
    """
    if rel not in editable_paths(ext):
        raise ImportError_(f"只能编辑 {('、'.join(editable_paths(ext)))}")
    root = ext.path.resolve()
    target = (ext.path / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ImportError_("路径越界")
    return target


def read_file(kernel, ext_id: str, rel: str) -> dict:
    ext = kernel.get(ext_id)
    if ext is None:
        raise ImportError_(f"没有扩展 {ext_id}")
    target = _edit_target(ext, rel)
    try:
        data = target.read_bytes()
    except OSError as e:
        raise ImportError_(f"读不到 {rel}：{e.strerror}")
    if len(data) > MAX_EDIT_BYTES:
        raise ImportError_(
            f"{rel} 有 {len(data) // 1024} KB，超过 {MAX_EDIT_BYTES // 1024} KB 上限"
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportError_(f"{rel} 不是 UTF-8 文本")
    return {
        "ok": True,
        "id": ext_id,
        "path": rel,
        "text": text,
        "bytes": len(data),
        "files": editable_paths(ext),
    }


def write_file(kernel, ext_id: str, rel: str, text: str) -> dict:
    ext = kernel.get(ext_id)
    if ext is None:
        raise ImportError_(f"没有扩展 {ext_id}")
    if not isinstance(text, str):
        raise ImportError_("内容必须是文本")
    size = len(text.encode("utf-8"))
    if size > MAX_EDIT_BYTES:
        raise ImportError_(
            f"内容有 {size // 1024} KB，超过 {MAX_EDIT_BYTES // 1024} KB 上限"
        )
    target = _edit_target(ext, rel)
    backup = _backup(kernel, ext_id)
    if backup is None:
        raise ImportError_("保存前备份失败，已放弃写入")

    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ImportError_(f"写入失败：{e.strerror}")

    kernel.scan()
    kernel.reload(ext_id)
    ext = kernel.get(ext_id)
    return {
        "ok": True,
        "id": ext_id,
        "path": rel,
        "backup": backup.name,
        "bytes": size,
        "ext": ext.to_dict() if ext else None,
    }


_NEW_WEB = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{name}</title>
<style>
html,body{{margin:0;height:100%;background:#0B0D10;color:#E8ECF2}}
body{{font:15px/1.6 -apple-system,"Noto Sans SC",system-ui,sans-serif;
  display:flex;flex-direction:column;justify-content:center;padding:30px 24px}}
h1{{font-size:20px;margin:0 0 6px}}
p{{color:#7F8B99;font-size:13px;margin:0 0 18px}}
pre{{background:#151A20;border:1px solid #252C35;border-radius:12px;
  padding:13px 15px;font:12px/1.7 ui-monospace,Menlo,monospace;color:#B9C4D0;
  white-space:pre-wrap;word-break:break-word}}
</style></head><body>
<h1>{name}</h1>
<p>这个页面是「创建扩展」生成的模板。</p>
<pre id="out">正在访问扩展 API…</pre>
<script>
fetch('api/info').then(r => r.json()).then(d =>
  document.getElementById('out').textContent = JSON.stringify(d, null, 2)
).catch(e => document.getElementById('out').textContent = '请求失败：' + e);
</script>
</body></html>"""

PERMS = ("net", "notify", "task", "port", "shared", "bus", "service")
MAX_DESC = 200


def _new_main(name_lit: str, card: bool = False) -> str:
    lines = [
        '"""Generated by Potential."""',
        "",
        "",
        "def setup(ctx):",
        "    def info():",
        f'        return {{"ok": True, "name": {name_lit}}}',
        "",
        '    ctx.route.get("/info", info)',
    ]
    if card:
        lines += [
            "",
            "    def card():",
            '        return {"value": "—", "hint": "桌面卡片"}',
            "",
            '    ctx.route.get("/card", card)',
        ]
    return "\n".join(lines) + "\n"


def _check_main(text: str) -> str:
    if not text.strip():
        raise ImportError_("main.py 不能为空")
    try:
        tree = ast.parse(text, filename="main.py")
    except SyntaxError as e:
        raise ImportError_(
            f"main.py 语法错误：第 {e.lineno} 行 {e.msg}"
        ) from None
    if not any(
        isinstance(node, ast.FunctionDef) and node.name == "setup"
        for node in tree.body
    ):
        raise ImportError_("main.py 必须定义顶层函数 setup(ctx)")
    return text


def _check_permissions(raw) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        raise ImportError_("permissions 必须是字符串数组")
    out = []
    for item in raw:
        p = item.strip()
        if p not in PERMS:
            raise ImportError_(
                f"不认识的权限：{p or '(空)'}；可用：{', '.join(PERMS)}"
            )
        if p not in out:
            out.append(p)
    return out


def create_ext(
    kernel,
    ext_id: str,
    name: str,
    description: str = "",
    color: str = "",
    permissions=None,
    main_text: str = None,
    web_text: str = None,
    with_web: bool = True,
    card: bool = False,
) -> dict:
    """创建扩展。默认按模板生成；创建向导会传入代码与页面。

    先做完全部校验再落盘，避免留下一个「建了一半」的目录。
    """
    ext_id = (ext_id or "").strip()
    name = (name or "").strip()
    if not mf.ID_RE.match(ext_id):
        raise ImportError_(
            "id 只能用小写字母、数字、连字符，须以字母或数字开头，最长 63"
        )
    if not name:
        raise ImportError_("名称不能为空")
    if len(name) > 40:
        raise ImportError_("名称最长 40 个字符")
    if any(ord(c) < 32 for c in name):
        raise ImportError_("名称不能含控制字符")

    description = str(description or "").strip()
    if len(description) > MAX_DESC:
        raise ImportError_(f"说明最长 {MAX_DESC} 个字符")
    if any(ord(c) < 32 and c not in "\n\t" for c in description):
        raise ImportError_("说明不能含控制字符")

    color = str(color or "").strip()
    if not mf.COLOR_RE.match(color):
        color = mf.DEFAULT_COLOR

    perms = _check_permissions(permissions)

    main = _new_main(json.dumps(name, ensure_ascii=False), card) if main_text is None else main_text
    if not isinstance(main, str):
        raise ImportError_("main.py 内容必须是文本")
    _check_main(main)
    if len(main.encode("utf-8")) > MAX_EDIT_BYTES:
        raise ImportError_("main.py 超过 512 KB 上限")

    page = None
    if with_web:
        page = _NEW_WEB.format(name=html.escape(name, quote=True)) if web_text is None else web_text
        if not isinstance(page, str):
            raise ImportError_("index.html 内容必须是文本")
        if not page.strip():
            raise ImportError_("index.html 不能为空")
        if len(page.encode("utf-8")) > MAX_EDIT_BYTES:
            raise ImportError_("index.html 超过 512 KB 上限")

    target = kernel.plugins_dir / ext_id
    if target.exists():
        raise ImportError_(f"已经有扩展 {ext_id} 了")

    try:
        target.mkdir(parents=True)
        manifest = {
            "id": ext_id,
            "name": name,
            "version": "1.0.0",
            "entry": "main",
            "permissions": perms,
        }
        if with_web:
            manifest["web"] = "web/index.html"
        if description:
            manifest["description"] = description
        manifest["color"] = color
        if card:
            manifest["desktop"] = {"card": "/card"}

        (target / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (target / "main.py").write_text(main, encoding="utf-8")
        if with_web:
            (target / "web").mkdir()
            (target / "web" / "index.html").write_text(page, encoding="utf-8")
    except OSError as e:
        shutil.rmtree(target, ignore_errors=True)
        raise ImportError_(f"创建失败：{e.strerror}")

    kernel.scan()
    ext = kernel.load(ext_id)
    return {
        "ok": True,
        "id": ext_id,
        "message": f"已创建 {name}",
        "ext": ext.to_dict() if ext else None,
    }


def install_json(kernel, filename: str, data: bytes) -> str:
    """给 Kotlin 侧用的入口：吞掉异常，永远返回一段可直接塞进 JS 的 JSON。"""
    try:
        return json.dumps(
            install_from_bytes(kernel, filename, data), ensure_ascii=False
        )
    except ImportError_ as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)
    except Exception as e:
        return json.dumps(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False
        )
