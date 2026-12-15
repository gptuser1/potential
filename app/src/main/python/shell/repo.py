"""远端扩展仓库。

仓库约定（默认 https://github.com/gptuser1/potential-extensions）：

    index.json           清单：扩展 id、版本、目录、需要的文件
    <path>/manifest.json 每个扩展一个目录
    <path>/main.py
    <path>/web/...

只下载清单里点名的扩展、点名的文件，不拉整仓。

GitHub 仓库支持手动选择线路：
  auto      直连 → jsDelivr → 内置镜像
  direct    只走 raw.githubusercontent.com
  jsdelivr  只走 jsDelivr
  mirror    只走配置的镜像
"""

import json
import os
import re
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

from . import importer, manifest as mf

DEFAULT_REPO = "https://github.com/gptuser1/potential-extensions"
DEFAULT_BRANCH = "main"
DEFAULT_SOURCE = "auto"
INDEX_NAME = "index.json"
MAX_INDEX = 2 * 1024 * 1024
MAX_FILE = 16 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_FILES = 1000
INDEX_TIMEOUT = (5, 12)
FILE_TIMEOUT = (8, 30)
UA = "Potential/0.7 (+extension-repo)"

# 按常见可用性排序。前面的失败会顺延到下一个，最后才直连。
MIRRORS = (
    "https://ghfast.top/",
    "https://ghproxy.cn/",
    "https://gh-proxy.com/",
    "https://gh-proxy.org/",
    "https://ghproxy.net/",
)

# jsDelivr 直接按 owner/repo@branch 取文件，不套 raw URL，单独拼候选。
JSDELIVR = (
    "cdn.jsdelivr.net",
    "fastly.jsdelivr.net",
    "gcore.jsdelivr.net",
)

_lock = threading.RLock()
_op_lock = threading.RLock()
_path = None
_cache_path = None
_log = None
_cfg = {"url": DEFAULT_REPO, "branch": DEFAULT_BRANCH, "mirror": "", "source": DEFAULT_SOURCE}
_cache = None
_active = None
_session = requests.Session()
_session.headers.update({
    "User-Agent": UA,
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
})


class RepoError(Exception):

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def init(data_dir, log=None) -> dict:
    global _path, _cache_path, _log
    base = Path(data_dir)
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _path = base / "repo.json"
    _cache_path = base / "repo-cache.json"
    _log = log
    _load()
    _load_cache()
    if log is not None:
        log.info(f"扩展仓库：{_cfg['url']} @ {_cfg['branch']}")
    return state()


# ---------------------------------------------------------------- 配置


def _load():
    global _cfg
    raw = _read_json(_path)
    cfg = {
        "url": DEFAULT_REPO,
        "branch": DEFAULT_BRANCH,
        "mirror": "",
        "source": DEFAULT_SOURCE,
    }
    if isinstance(raw, dict):
        try:
            url = _clean_repo(str(raw.get("url") or ""), fallback="")
            branch = _clean_branch(str(raw.get("branch") or ""), fallback="")
            mirror = _clean_mirror(str(raw.get("mirror") or ""), fallback="")
            source = _clean_source(str(raw.get("source") or ""), fallback=DEFAULT_SOURCE)
            if not raw.get("source") and mirror:
                # 旧配置只有自定义镜像时，继续把它当作显式线路
                source = "mirror"
        except RepoError:
            url = branch = ""
            mirror = None
            source = DEFAULT_SOURCE
        if url:
            cfg["url"] = url
        if branch:
            cfg["branch"] = branch
        if mirror is not None:
            cfg["mirror"] = mirror
        if source:
            cfg["source"] = source
    _cfg = cfg


def _load_cache():
    global _cache
    raw = _read_json(_cache_path)
    if not isinstance(raw, dict):
        _cache = None
        return
    index = raw.get("index")
    if not isinstance(index, dict) or not isinstance(index.get("extensions"), list):
        _cache = None
        return
    _cache = {
        "repo": str(raw.get("repo") or ""),
        "branch": str(raw.get("branch") or ""),
        "at": int(raw.get("at") or 0),
        "source": str(raw.get("source") or ""),
        "index": index,
    }


