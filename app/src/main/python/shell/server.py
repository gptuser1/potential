"""HTTP 路由。手写分发，不引框架——B2 的路径就那么多。

四类请求：
  /                         管理页
  /api/*                    内核 API
  /ext/<id>/                扩展静态资源
  /ext/<id>/api/*           扩展注册的 handler
"""

import json
import mimetypes
import re
import traceback
from pathlib import Path
from urllib.parse import parse_qs, unquote

from . import manifest as mf
from . import routes, views, watchdog
from .loader import kernel, STATE_INVALID, STATE_RUNNING, STATE_STOPPED

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("font/woff2", ".woff2")

NO_STORE = {
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}

# 完整界面用到 CSS inset（Chromium 87）和 flex gap（84），低于 87 只给
# /lite 降级页：原生专属操作留在 App 内，其余交给外部浏览器。
MIN_FULL_MAJOR = 87

# 不作为静态资源暴露的东西。data/ 是扩展的私有存储，源码也不该被前端读到——
# 所有扩展页共享同一个 origin，谁都能 fetch 别人的路径。
BLOCKED_DIRS = {"data", "__pycache__", ".backup", ".git"}
BLOCKED_SUFFIX = {".py", ".pyc", ".pyo", ".pyd"}


class Response:

    def __init__(self, status=200, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.status = status
        self.body = body
        self.ctype = ctype
        self.headers = dict(headers or {})


def json_response(obj, status=200) -> Response:
    body = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return Response(status, body, "application/json; charset=utf-8", NO_STORE)


def text_response(s, status=200) -> Response:
    return Response(status, s, "text/plain; charset=utf-8", NO_STORE)


def error(status, message, **extra) -> Response:
    return json_response({"ok": False, "error": message, **extra}, status)


# ---------------------------------------------------------------- 分发


def dispatch(method: str, raw_path: str, query: str, body: bytes, headers) -> Response:
    path = unquote(raw_path.split("?", 1)[0])
    parts = [p for p in path.split("/") if p]
    qs = parse_qs(query or "")

    try:
        if not parts:
            return _index(headers)
        if parts[0] == "lite":
            return _lite()
        if parts[0] == "api":
            return _api(method, parts[1:], qs, body, headers)
        if parts[0] == "ext":
            return _ext(method, parts[1:], qs, body, headers)
        if parts[0] == "shell":
            return _shell_asset(parts[1:])
        return error(404, f"没有这个路径：{path}")
    except Exception:
        tb = traceback.format_exc()
        try:
            kernel().exts
        except Exception:
            pass
        return Response(
            500,
            "# internal error\n\n" + tb,
            "text/plain; charset=utf-8",
            NO_STORE,
        )


def _chrome_major(headers) -> int:
    """从 UA 取 Chromium 主版本；取不到按 0 处理（测试 / curl 走完整页）。"""
    try:
        ua = headers.get("User-Agent", "") if headers else ""
    except Exception:
        ua = ""
    m = re.search(r"Chrome/(\d+)", ua or "")
    return int(m.group(1)) if m else 0


def _host_caps() -> dict:
    from . import platform as plat

    try:
        return plat.get().capabilities()
    except Exception:
        return {}


def _lite() -> Response:
    return Response(
        200,
        views.with_host_caps(views.lite_page(), _host_caps()),
        "text/html; charset=utf-8",
        NO_STORE,
    )


def _index(headers=None) -> Response:
    major = _chrome_major(headers)
    if major and major < MIN_FULL_MAJOR:
        # 用重定向而不是直接返回：App 侧要靠 /lite 这个 URL 记住降级状态，
        # 这样通知/扩展入口才会改走外部浏览器，而不是把扩展页塞进旧内核。
        return Response(
            302,
            "",
            "text/plain; charset=utf-8",
            dict(NO_STORE, Location="/lite"),
        )

    k = kernel()
    from . import theme

    # CSS 内联进首屏；清单随 payload 给前端做选择器（load() 重取也带着）。
    theme_css = "".join(
        '<style data-skin="%s" disabled>%s</style>' % (
            _esc_attr(t["id"]), t["css"]
        )
        for t in theme.collect(k)
    )
    return Response(
        200,
        views.with_host_caps(
            views.manage_page(_ext_payload(k), kernel_version=_ver(), theme_css=theme_css),
            _host_caps(),
        ),
        "text/html; charset=utf-8",
        NO_STORE,
    )


def _esc_attr(value: str) -> str:
    return (
        str(value).replace("&", "&amp;").replace('"', "&quot;")
        .replace("<", "&lt;").replace(">", "&gt;")
    )


def _ver() -> str:
    from . import loader

    return loader.KERNEL_VERSION


# ---------------------------------------------------------------- 内核 API


def _api(method, parts, qs, body, headers) -> Response:
    k = kernel()

    if not parts:
        return error(404, "缺少 API 名称")

    # /api/state
    if parts == ["state"]:
        return json_response({"ok": True, **_state()})

    # /api/ports
    if parts == ["ports"]:
        from . import ports

        return json_response({"ok": True, **ports.get().stats()})

    # /api/tasks
    if parts == ["tasks"]:
        from . import sched

        return json_response({"ok": True, "jobs": sched.get().list()})

    # /api/settings   全局开关与单扩展禁用
    if parts == ["settings"]:
        from . import settings

        if method == "GET":
            return json_response({"ok": True, "settings": settings.get()})
        if method == "POST":
            body_json = _body_json(body)
            if not isinstance(body_json, dict):
                return error(400, "请求体必须是对象")
            if "extensionsEnabled" in body_json:
                value = body_json["extensionsEnabled"]
                if not isinstance(value, bool):
                    return error(400, "extensionsEnabled 必须是布尔值")
                _set_global(k, value)
            tunables = {
                key: body_json[key]
                for key in settings.TUNABLES
                if key in body_json
            }
            if tunables:
                try:
                    settings.set_tunables(tunables)
                except ValueError as e:
                    return error(400, str(e))
                if "watchdogTimeout" in tunables:
                    watchdog.get().set_timeout(settings.get()["watchdogTimeout"])
            if "ui" in body_json:
                try:
                    settings.set_ui(body_json["ui"])
                except ValueError as e:
                    return error(400, str(e))
            return json_response(_ext_payload(k))
        return error(405, "只支持 GET / POST")

    # /api/backup   生成全量备份（返回落盘路径）
    if parts == ["backup"] and method == "POST":
        from . import backup

        try:
            return json_response(backup.create(k))
        except backup.BackupError_ as e:
            return json_response({"ok": False, "error": str(e)}, 400)

    # /api/restore  用备份 zip 整份恢复
    if parts == ["restore"] and method == "POST":
        from . import backup

        filename = (headers.get("X-Filename") if headers else None) or "backup.zip"
        try:
            return json_response(backup.restore_from_bytes(k, filename, body))
        except backup.BackupError_ as e:
            return json_response({"ok": False, "error": str(e)}, 400)

    # /api/storage
    if parts[:1] == ["storage"]:
        from . import storage

        if len(parts) == 1 and method == "GET":
            return json_response(storage.overview(k))

        if parts == ["storage", "clear"] and method == "POST":
            what = str((_body_json(body) or {}).get("what") or "")
            if what == "tmp":
                return json_response(storage.clear_tmp(k))
            if what == "logs":
                return json_response(storage.clear_logs(k))
            if what == "backups":
                return json_response(storage.clear_backups(k))
            if what == "orphans":
                return json_response(storage.clear_orphans(k))
            if what == "pkgCache":
                return json_response(storage.clear_pkg_cache(k))
            if what == "appCache":
                return json_response(storage.clear_app_cache(k))
            if what == "caches":
                freed = 0
                for ext_id in list(k.exts):
                    freed += storage.clear_cache(k.exts[ext_id])["freed"]
                return json_response({"ok": True, "freed": freed, "what": "缓存"})
            return error(400, f"不认识的清理范围：{what or '(空)'}")

        return error(404, "只支持 GET /api/storage 与 POST /api/storage/clear")

    # /api/repo   远端扩展仓库
    if parts[:1] == ["repo"]:
        from . import importer, repo

        try:
            if len(parts) == 1 and method == "GET":
                return json_response(repo.state())

            if parts == ["repo", "config"] and method == "POST":
                body_json = _body_json(body)
                if not isinstance(body_json, dict):
                    return error(400, "请求体必须是对象")
                return json_response(
                    repo.set_config(
                        url=body_json.get("url"),
                        branch=body_json.get("branch"),
                        mirror=body_json.get("mirror"),
                        source=body_json.get("source"),
                    )
                )

            if parts == ["repo", "refresh"] and method == "POST":
                return json_response(repo.refresh())

            if parts == ["repo", "install"] and method == "POST":
                body_json = _body_json(body)
                if not isinstance(body_json, dict):
                    return error(400, "请求体必须是对象")
                res = repo.install(k, str(body_json.get("id") or ""))
                return json_response({**res, **_ext_payload(k)})

            return error(
                404, "只支持 GET /api/repo 与 POST config / refresh / install"
            )
        except repo.RepoError as e:
            return json_response({"ok": False, "error": str(e)}, e.status)
        except importer.ImportError_ as e:
            return json_response({"ok": False, "error": str(e)}, 400)

    # /api/mounts   命名挂载卷（用户授权的文件夹）
    if parts[:1] == ["mounts"]:
        from . import mount

        mgr = mount.get()
        if len(parts) == 1 and method == "GET":
            return json_response({"ok": True, "mounts": mgr.list()})
        if parts == ["mounts", "add"] and method == "POST":
            body_json = _body_json(body) or {}
            try:
                res = mgr.add(
                    body_json.get("name"), body_json.get("uri"),
                    body_json.get("mode", "ro"),
                )
            except (ValueError, TypeError) as e:
                return error(400, str(e))
            return json_response(res)
        if parts == ["mounts", "rename"] and method == "POST":
            body_json = _body_json(body) or {}
            try:
                return json_response(
                    mgr.rename(body_json.get("name"), body_json.get("to"))
                )
            except (ValueError, KeyError) as e:
                return error(400, f"重命名失败：{e}")
        if parts == ["mounts", "remove"] and method == "POST":
            body_json = _body_json(body) or {}
            return json_response(mgr.remove(body_json.get("name")))
        if parts == ["mounts", "mode"] and method == "POST":
            body_json = _body_json(body) or {}
            try:
                return json_response(
                    mgr.set_mode(body_json.get("name"), body_json.get("mode"))
                )
            except (ValueError, KeyError) as e:
                return error(400, f"没有这个卷或模式非法：{e}")
        return error(404, "只支持 GET /api/mounts 与 add / remove / mode / rename")

    # /api/pkgs   运行时 pip 包管理（只有嵌入式宿主才有）
    if parts[:1] == ["pkgs"]:
        if not _host_caps().get("pkgs"):
            return error(404, "当前宿主不支持运行时包")
        from . import pkgmgr

        if len(parts) == 1 and method == "GET":
            return json_response(pkgmgr.status())
        if parts == ["pkgs", "diagnose"] and method == "GET":
            return json_response(pkgmgr.diagnose())
        if parts == ["pkgs", "catalog"] and method == "GET":
            return json_response(pkgmgr.catalog())
        if parts == ["pkgs", "catalog", "refresh"] and method == "POST":
            return json_response(pkgmgr.refresh_catalog())
        if parts == ["pkgs", "config"] and method == "GET":
            return json_response(pkgmgr.config_state())
        if parts == ["pkgs", "config"] and method == "POST":
            body_json = _body_json(body) or {}
            try:
                return json_response(pkgmgr.set_config(
                    index=body_json.get("index"),
                    gh_proxy=body_json.get("ghProxy"),
                ))
            except pkgmgr.ConfigError as e:
                return json_response({"ok": False, "error": str(e)}, e.status)
        if parts == ["pkgs", "status"] and method == "GET":
            return json_response(pkgmgr.status())
        if parts == ["pkgs", "clear-cache"] and method == "POST":
            return json_response(pkgmgr.clear_cache())
        if parts == ["pkgs", "clear-log"] and method == "POST":
            return json_response(pkgmgr.clear_log())
        # 安装/移除/重置是阻塞操作：丢后台线程，前端轮询 status。
        if parts in (["pkgs", "add"], ["pkgs", "remove"], ["pkgs", "reset"]) \
                and method == "POST":
            body_json = _body_json(body) or {}
            specs = body_json.get("specs", [])
            if parts == ["pkgs", "add"]:
                specs, err = pkgmgr.validate_specs(specs)
                if err:
                    return error(400, err)
                # add 会把新包并进现有集合再重建，不能直接用 install 覆盖。
                action = lambda: pkgmgr.add(specs)
            elif parts == ["pkgs", "remove"]:
                action = lambda: pkgmgr.remove(specs)
            else:
                action = lambda: pkgmgr.reset()
            import threading
            threading.Thread(
                target=action, daemon=True, name="pkg-install"
            ).start()
            return json_response({"ok": True, "started": True})
        return error(404, "只支持 GET /api/pkgs 与 add / remove / reset / status / diagnose / catalog / catalog/refresh / config / clear-cache / clear-log")

    # /api/topology
    if parts == ["topology"] and method == "GET":
        return json_response(_topology())

    # /api/exts
    if parts == ["exts"]:
        if method == "POST":
            k.scan()
        elif method != "GET":
            return error(405, "只支持 GET / POST")
        return json_response(_ext_payload(k))

    # /api/desktop   POST 保存拖出来的顺序与隐藏项
    if parts == ["desktop"]:
        from . import desktop

        if method == "POST":
            body_json = _body_json(body)
            if body_json is not None and not isinstance(body_json, dict):
                return error(400, "请求体必须是对象")
            d = body_json or {}
            desktop.save(order=d.get("order"), hidden=d.get("hidden"))
            return json_response(_ext_payload(k))
        if method == "GET":
            return json_response(_ext_payload(k))
        return error(405, "只支持 GET / POST")

    # /api/cards   桌面卡片：只问已经跑起来的扩展
    if parts == ["cards"] and method == "GET":
        return json_response({"ok": True, "cards": _cards(k)})

    # /api/exts/<id>   DELETE = 删除扩展（默认保留数据）
    if len(parts) == 2 and parts[0] == "exts" and method == "DELETE":
        from . import storage

        keep = (qs.get("keepData") or ["1"])[0] not in ("0", "false", "no")
        res = storage.delete_ext(k, parts[1], keep_data=keep)
        return json_response(res, 200 if res.get("ok") else 404)

    # /api/exts/refresh
    if parts == ["exts", "refresh"] and method == "POST":
        k.scan()
        return json_response(_ext_payload(k))

    # /api/exts/create  创建扩展（必须排在 /api/exts/<id> 前面）
    if parts == ["exts", "create"] and method == "POST":
        from . import importer

        body_json = _body_json(body)
        if not isinstance(body_json, dict):
            return error(400, "请求体必须是对象")
        try:
            res = importer.create_ext(
                k,
                str(body_json.get("id") or ""),
                str(body_json.get("name") or ""),
                description=str(body_json.get("description") or ""),
                color=str(body_json.get("color") or ""),
                permissions=body_json.get("permissions"),
                main_text=body_json.get("main"),
                web_text=body_json.get("html"),
                with_web=body_json.get("web", True) is not False,
                card=body_json.get("card") is True,
            )
        except importer.ImportError_ as e:
            return json_response({"ok": False, "error": str(e)}, 400)
        return json_response({**res, **_ext_payload(k)})

    # /api/exts/<id>/<action>
    if len(parts) == 3 and parts[0] == "exts":
        ext_id, action = parts[1], parts[2]
        ext = k.get(ext_id)
        if ext is None:
            return error(404, f"没有扩展 {ext_id}")

        if action == "approve-core" and method == "POST":
            from . import coretrust

            m = ext.manifest or {}
            if m.get("type") != "core":
                return error(400, f"{ext_id} 不是内核级扩展")
            coretrust.approve(
                k, ext_id, m.get("version", ""), m.get("kernel", []), source="user"
            )
            k.reload(ext_id)
            ext = k.get(ext_id) or ext
            return json_response({"ok": True, "ext": ext.to_dict()})

        if action == "reload" and method == "POST":
            if _ext_disabled(ext_id):
                return error(409, f"{ext_id} 已被禁用，请先在管理页启用")
            k.reload(ext_id)
            return json_response({"ok": ext.state != STATE_INVALID, "ext": ext.to_dict()})

        if action == "load" and method == "POST":
            if _ext_disabled(ext_id):
                return error(409, f"{ext_id} 已被禁用，请先在管理页启用")
            k.load(ext_id)
            return json_response({"ok": True, "ext": ext.to_dict()})

        if action == "enable" and method == "POST":
            from . import pkgmgr, settings

            deps = (ext.manifest or {}).get("deps", []) if ext.manifest else []
            dep = pkgmgr.check_deps(deps)
            if not dep["ok"]:
                missing = dep["missing"] + dep["unknown"]
                return error(
                    409,
                    "缺少运行时库：" + "、".join(missing)
                    + "（请到 设置 → 运行时包 安装后再启用）",
                )
            settings.set_ext_enabled(ext_id, True)
            k.load(ext_id)
            return json_response(_ext_payload(k))

        if action == "disable" and method == "POST":
            from . import settings

            settings.set_ext_enabled(ext_id, False)
            k.unload(ext_id)
            return json_response(_ext_payload(k))

        if action == "file" and method in ("GET", "POST"):
            from . import importer

            try:
                if method == "GET":
                    rel = (qs.get("path") or [""])[0]
                    return json_response(importer.read_file(k, ext_id, rel))
                body_json = _body_json(body)
                if not isinstance(body_json, dict):
                    return error(400, "请求体必须是对象")
                return json_response(
                    importer.write_file(
                        k,
                        ext_id,
                        str(body_json.get("path") or ""),
                        body_json.get("text"),
                    )
                )
            except importer.ImportError_ as e:
                return json_response({"ok": False, "error": str(e)}, 400)

        if action == "backups" and method == "GET":
            from . import importer

            return json_response(
                {
                    "ok": True,
                    "id": ext_id,
                    "backups": importer.list_backups(k, ext_id),
                }
            )

        if action == "restore" and method == "POST":
            from . import importer

            body_json = _body_json(body) or {}
            try:
                res = importer.restore_backup(
                    k, ext_id, str(body_json.get("stamp") or "")
                )
            except importer.ImportError_ as e:
                return json_response({"ok": False, "error": str(e)}, 400)
            return json_response({**res, **_ext_payload(k)})

        if action == "unload" and method == "POST":
            k.unload(ext_id)
            return json_response({"ok": True, "ext": ext.to_dict()})

        if action == "logs" and method == "GET":
            return json_response(
                {
                    "ok": True,
                    "id": ext_id,
                    "text": ext.log.text(),
                    "lines": ext.log.tail(200),
                    "detail": ext.error_detail,
                }
            )

        if action == "logs.txt" and method == "GET":
            return text_response(ext.log.text())

        if action == "clear-logs" and method == "POST":
            ext.log.clear()
            return json_response({"ok": True})

        if action == "clear-cache" and method == "POST":
            from . import storage

            return json_response(storage.clear_cache(ext))

        if action == "clear-data" and method == "POST":
            from . import storage

            # 先下线：数据库连接还开着时删文件，空间不会立刻回来
            k.unload(ext_id)
            return json_response({**storage.clear_data(k, ext), "ext": ext.to_dict()})

        if action == "source" and method == "GET":
            return _source(ext)

        if action == "icon" and method == "GET":
            found = mf.icon_file(ext.path, ext.manifest or {})
            if not found:
                return error(404, "这个扩展没有图标")
            path, ctype = found
            try:
                return Response(200, path.read_bytes(), ctype, NO_STORE)
            except OSError as e:
                return error(500, f"读图标失败：{e.strerror}")

        return error(404, f"不认识的操作 {action}")

    if parts == ["import"] and method == "POST":
        from . import importer

        filename = (headers.get("X-Filename") if headers else None) or "upload.zip"
        try:
            result = importer.install_from_bytes(k, filename, body)
        except importer.ImportError_ as e:
            return json_response({"ok": False, "error": str(e)}, 400)
        return json_response(result)

    # 内核级扩展确认后的第二步：用一次性 token 取回暂存 zip 并强制安装
    if parts == ["import", "confirm"] and method == "POST":
        from . import importer

        body_json = _body_json(body) or {}
        got = importer.take_pending(k, str(body_json.get("token") or ""))
        if not got:
            return json_response({"ok": False, "error": "确认已失效，请重新导入"}, 400)
        filename, data = got
        try:
            result = importer.install_from_bytes(k, filename, data, confirm=True)
        except importer.ImportError_ as e:
            return json_response({"ok": False, "error": str(e)}, 400)
        return json_response(result)

    return error(404, "不认识的 API 路径")


def _body_json(body):
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _ext_payload(k) -> dict:
    """扩展列表 + 桌面布局。两者永远一起变，分两个请求只会让前端错位。"""
    from . import desktop, mount, pkgmgr, settings

    exts = k.list_exts()
    conf = settings.get() if settings.ready() else {
        "extensionsEnabled": True,
        "disabled": [],
        "pausedRunning": [],
        "watchdogTimeout": 5,
        "cardRefresh": 15,
        "httpTimeout": 15,
            "ui": {
                "theme": "dark", "view": "grid", "density": "normal",
                "font": "normal", "accent": "#4C8DFF", "cards": True,
                "collapsed": [], "skin": "",
            },
    }
    disabled = set(conf["disabled"])
    for e in exts:
        # 依赖状态：所有扩展都算一遍，未加载的也能在管理页看到"缺库"提示。
        # 已加载（running）的用 loader 里那次结果，其余现算，保证装完库刷新即更新。
        deps = e.get("deps", [])
        dep = e.get("depsState")
        if not dep or not dep.get("ok"):
            dep = pkgmgr.check_deps(deps)
        e["depsState"] = dep
        deps_ok = dep["ok"]
        # enabled 是「现在允许它跑」：全局关了就是全 false，但列表仍然返回，
        # 管理页要能看到并操作它们。依赖不满足时强制视为禁用（不可启用）。
        e["depsOk"] = deps_ok
        e["enabled"] = (
            bool(conf["extensionsEnabled"]) and e["id"] not in disabled and deps_ok
        )
        if e.get("type") == "core":
            from . import coretrust

            e["coreTrusted"] = coretrust.is_trusted(k, k.get(e["id"]))
    order, hidden = desktop.layout([e["id"] for e in exts])
    # 管理页 slot：core 扩展在 manifest.settings 里声明的设置子页。
    # 内核只管展示与装载，页面内容完全由扩展自己的 web 文件提供。
    slots = []
    for e in exts:
        s = e.get("settings")
        if not s:
            continue
        slots.append({
            "id": s["id"],
            "title": s["title"],
            "icon": s.get("icon", ""),
            "note": s.get("note", ""),
            "order": s.get("order", 100),
            "extId": e["id"],
            "url": "/ext/%s/%s" % (e["id"], s["web"]),
            "state": e.get("state"),
            "enabled": e.get("enabled", False),
            "coreTrusted": e.get("coreTrusted", True),
        })
    slots.sort(key=lambda x: (x["order"], x["extId"], x["id"]))
    from . import theme
    themes = theme.collect(k)
    return {
        "ok": True,
        "exts": exts,
        "stats": k.stats(),
        "kernel": _ver(),
        "desktop": {"order": order, "hidden": hidden},
        "settings": conf,
        "settingsSlots": slots,
        # 主题清单随每次 payload 返回：load() 重取后选择器不会丢。
        # CSS 本体只在首屏注入，这里只带 id/name。
        "themes": [{"id": t["id"], "name": t["name"]} for t in themes],
        # 挂载卷摘要供设置页展示；treeUri 不返回给前端。
        "mounts": mount.get().list(),
        # 运行时包摘要（只给已装列表，状态细节走 /api/pkgs）。
        "pkgInstalled": pkgmgr.status().get("installed", []),
    }


def _ext_disabled(ext_id: str) -> bool:
    from . import settings

    return settings.ready() and not settings.is_ext_enabled(ext_id)


def _global_on() -> bool:
    from . import settings

    return not settings.ready() or settings.enabled()


def _set_global(k, value: bool) -> None:
    """总开关。关闭时先记住在跑谁，再全部下线；打开时按快照恢复。"""
    from . import settings

    if not value:
        running = k.running_ids()
        for ext_id in running:
            k.unload(ext_id)
        settings.set_global(False, running=running)
        k.log.info(f"扩展总开关关闭，下线 {len(running)} 个")
        return

    paused = settings.get()["pausedRunning"]
    settings.set_global(True)
    for ext_id in paused:
        if k.get(ext_id) is not None:
            k.load(ext_id)
    k.log.info(f"扩展总开关打开，恢复 {len(paused)} 个")


def _cards(k) -> list:
    """桌面上的小卡。

    只问已经跑起来的扩展：桌面不该为了显示一行数字，把十几个扩展全拉起来。
    没跑的照样返回一行，带上 state，前端显示成灰色占位。
    """
    from . import desktop

    order, _hidden = desktop.layout(list(k.exts))
    out = []
    for ext_id in order:
        ext = k.exts.get(ext_id)
        if ext is None or _ext_disabled(ext_id):
            continue
        m = ext.manifest or {}
        path = (m.get("desktop") or {}).get("card")
        if not path:
            continue

        row = {
            "id": ext.id,
            "name": m.get("name", ext.id),
            "color": m.get("color", "#4C8DFF"),
            "state": ext.state,
            "path": path,
        }
        if ext.state != STATE_RUNNING or ext.ctx is None:
            out.append(row)
            continue

        try:
            handler, params = ext.ctx.route.match("GET", path)
            if handler is None:
                row["error"] = f"没有注册 {path}"
            else:
                data = watchdog.call(
                    ext.id,
                    lambda: routes.call(handler, params, {}, None, b"", {}, "GET", path),
                    what=f"card {path}",
                )
                if isinstance(data, dict):
                    for key in ("value", "hint", "title"):
                        if key in data:
                            row[key] = data[key]
                elif data is not None:
                    row["value"] = str(data)
        except watchdog.CallTimeout:
            row["error"] = "卡片调用超时，扩展已停止"
        except Exception as e:
            row["error"] = f"{type(e).__name__}: {e}"
        out.append(row)
    return out


def _topology() -> dict:
    """当前通信拓扑。管理页只渲染，不做判断。"""
    from . import bus, service, store

    svc = service.optional()
    b = bus.optional()
    st = store.optional()
    return {
        "ok": True,
        "services": svc.list() if svc else [],
        "subscriptions": b.topology() if b else [],
        "bus": b.stats() if b else {},
        "store": st.usage() if st else {"keys": 0, "bytes": 0, "owners": []},
    }


def _state() -> dict:
    from . import loader, ports, sched

    k = kernel()
    return {
        "kernel": loader.KERNEL_VERSION,
        "py": _py(),
        "platform": _platform(),
        "stats": k.stats(),
        "ports": ports.get().stats(),
        "tasks": sched.get().count(),
        "watchdog": watchdog.stats(),
        "uptime": round(_now() - k.started_at, 1),
    }


def _py() -> str:
    import platform

    return platform.python_version()


def _platform() -> str:
    import sys

    return sys.platform


def _now() -> float:
    import time

    return time.time()


def _source(ext) -> Response:
    main = ext.path / f"{ext.manifest['entry'].replace('.', '/')}.py"
    try:
        return text_response(main.read_text(encoding="utf-8"))
    except OSError as e:
        return error(404, f"读不到 {main.name}：{e.strerror}")


# ---------------------------------------------------------------- 扩展


def _ext(method, parts, qs, body, headers) -> Response:
    if not parts:
        return error(404, "缺少扩展 id")

    k = kernel()
    ext_id = parts[0]
    rest = parts[1:]

    known = k.get(ext_id)
    if known is not None and _ext_disabled(ext_id):
        return Response(
            403,
            views.disabled_page(
                ext_id,
                (known.manifest or {}).get("name", ext_id),
                global_off=not _global_on(),
            ),
            "text/html; charset=utf-8",
            NO_STORE,
        )

    ext = k.ensure_loaded(ext_id)
    if ext is None:
        return Response(
            404,
            views.not_found_page(ext_id),
            "text/html; charset=utf-8",
            NO_STORE,
        )

    if ext.state == STATE_INVALID:
        return Response(
            503,
            views.broken_page(ext_id, ext.error or "清单不合法"),
            "text/html; charset=utf-8",
            NO_STORE,
        )

    if ext.state == STATE_STOPPED:
        return Response(
            503,
            views.stopped_page(ext_id, ext.error or "调用超时，扩展已停止"),
            "text/html; charset=utf-8",
            NO_STORE,
        )

    if ext.state == "error":
        return Response(
            503,
            views.broken_page(
                ext_id, ext.error or "加载失败", ext.error_detail or ""
            ),
            "text/html; charset=utf-8",
            NO_STORE,
        )

    # /ext/<id>/api/...
    if rest and rest[0] == "api":
        return _ext_api(k, ext, method, rest[1:], qs, body, headers)

    return _static(ext, rest, method)


def _ext_api(k, ext, method, rest, qs, body, headers) -> Response:
    if ext.state != "running":
        return json_response(
            {
                "ok": False,
                "error": ext.error or "扩展未运行",
                "state": ext.state,
            },
            503,
        )

    route_path = "/" + "/".join(rest)
    handler, params = ext.ctx.route.match(method, route_path)
    if handler is None:
        return error(404, f"{ext.id} 没有注册 {method} {route_path}")

    query = {key: values[0] for key, values in qs.items() if values}

    parsed = None
    if body:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed = None

    try:
        result = watchdog.call(
            ext.id,
            lambda: routes.call(
                handler, params, query, parsed, body, headers, method, route_path
            ),
            what=f"{method} {route_path}",
        )
    except watchdog.CallTimeout:
        # 504 而不是 500：调用没跑完，问题在扩展，不在路由表。
        # 监控线程已经在停这个扩展，页面刷新后会看到 stopped 的说明页。
        ext.log.error(
            f"调用超时被看门狗中断 {method} {route_path}，扩展已标记 stopped"
        )
        return json_response(
            {
                "ok": False,
                "error": (
                    f"调用超过 {watchdog.get().default_timeout:g}s，"
                    "扩展已被停止；可在管理页手动重新加载"
                ),
                "state": STATE_STOPPED,
                "timeout": True,
            },
            504,
        )
    except TypeError as e:
        # 参数接线错误要说清楚是哪个参数，否则扩展作者只能猜
        tb = traceback.format_exc()
        ext.log.error(f"handler 参数不匹配 {method} {route_path}\n{tb}")
        return json_response(
            {"ok": False, "error": f"参数不匹配：{e}"}, 500
        )
    except Exception as e:
        tb = traceback.format_exc()
        ext.log.error(f"handler 抛出异常 {method} {route_path}\n{tb}")
        return json_response(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, 500
        )

    if isinstance(result, Response):
        return result
    if isinstance(result, tuple) and len(result) == 2:
        status, payload = result
        if isinstance(payload, (dict, list)):
            return json_response(payload, status)
        return Response(status, str(payload), "text/plain; charset=utf-8", NO_STORE)
    if isinstance(result, (dict, list)):
        return json_response(result)
    if result is None:
        return json_response({"ok": True})
    return text_response(str(result))


def _static(ext, rest, method) -> Response:
    if method not in ("GET", "HEAD"):
        return error(405, "静态资源只支持 GET")

    rel = "/".join(rest)
    if not rel:
        if not ext.web_entry:
            return Response(
                200,
                views.no_web_page(ext),
                "text/html; charset=utf-8",
                NO_STORE,
            )
        rel = ext.web_entry

    # 深链（快捷方式 / ctx.open 的 path）写的是页面路径。扩展的页面都在 web/ 下，
    # 但老写法带 web/ 前缀也得继续能用，所以按顺序试两个位置。
    tries = [rel]
    web_dir = str(Path(ext.web_entry).parent) if ext.web_entry else ""
    if rest and web_dir and web_dir not in (".", ""):
        tries.append(f"{web_dir}/{rel}")

    last = None
    for cand in tries:
        target, err = _locate(ext, cand)
        if err is None:
            return _serve(target)
        last = err
    return last


def _locate(ext, rel):
    """把相对路径解析成扩展目录内的真实文件。防穿越、防源码、防私有目录。"""
    if rel.endswith("/") or not Path(rel).suffix:
        if (ext.path / rel / "index.html").is_file():
            rel = (rel.rstrip("/") + "/index.html").lstrip("/")
        elif (ext.path / rel).is_dir():
            return None, error(404, f"{rel} 是个目录，但没有 index.html")

    root = ext.path.resolve()
    try:
        target = (ext.path / rel).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return None, error(403, "越界访问")

    if any(p in BLOCKED_DIRS for p in Path(rel).parts):
        return None, error(403, "该目录不对外提供")
    if target.suffix.lower() in BLOCKED_SUFFIX:
        return None, error(403, "源码不作为静态资源提供")
    if not target.is_file():
        return None, error(404, f"找不到 {rel}")
    return target, None


def _serve(target: Path) -> Response:
    ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
        ctype += "; charset=utf-8"
    try:
        body = target.read_bytes()
    except OSError as e:
        return error(500, f"读文件失败：{e.strerror}")
    if ctype.startswith("text/html"):
        from . import nav_assets
        body = nav_assets.inject(body.decode("utf-8", "replace")).encode("utf-8")
    return Response(200, body, ctype, NO_STORE)


# 内核自己的前端脚本（导航栈 + 手势），给桌面页与扩展页 <script src> 用
_SHELL_ASSETS = {
    "nav.js": ("application/javascript; charset=utf-8", "NAV_JS"),
    "gestures.js": ("application/javascript; charset=utf-8", "GESTURES_JS"),
}


def _shell_asset(parts):
    if parts == ["ui.css"]:
        # 管理页样式单独导出一份：core 扩展的设置子页（iframe 内文档）引入它
        # 就能复用当前设置页的字体、颜色与类，视觉不割裂。
        return Response(
            200, views.CSS.encode("utf-8"), "text/css; charset=utf-8", NO_STORE
        )
    if not parts or parts[0] not in _SHELL_ASSETS or len(parts) > 1:
        return error(404, "没有这个内核脚本")
    from . import nav_assets
    ctype, attr = _SHELL_ASSETS[parts[0]]
    return Response(200, getattr(nav_assets, attr).encode("utf-8"), ctype, NO_STORE)