def _read_json(path):
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _clean_repo(value, fallback=DEFAULT_REPO):
    s = (value or "").strip().rstrip("/")
    if s.endswith(".git"):
        s = s[:-4].rstrip("/")
    if not s:
        return fallback
    p = urlparse(s)
    if p.scheme not in ("https", "http") or not p.hostname:
        raise RepoError("仓库地址必须是 http(s) URL", 400)
    if p.scheme == "http" and p.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise RepoError("仓库地址必须使用 https（本机调试除外）", 400)
    if p.query or p.fragment:
        raise RepoError("仓库地址不要带查询串或片段", 400)
    return s


def _clean_branch(value, fallback=DEFAULT_BRANCH):
    s = (value or "").strip()
    if not s:
        return fallback
    if not re.match(r"^[A-Za-z0-9._-]{1,64}$", s) or ".." in s:
        raise RepoError("分支名不合法", 400)
    return s


def _clean_mirror(value, fallback=""):
    s = (value or "").strip()
    if not s:
        return fallback
    if len(s) > 300 or any(c.isspace() for c in s):
        raise RepoError("镜像地址不合法", 400)
    if "{url}" not in s:
        s = s.rstrip("/") + "/"
    probe = s.replace("{url}", "https://example.com/x")
    p = urlparse(probe)
    if p.scheme != "https" or not p.hostname:
        raise RepoError("镜像必须是 https 地址，可含 {url} 占位符", 400)
    return s


def _clean_source(value, fallback=DEFAULT_SOURCE):
    s = (value or "").strip()
    if not s:
        return fallback
    if s not in ("auto", "direct", "jsdelivr", "mirror"):
        raise RepoError("更新线路不合法", 400)
    return s


def get_config() -> dict:
    with _lock:
        return dict(_cfg)


def _source_options() -> list:
    out = [
        {"value": "auto", "name": "自动（直连优先）"},
        {"value": "direct", "name": "直连 GitHub"},
        {"value": "jsdelivr", "name": "jsDelivr"},
    ]
    for m in MIRRORS:
        host = urlparse(m).hostname or m
        out.append({"value": m, "name": host})
    out.append({"value": "custom", "name": "自定义镜像"})
    return out


def state() -> dict:
    with _lock:
        cfg = dict(_cfg)
        cache = _cache
        fresh = bool(
            cache
            and cache.get("repo") == cfg["url"]
            and cache.get("branch") == cfg["branch"]
        )
        return {
            "ok": True,
            "config": cfg,
            "defaultRepo": DEFAULT_REPO,
            "defaultBranch": DEFAULT_BRANCH,
            "defaultSource": DEFAULT_SOURCE,
            "sources": _source_options(),
            "mirrors": list(MIRRORS),
            "jsdelivr": list(JSDELIVR),
            "cache": {
                "ready": bool(cache and fresh),
                "at": cache["at"] if cache else 0,
                "source": cache.get("source", "") if cache and fresh else "",
                "index": cache["index"] if cache and fresh else None,
            },
        }


def set_config(url=None, branch=None, mirror=None, source=None) -> dict:
    global _cfg, _cache, _active
    with _lock:
        cfg = dict(_cfg)
        if url is not None:
            cfg["url"] = _clean_repo(str(url))
        if branch is not None:
            cfg["branch"] = _clean_branch(str(branch))
        if mirror is not None:
            cfg["mirror"] = _clean_mirror(str(mirror))
            if source is None:
                # 兼容旧客户端：只改镜像时自动切到 mirror
                cfg["source"] = "mirror" if cfg["mirror"] else "auto"
        if source is not None:
            value = str(source).strip()
            if value.startswith("https://"):
                cfg["source"] = "mirror"
                cfg["mirror"] = _clean_mirror(value)
            else:
                cfg["source"] = _clean_source(value)
        if cfg["source"] == "mirror" and not cfg["mirror"]:
            cfg["source"] = "auto"
        changed = (
            cfg["url"] != _cfg["url"]
            or cfg["branch"] != _cfg["branch"]
            or cfg["mirror"] != _cfg["mirror"]
            or cfg["source"] != _cfg["source"]
        )
        _cfg = cfg
        _persist()
        if changed:
            _cache = None
            _active = None
            _remove(_cache_path)
    return state()


def _persist():
    if _path is None:
        return
    try:
        tmp = _path.with_name("repo.json.tmp")
        tmp.write_text(json.dumps(_cfg, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _path)
    except OSError:
        pass


def _persist_cache():
    if _cache_path is None or _cache is None:
        return
    try:
        tmp = _cache_path.with_name("repo-cache.json.tmp")
        tmp.write_text(
            json.dumps(_cache, ensure_ascii=False), encoding="utf-8"
        )
        os.replace(tmp, _cache_path)
    except OSError:
        pass


def _remove(path):
    if path is None:
        return
    try:
        path.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- URL


def _github_parts(url: str):
    p = urlparse(url)
    if p.hostname not in ("github.com", "www.github.com"):
        return None
    parts = [x for x in p.path.split("/") if x]
    if len(parts) != 2:
        return None
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return owner, repo


def _raw_base() -> str:
    cfg = get_config()
    gh = _github_parts(cfg["url"])
    if gh:
        return (
            f"https://raw.githubusercontent.com/{gh[0]}/{gh[1]}/"
            f"{cfg['branch']}/"
        )
    return cfg["url"].rstrip("/") + "/"


def _apply_mirror(mirror: str, raw: str) -> str:
    if "{url}" in mirror:
        return mirror.replace("{url}", raw)
    return mirror.rstrip("/") + "/" + raw


def _jsdelivr_urls(raw: str) -> list:
    cfg = get_config()
    gh = _github_parts(cfg["url"])
    base = _raw_base()
    if not gh or not raw.startswith(base):
        return []
    rel = raw[len(base):]
    return [
        f"https://{host}/gh/{gh[0]}/{gh[1]}@{cfg['branch']}/{rel}"
        for host in JSDELIVR
    ]


def _candidates(raw: str, use_active=True) -> list:
    cfg = get_config()
    if not _github_parts(cfg["url"]):
        return [raw]

    js = _jsdelivr_urls(raw)
    custom = [_apply_mirror(cfg["mirror"], raw)] if cfg["mirror"] else []
    gh = [m + raw for m in MIRRORS]
    source = cfg["source"]
    if source == "direct":
        out = [raw]
    elif source == "jsdelivr":
        out = js
    elif source == "mirror":
        out = custom or [raw]
    else:
        # 自动：直连 → jsDelivr → 内置镜像
        out = [raw] + js + gh

    seen = []
    for u in out:
        if u not in seen:
            seen.append(u)
    if use_active:
        # 顺序：测速最优 → 上次成功的记忆 → 直连 → jsDelivr → 内置镜像。
        # 两者都只在下载文件时生效；刷新 index 用 use_active=False 保持基准行为。
        best = _service_best_mirror()
        if best:
            hot = _apply_mirror(best, raw)
            if hot in seen:
                seen.remove(hot)
            seen.insert(0, hot)
        if _active:
            kind, value = _active
            head = []
            if kind == "prefix":
                head = [u for u in seen if u.startswith(value)]
            else:
                base = _raw_base()
                if raw.startswith(base):
                    hot = value + raw[len(base):]
                    head = [hot] if hot in seen else []
            seen = head + [u for u in seen if u not in head]
    return seen


def _remember(used: str, raw: str) -> None:
    """记住这次成功的完整地址前缀，后续文件直接从同一个源取。"""
    global _active
    base = _raw_base()
    if not raw.startswith(base):
        return
    rel = raw[len(base):]
    if used.endswith("/" + rel):
        _active = ("base", used[: -len(rel)])


def _service_best_mirror():
    """弱依赖取测速扩展的最优镜像前缀；任何环节拿不到都返回 None。

    gh-mirror-bench 是可选扩展：没装、没测过、服务未注册、返回值异常，
    都静默降级到内置线路，不影响仓库下载。用 service.optional() 而非 get()，
    因为 bootstrap 里 service.init() 晚于 repo.init()，且内核侧的下载可能发生在
    service 尚未初始化的早期（如沙箱直调 repo.refresh()）。
    """
    try:
        from . import service
        svc = service.optional()
        if svc is None:
            return None
        res = svc.call("gh-mirror-bench.mirror", "best")
        if not isinstance(res, dict) or not res.get("ok"):
            return None
        mirror = res.get("mirror")
        if not isinstance(mirror, str) or not mirror:
            return None
        return _clean_mirror(mirror, fallback="")
    except Exception:
        # ServiceNotFound / ServiceError / 初始化时序问题：一律走现有逻辑
        return None


def _bust(url: str) -> str:
    return url + ("&" if "?" in url else "?") + "_=" + str(int(time.time() * 1000))


def _fetch(raw: str, limit: int, timeout, bust=False, use_active=True) -> tuple:
    errors = []
    for url in _candidates(raw, use_active=use_active):
        target = _bust(url) if bust else url
        try:
            data = _download(target, limit, timeout)
            _remember(url, raw)
            return data, url
        except RepoError as e:
            errors.append((url, e))
            if _log:
                _log.warn(f"仓库源失败 {url}: {e}")

    parts = []
    for url, e in errors[:4]:
        host = urlparse(url).hostname or url
        parts.append(f"{host}: {e}")
    if len(errors) > 4:
        parts.append(f"另 {len(errors) - 4} 个源失败")
    detail = "；".join(parts) or "没有可用的下载源"
    raise RepoError(f"下载失败（已尝试 {len(errors)} 个源）：{detail}")


def _download(url: str, limit: int, timeout) -> bytes:
    try:
        r = _session.get(url, timeout=timeout, stream=True, allow_redirects=True)
    except requests.Timeout:
        raise RepoError("连接超时")
    except requests.RequestException as e:
        raise RepoError(f"{type(e).__name__}")

    with r:
        if r.status_code != 200:
            raise RepoError(f"HTTP {r.status_code}")
        buf = bytearray()
        try:
            for chunk in r.iter_content(64 * 1024):
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) > limit:
                    raise RepoError(f"文件超过 {limit // 1048576} MB 上限")
        except requests.RequestException as e:
            raise RepoError(f"读取中断：{type(e).__name__}")
        return bytes(buf)


def _url_for(rel: str) -> str:
    return _raw_base() + quote(rel, safe="/")


# ---------------------------------------------------------------- 清单


def refresh() -> dict:
    with _op_lock:
        return _refresh_locked()


def _refresh_locked() -> dict:
    raw = _url_for(INDEX_NAME)
    data, used = _fetch(raw, MAX_INDEX, INDEX_TIMEOUT, bust=True, use_active=False)
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RepoError("index.json 不是合法的 UTF-8 JSON", 400)

    index = _normalise(parsed)
    cfg = get_config()
    global _cache
    _cache = {
        "repo": cfg["url"],
        "branch": cfg["branch"],
        "at": int(time.time()),
        "source": used,
        "index": index,
    }
    _persist_cache()
    if _log:
        _log.info(
            f"仓库清单：{len(index['extensions'])} 个扩展，来源 {urlparse(used).hostname}"
        )
    return {
        "ok": True,
        "index": index,
        "at": _cache["at"],
        "source": used,
        "config": cfg,
    }


def _normalise(raw) -> dict:
    if isinstance(raw, list):
        items = raw
        meta = {}
    elif isinstance(raw, dict) and isinstance(raw.get("extensions"), list):
        items = raw["extensions"]
        meta = raw
    else:
        raise RepoError("index.json 缺少 extensions 数组", 400)

    out = []
    seen = set()
    for item in items:
        try:
            entry = _entry(item)
        except RepoError as e:
            if _log:
                _log.warn(f"仓库清单跳过一项：{e}")
            continue
        if entry["id"] in seen:
            if _log:
                _log.warn(f"仓库清单跳过重复 id：{entry['id']}")
            continue
        seen.add(entry["id"])
        out.append(entry)

    if items and not out:
        raise RepoError("index.json 里没有可用的扩展条目", 400)
    return {
        "schema": int(meta.get("schema") or 1),
        "name": str(meta.get("name") or "扩展仓库"),
        "updated": str(meta.get("updated") or ""),
        "extensions": out,
    }


def _entry(raw) -> dict:
    if not isinstance(raw, dict):
        raise RepoError("条目不是对象")
    ext_id = str(raw.get("id") or "").strip()
    if not mf.ID_RE.match(ext_id):
        raise RepoError(f"id 不合法：{ext_id or '(空)'}")

    name = str(raw.get("name") or ext_id).strip()
    if not name or len(name) > 80:
        raise RepoError(f"{ext_id} 的名称不合法")
    version = str(raw.get("version") or "").strip()
    if not version:
        raise RepoError(f"{ext_id} 缺少 version")

    path = _safe_rel(raw.get("path") or ext_id, f"{ext_id} 的 path")
    files = raw.get("files")
    if not isinstance(files, list) or not files:
        raise RepoError(f"{ext_id} 缺少 files")
    if len(files) > MAX_FILES:
        raise RepoError(f"{ext_id} 的文件太多")
    clean = []
    for f in files:
        rel = _safe_rel(f, f"{ext_id} 的文件")
        if rel not in clean:
            clean.append(rel)
    if "manifest.json" not in clean:
        raise RepoError(f"{ext_id} 的 files 必须包含 manifest.json")

    perms = raw.get("permissions")
    if not isinstance(perms, list):
        perms = []
    perms = [str(p) for p in perms if isinstance(p, str)][:20]

    # 运行时库依赖：仓库清单里声明，供"获取前"门控。只做格式过滤，
    # 白名单与是否已装由 pkgmgr.check_deps 判断。
    deps_raw = raw.get("deps")
    deps = []
    if isinstance(deps_raw, list):
        for d in deps_raw[:24]:
            if isinstance(d, str):
                s = d.strip()
                # 与 manifest.DEP_RE 同规则：包名[==版本]，挡住空格等注入字符
                if s and len(s) <= 120 and mf.DEP_RE.match(s) and s not in deps:
                    deps.append(s)

    color = str(raw.get("color") or "").strip()
    if not mf.COLOR_RE.match(color):
        color = mf.DEFAULT_COLOR

    return {
        "id": ext_id,
        "name": name,
        "version": version,
        "description": str(raw.get("description") or "")[:300],
        "color": color,
        "permissions": perms,
        "deps": deps,
        "path": path,
        "files": clean,
    }


def _safe_rel(value, what) -> str:
    s = str(value or "").strip().replace("\\", "/")
    if not s or s.startswith("/") or len(s) > 240:
        raise RepoError(f"{what} 不合法")
    parts = s.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise RepoError(f"{what} 含非法路径")
    if any(ord(c) < 32 for c in s):
        raise RepoError(f"{what} 含控制字符")
    return s


# ---------------------------------------------------------------- 安装


def install(kernel, ext_id: str) -> dict:
    with _op_lock:
        return _install_locked(kernel, ext_id)


def _install_locked(kernel, ext_id: str) -> dict:
    ext_id = str(ext_id or "").strip()
    index = _current_index()
    entry = next((e for e in index["extensions"] if e["id"] == ext_id), None)
    if entry is None:
        raise RepoError(f"仓库里没有扩展 {ext_id or '(空)'}", 404)

    # 获取前门控：清单声明了运行时库依赖但 APP 还没装齐时，直接拒绝下载，
    # 并告诉用户缺哪些库、去哪装。这样不会拿到一个装完却禁用的扩展。
    from . import pkgmgr
    dep = pkgmgr.check_deps(entry.get("deps", []))
    if not dep["ok"]:
        missing = dep["missing"] + dep["unknown"]
        raise RepoError(
            "缺少运行时库：" + "、".join(missing)
            + "（请到 设置 → 运行时包 安装后重试）",
            409,
        )

    files = {}
    total = 0
    for rel in entry["files"]:
        url = _url_for(entry["path"] + "/" + rel)
        data, used = _fetch(url, MAX_FILE, FILE_TIMEOUT)
        total += len(data)
        if total > MAX_TOTAL:
            raise RepoError("下载内容超过 32 MB 上限", 400)
        files[rel] = data

    man_raw = files.get("manifest.json")
    try:
        man = json.loads(man_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RepoError("manifest.json 不是合法的 UTF-8 JSON", 400)
    if not isinstance(man, dict) or man.get("id") != ext_id:
        raise RepoError("manifest.json 的 id 与仓库清单不一致", 400)
    if str(man.get("version") or "") != entry["version"] and _log:
        _log.warn(
            f"仓库清单版本 {entry['version']} 与 manifest "
            f"{man.get('version')} 不一致"
        )

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in files.items():
            zf.writestr(rel, data)

    res = importer.install_from_bytes(
        kernel, f"{ext_id}-{entry['version']}.zip", buf.getvalue()
    )
    res["repo"] = {
        "url": get_config()["url"],
        "id": ext_id,
        "version": entry["version"],
        "files": len(files),
        "bytes": total,
    }
    return res


def _current_index() -> dict:
    cfg = get_config()
    if (
        _cache is None
        or _cache.get("repo") != cfg["url"]
        or _cache.get("branch") != cfg["branch"]
    ):
        refresh()
    return _cache["index"]
