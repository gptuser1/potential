"""运行时 pip：在 App 私有目录安装 Python 包，不重编译 APK。

设计要点（对照 docs/RUNTIME_PIP.md）：
  * pip 用的是 Chaquopy 官方 patched pip（打进 APK 的顶层 `pip` 包），
    能识别 android_<api>_arm64_v8a wheel tag 和 platform_system 标记。
  * 进程内调用 pip._internal.cli.main.main()，不是 subprocess——APK 内
    没有可 fork 的 python 可执行文件。
  * 包集合是声明式的：pkgs.json 存用户想要的顶层包，增删都重建整个 site，
    避免逐个删文件破坏原生依赖。
  * staging → site 原子替换，保留 site.prev 回滚。
  * 原生依赖预加载（RTLD_GLOBAL）由 preload_native 统一处理，安装与启动
    共用；匹配用 \\.so(\\.|$) 正则，覆盖 .so.3 这类带 ABI 版本后缀的库，
    失败记录库名、不静默。
  * Android 14+ 要求动态加载文件只读：原生库/.py 设 0444。

沙箱里没有真正的 Chaquopy 环境，pip 执行走可注入的 runner；测试用假
runner 覆盖解析/校验/替换/回滚/预加载的编排逻辑，真机路径靠诊断接口
（/api/pkgs/diagnose）暴露给用户在 APK 内自测。
"""

import json
import os
import re
import shutil
import stat
import sys
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse

_lock = threading.RLock()          # 保护 _state / 配置的短时读写
_install_lock = threading.RLock()  # 安装串行化：真正耗时的 pip/替换阶段持它，不持 _lock
_root = None          # filesDir/pkg
_usage_cache = (0.0, None)


def _invalidate_usage():
    global _usage_cache
    _usage_cache = (0.0, None)
_log = None
_runner = None        # 可注入的 pip 执行器；None = 真机进程内调用
_state = None         # 当前安装状态机
_cfg = None           # 索引/代理配置（见 DEFAULTS）

# 只允许这些 requirement 形态，挡住 URL / VCS / editable / 本地路径 / 注入。
_REQ_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\s*(==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9][A-Za-z0-9._*+!-]*)?$")

# Android wheel 专有源：国内镜像没有，始终作为 extra-index 保留，不参与选择。
_EXTRA_INDEXES = (
    "https://chaquo.com/pypi-13.1",
    "https://ririv.github.io/py-extra-wheels/",
)

# ---------------------------------------------------------------- 镜像配置
# 与扩展仓库 repo.py 同一套交互：预设可选 + 自定义 + 持久化。
# 主索引是 simple index；Chaquo / Py Extra 专有源固定保留，不在选择范围。
DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple/"
INDEX_PRESETS = (
    {"value": "https://pypi.tuna.tsinghua.edu.cn/simple/", "name": "清华 TUNA"},
    {"value": "https://mirrors.aliyun.com/pypi/simple/", "name": "阿里云"},
    {"value": "https://pypi.mirrors.ustc.edu.cn/simple/", "name": "中科大"},
    {"value": "https://mirrors.cloud.tencent.com/pypi/simple/", "name": "腾讯云"},
    {"value": "https://pypi.org/simple/", "name": "PyPI 官方"},
)
# GitHub 下载代理：wheel 链接在 HTTP 层加前缀改写，保留 #sha256。
GH_PROXY_PRESETS = (
    {"value": "https://gh-proxy.com/", "name": "gh-proxy.com"},
    {"value": "https://ghfast.top/", "name": "ghfast.top"},
    {"value": "https://ghproxy.cn/", "name": "ghproxy.cn"},
    {"value": "https://gh-proxy.org/", "name": "gh-proxy.org"},
    {"value": "https://ghproxy.net/", "name": "ghproxy.net"},
)
DEFAULT_GH_PROXY = "https://gh-proxy.com/"
# 自定义代理支持 {url} 占位符；否则按「前缀 + 原 URL」处理。
_GH_PREFIXES = (
    "https://github.com/",
    "https://raw.githubusercontent.com/",
)
DEFAULTS = {"index": DEFAULT_INDEX, "ghProxy": DEFAULT_GH_PROXY}


class ConfigError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _clean_index(value):
    s = (value or "").strip().rstrip("/")
    if not s:
        raise ConfigError("索引地址不能为空")
    if len(s) > 300 or any(c.isspace() for c in s):
        raise ConfigError("索引地址不合法")
    p = urlparse(s)
    if p.scheme not in ("https", "http") or not p.hostname:
        raise ConfigError("索引地址必须是 http(s) URL")
    if p.scheme == "http" and p.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("索引地址必须使用 https（本机调试除外）")
    if p.query or p.fragment:
        raise ConfigError("索引地址不要带查询串或片段")
    return s + "/"


def _clean_gh_proxy(value):
    s = (value or "").strip()
    if not s:
        return ""  # 空 = 直连，不改写
    if len(s) > 300 or any(c.isspace() for c in s):
        raise ConfigError("代理地址不合法")
    probe = s.replace("{url}", "https://example.com/x")
    p = urlparse(probe)
    if p.scheme != "https" or not p.hostname:
        raise ConfigError("代理必须是 https 地址，可含 {url} 占位符")
    if "{url}" not in s:
        s = s.rstrip("/") + "/"
    return s


def _config_path():
    return _root / "config.json"


def _load_config():
    global _cfg
    cfg = dict(DEFAULTS)
    try:
        raw = json.loads(_config_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if "index" in raw:
                cfg["index"] = _clean_index(str(raw["index"]))
            if "ghProxy" in raw:
                cfg["ghProxy"] = _clean_gh_proxy(str(raw["ghProxy"]))
    except ConfigError:
        pass  # 单个字段非法就退回默认，不影响其它字段
    except (OSError, ValueError):
        pass
    _cfg = cfg


def _persist_config():
    try:
        tmp = _config_path().with_name("config.json.tmp")
        tmp.write_text(json.dumps(_cfg, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _config_path())
    except OSError:
        pass


def config_state():
    """给设置页的配置状态：当前值 + 预设选项 + 固定额外源。"""
    with _lock:
        cfg = dict(_cfg) if _cfg else dict(DEFAULTS)
    return {
        "ok": True,
        "config": cfg,
        "indexes": [dict(x) for x in INDEX_PRESETS],
        "ghProxies": [dict(x) for x in GH_PROXY_PRESETS],
        "extraIndexes": list(_EXTRA_INDEXES),
        "defaults": dict(DEFAULTS),
    }


def set_config(index=None, gh_proxy=None):
    """更新索引/代理配置并持久化。传 None = 不改；传空串 = 代理直连。"""
    global _cfg
    with _lock:
        cfg = dict(_cfg) if _cfg else dict(DEFAULTS)
        if index is not None:
            cfg["index"] = _clean_index(str(index))
        if gh_proxy is not None:
            cfg["ghProxy"] = _clean_gh_proxy(str(gh_proxy))
        _cfg = cfg
        _persist_config()
    return config_state()


def _proxy_github(url):
    """把 GitHub 文件 URL 挂上配置的代理；其余 URL 原样返回。

    只加前缀、不改 path/query/fragment，pip 的 sha256 校验因此不受影响。
    代理为空（直连）时原样返回。simple index 页不含 GitHub raw 前缀，不会被改写。
    """
    proxy = (_cfg or DEFAULTS)["ghProxy"]
    if not proxy:
        return url
    for p in _GH_PREFIXES:
        if url.startswith(p):
            if "{url}" in proxy:
                return proxy.replace("{url}", url)
            return proxy + url
    return url


MAX_SPEC_BYTES = 200
MAX_SPECS = 50

# 扩展可以声明的运行时库白名单。规则：
#   - 基线库（随 APK 内置，永远可用，不需要安装）：requests / pillow。
#   - 可安装库：VERIFIED 清单里的包（见文件末尾），扩展只能依赖这些"有限列表"。
# 这样扩展写 deps 时不会指向任意包，APP 能保证白名单内的库要么内置、要么可装。
BASELINE_PKGS = frozenset({"requests", "pillow"})


def _norm_pkg(name):
    """包名规范化：小写、下划线/点统一成连字符，去掉版本约束。"""
    n = str(name or "").strip().lower()
    n = re.split(r"[<>=!~\[\s]", n, 1)[0]
    return n.replace("_", "-").replace(".", "-")


def allowed_pkgs():
    """扩展可声明的全部库名（基线 + 可安装清单），供校验与文档展示。"""
    out = set(BASELINE_PKGS)
    out |= {_norm_pkg(v["name"]) for v in VERIFIED}
    return sorted(out)


def check_deps(deps):
    """检查扩展声明的库依赖是否满足。

    deps 是包名数组（可带版本，版本只用于提示、不强制比对）。返回：
      ok        — 全部满足
      missing   — 需要安装但还没装的包名（原始声明）
      unknown   — 不在白名单里的包名（不被允许，视为不满足）
      satisfied — 已满足的包名
    未初始化（_state is None）时仍可判断基线库，运行时库一律算缺失。
    """
    if not isinstance(deps, list):
        deps = []
    try:
        installed = {_norm_pkg(p["name"]) for p in _installed()}
    except (TypeError, OSError):
        installed = set()  # 未初始化：基线库仍可用，运行时库按缺失处理
    allowed = set(allowed_pkgs())
    missing, unknown, satisfied = [], [], []
    for raw in deps:
        if not isinstance(raw, str):
            unknown.append(str(raw))
            continue
        name = _norm_pkg(raw)
        if name not in allowed:
            unknown.append(raw.strip())
        elif name in BASELINE_PKGS or name in installed:
            satisfied.append(name)
        else:
            missing.append(raw.strip())
    return {
        "ok": not missing and not unknown,
        "missing": missing,
        "unknown": unknown,
        "satisfied": satisfied,
    }
MAX_SITE_FILES = 20000
MAX_SITE_BYTES = 256 * 1024 * 1024

STATE_IDLE = "idle"
STATE_RUNNING = "running"
STATE_OK = "ok"
STATE_ERROR = "error"


class PkgError(Exception):
    pass


def init(data_dir, log=None):
    """初始化包目录骨架。必须在 platform.init 之后调用（要读设备 API）。"""
    global _root, _log, _state
    with _lock:
        base = Path(data_dir)
        _root = base / "pkg"
        _log = log
        _invalidate_usage()
        for sub in ("site", "site.prev", "wheels", "staging", "logs"):
            try:
                (_root / sub).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        # 上次中断可能留下半套 staging，启动时清掉。
        _rmtree(_root / "staging")
        (_root / "staging").mkdir(parents=True, exist_ok=True)
        _load_config()
        _state = {
            "state": STATE_IDLE, "stage": "", "error": "",
            "specs": _load_specs(), "installed": _installed(),
            "log": "",
        }
        if log is not None:
            log.info(
                f"运行时包：目录 {_root}，声明 {len(_state['specs'])} 个包，"
                f"索引 {_cfg['index']}，代理 {_cfg['ghProxy'] or '直连'}"
            )
        return _state


# ---------------------------------------------------------------- 持久化


def _specs_path():
    return _root / "pkgs.json"


def _lock_path():
    return _root / "lock.json"


def _load_specs():
    p = _specs_path()
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        specs = data.get("specs", [])
        return [s for s in specs if isinstance(s, str)][:MAX_SPECS]
    except Exception:
        return []


def _save_specs(specs):
    _specs_path().write_text(
        json.dumps({"specs": specs}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _installed():
    """从 site 下的 *.dist-info 读出已安装包（name/version）。"""
    result = []
    site = _root / "site"
    if not site.is_dir():
        return result
    try:
        for di in sorted(site.glob("*.dist-info")):
            m = re.fullmatch(r"(.+)-([^-]+)\.dist-info", di.name)
            if m:
                result.append({"name": m.group(1).replace("_", "-"),
                               "version": m.group(2)})
    except OSError:
        pass
    return result


def validate_specs(specs):
    """校验并规范化用户声明的包列表。返回 (ok_specs, error)。"""
    if not isinstance(specs, list):
        return [], "specs 必须是数组"
    if len(specs) > MAX_SPECS:
        return [], f"最多 {MAX_SPECS} 个包"
    out = []
    for s in specs:
        if not isinstance(s, str):
            return [], "包名必须是字符串"
        s = s.strip()
        if not s or len(s) > MAX_SPEC_BYTES:
            return [], "包名过长或为空"
        if not _REQ_RE.match(s):
            return [], f"不支持的包声明：{s!r}（只允许 包名[==版本]）"
        if "--" in s or "\\" in s or "/" in s:
            return [], f"非法字符：{s!r}"
        out.append(s)
    return out, ""


# ---------------------------------------------------------------- 诊断


def _env() -> dict:
    """运行时包环境一律问宿主，模块里不再写死 android_*_arm64_v8a。"""
    from . import platform

    return platform.get().package_env()


def device_api():
    """设备 Android API。沙箱取不到就用 minSdk 26。"""
    try:
        api = int(_env().get("api") or 0)
        return api if api >= 21 else 26
    except Exception:
        return 26


def diagnose():
    """在 APK 内自检 pip 可用性。真机验证的核心接口。"""
    env = _env()
    info = {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "kind": env.get("kind"),
        "api": device_api(),
        "abi": env.get("abi") or "",
        "executable": getattr(sys, "executable", ""),
        "pip": None,
        "pip_error": "",
        "native_tag": None,
        "ok": False,
    }
    try:
        import pip
        info["pip"] = getattr(pip, "__version__", "unknown")
        info["pip_file"] = getattr(pip, "__file__", "")
        # 确认 patched pip 能展开 android tag。
        # get_supported 的 version 要 no-dot 字符串（如 "310"），不是 tuple；
        # impl 必须是 "cp" 才会走 cpython_tags 分支生成 cp310-cp310-android_*。
        from pip._internal.utils.compatibility_tags import (
            get_supported, version_info_to_nodot,
        )
        ver = version_info_to_nodot(sys.version_info)
        tags = get_supported(
            version=ver,
            platforms=[env.get("wheel_platform") or f"android_{info['api']}_arm64_v8a"],
            impl="cp",
            abis=[f"cp{ver}"],
        )
        android_tags = [str(t) for t in tags if "android" in str(t)]
        info["native_tag"] = android_tags[:5]
        info["ok"] = bool(android_tags)
    except Exception:
        info["pip_error"] = traceback.format_exc(limit=8)
    return info


# ---------------------------------------------------------------- pip 执行


def _real_runner(specs, target, api, logfh):
    """进程内调用 patched pip。返回 (ok, error)。

    关键：pip.main 结束会 sys.exit，必须捕获 SystemExit。
    stdout/stderr 重定向到日志，避免污染内核。

    --platform / --abi / --python-version 全部按宿主声明来：桌面宿主没有
    Android wheel 概念，直接拒绝，而不是拼一个假的 android_* tag 去下载。
    """
    env = _env()
    platform_tag = env.get("wheel_platform") or ""
    if not platform_tag:
        return False, f"当前宿主（{env.get('kind')}）不支持运行时 pip"

    from pip._internal.cli.main import main as pip_main
    from pip._internal.network.session import PipSession

    # 在 pip 的 HTTP 层把 GitHub 文件下载改写走 gh-proxy。
    # 只在 pip_main 调用期间生效，finally 恢复，绝不污染内核其它请求。
    _orig_request = PipSession.request
    def _proxied_request(self, method, url, *a, **kw):
        return _orig_request(self, method, _proxy_github(url), *a, **kw)
    PipSession.request = _proxied_request

    def run_pip(spec_list):
        argv = [
            "install",
            "--disable-pip-version-check",
            "--only-binary", ":all:",
            "--no-compile",
            "--no-input",
            "--ignore-installed",
            "--target", str(target),
            "--platform", platform_tag,
            "--python-version", "3.10",
            "--implementation", "cp",
            "--abi", "cp310",
            "--index-url", _cfg["index"],
        ]
        for idx_url in _EXTRA_INDEXES:
            argv += ["--extra-index-url", idx_url]
        argv += list(spec_list)
        try:
            return pip_main(argv)
        except SystemExit as e:
            return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)

    old_out, old_err = sys.stdout, sys.stderr
    try:
        sys.stdout = logfh
        sys.stderr = logfh
        code = run_pip(specs)
        if code not in (0, None):
            return False, f"pip 退出码 {code}"
    except BaseException:
        logfh.write(traceback.format_exc())
        return False, "pip 执行异常"
    finally:
        sys.stdout, sys.stderr = old_out, old_err
        PipSession.request = _orig_request
    return True, ""


def _runner():
    return _runner_override or _real_runner


_runner_override = None


def set_runner(fn):
    """测试注入点。fn(specs, target, api, logfh) -> (ok, error)。"""
    global _runner_override
    _runner_override = fn


# ---------------------------------------------------------------- 安装流水线


def _rmtree(path):
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass


def _stat_site(path):
    count = 0
    total = 0
    for p in Path(path).rglob("*"):
        if p.is_file():
            count += 1
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return count, total


def _tree_size(path):
    """目录或文件的字节数，不跟随符号链接。"""
    p = Path(path)
    try:
        if p.is_file():
            return p.stat().st_size
        if not p.is_dir():
            return 0
    except OSError:
        return 0
    total = 0
    for root, _dirs, files in os.walk(p, followlinks=False):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name), follow_symlinks=False).st_size
            except OSError:
                pass
    return total


# 原生库识别：与 Chaquopy importer 一致，覆盖 libopenblas.so 和
# libgfortran.so.3 这类带 ABI 版本后缀的库。不能用 Path.suffix == ".so"
# 或 glob("*.so")——那样会漏掉 ".so.3"。
_NATIVE_RE = re.compile(r"\.so(\.|$)")


def _is_native(name):
    return bool(_NATIVE_RE.search(name))


def native_libs(site):
    """返回 site/chaquopy/lib 下所有原生库路径（按名排序）。

    bootstrap 与安装流程共用这一个入口，避免两处匹配规则漂移。
    """
    return sorted(p for p in Path(site).glob("chaquopy/lib/*") if p.is_file() and _is_native(p.name))


def _read_only(path):
    """Android 14+ 动态代码加载要求 .so/.py 只读。

    .so 用 _is_native 识别（含 .so.3/.so.4），.py/.pyc 用后缀。
    """
    n = 0
    for p in Path(path).rglob("*"):
        if p.is_file() and (p.suffix in (".py", ".pyc") or _is_native(p.name)):
            try:
                p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)  # 0444
                n += 1
            except OSError:
                pass
    return n


def preload_native(site):
    """按依赖顺序预加载原生库（RTLD_GLOBAL），返回 {loaded, failed}。

    多轮尝试解决 libgfortran.so.3 → libopenblas.so → 其余 的依赖顺序；
    加载失败返回库名，由调用方决定禁用包还是提示，绝不静默。
    公开给 bootstrap 在启动时调用（安装时的预加载走同一份逻辑）。
    """
    libs = native_libs(site)
    if not libs:
        return {"loaded": [], "failed": []}
    loaded, pending = [], list(libs)
    try:
        import ctypes
    except ImportError:
        return {"loaded": [], "failed": [str(p.name) for p in libs]}
    while pending:
        progressed = False
        for p in pending[:]:
            try:
                ctypes.CDLL(str(p), mode=ctypes.RTLD_GLOBAL)
                pending.remove(p)
                loaded.append(p.name)
                progressed = True
            except OSError:
                pass
        if not progressed:
            break
    return {"loaded": loaded, "failed": [p.name for p in pending]}


def _log_path():
    return _root / "logs" / "install.log"


def _append_log(text):
    try:
        with _log_path().open("a", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass


def _set_state(**kw):
    with _lock:
        if _state is not None:
            _state.update(kw)


def install(specs):
    """重建整个包集合。同步执行；前端在后台线程调用。

    关键：耗时的 pip 下载/替换阶段只持 _install_lock（串行化），不持 _lock。
    _lock 只用于 _state 的短时读写，这样 status() 轮询不会被几分钟的安装卡住，
    其他设置页的异步请求也就不会跟着一起 hang。
    """
    specs, err = validate_specs(specs)
    if err:
        return {"ok": False, "error": err}
    with _install_lock:
        # 进入与占位要原子：两处都只在拿到串行锁后做，且 _lock 只短暂持有。
        with _lock:
            if _state["state"] == STATE_RUNNING:
                return {"ok": False, "error": "已有安装在运行"}
            _invalidate_usage()
            _set_state(state=STATE_RUNNING, stage="校验", error="", log="")
        api = device_api()
        staging = _root / "staging"
        site_dir = staging / "site"
        logfh = None
        swapped = False   # 只有替换阶段开始后才需要回滚；pip 阶段失败时 site 完好
        try:
            _rmtree(staging)
            staging.mkdir(parents=True, exist_ok=True)
            site_dir.mkdir(parents=True, exist_ok=True)

            # 校验 wheel tag + RECORD 路径在 runner 之后由 _verify_site 做。
            if specs:
                _set_state(stage="下载并安装")
                # 行缓冲：pip 每写一行就 flush 到磁盘，status() 轮询能实时读到；
                # 用 "w" 截断，日志只保留本次安装，配合「清空日志」接口。
                logfh = _log_path().open("w", encoding="utf-8", buffering=1)
                logfh.write(f"=== install {specs} api={api} ===\n")
                ok, error = _runner()(specs, site_dir, api, logfh)
                if not ok:
                    raise PkgError(error or "安装失败")

            _set_state(stage="校验")
            nfiles, nbytes = _verify_site(site_dir)
            _set_state(stage="只读预处理")
            _read_only(site_dir)

            _set_state(stage="预加载原生库")
            native = preload_native(site_dir)

            _set_state(stage="原子替换")
            # site -> site.prev -> 新 site；任一步失败都回滚。
            prev = _root / "site.prev"
            cur = _root / "site"
            _rmtree(prev)
            if cur.exists():
                os.replace(cur, prev)
            swapped = True
            os.replace(site_dir, cur)

            _save_specs(specs)
            with _lock:
                _set_state(specs=list(specs))
            (_root / "lock.json").write_text(
                json.dumps({"api": api, "specs": specs, "files": nfiles,
                            "bytes": nbytes, "native": native},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            installed = _installed()
            _set_state(state=STATE_OK, stage="完成", installed=installed,
                       error="", log=_tail_log())
            return {"ok": True, "installed": installed, "files": nfiles,
                    "bytes": nbytes, "native": native, "reboot": True}
        except Exception as e:
            tb = traceback.format_exc(limit=10)
            _append_log(tb)
            # 仅在替换阶段失败时回滚：site.prev 是替换前的可用版本。
            # pip/校验阶段失败时 site 从未被改动，不需要动它。
            if swapped:
                try:
                    prev = _root / "site.prev"
                    cur = _root / "site"
                    if prev.exists():
                        _rmtree(cur)
                        os.replace(prev, cur)
                except OSError:
                    pass
            _set_state(state=STATE_ERROR, stage="失败", error=f"{type(e).__name__}: {e}",
                       log=_tail_log())
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            if logfh is not None:
                try:
                    logfh.close()
                except OSError:
                    pass


def _verify_site(path):
    """校验安装产物：体积/文件数上限 + 落盘内容不越界。

    不解析 RECORD 路径文本。实测 pip --target 把 wheel 的 data/scripts 平铺
    后在 RECORD 里记成 ``../../bin/x``、``../../share/man/x``，但文件实际都
    落在 target 内——前导 ``../`` 只是 pip 的记录约定，不代表逃逸；而
    ``.data/data/`` 下的合法子路径又是任意的，目录名白名单永远列不全，只能
    case-by-case 误报。何况后续只读化、原生库预加载、统计、卸载全部基于磁盘
    遍历，从不按 RECORD 文本操作文件，文本校验既误报又无安全收益。

    改用唯一可靠的不变量：磁盘上实际存在的每个条目 resolve 后必须落在 site
    内。它抓住真正的威胁（符号链接指向 site 外、pip 异常写到 site 外），与
    目录名和 RECORD 文本无关，因此不需要维护任何白名单。
    """
    nfiles, nbytes = _stat_site(path)
    if nfiles > MAX_SITE_FILES:
        raise PkgError(f"文件数超限：{nfiles} > {MAX_SITE_FILES}")
    if nbytes > MAX_SITE_BYTES:
        raise PkgError(f"体积超限：{nbytes} > {MAX_SITE_BYTES}")
    site_root = Path(path).resolve()
    # followlinks=False：不跟随符号链接目录递归，但符号链接本身会出现在
    # dirs/files 里，逐个 resolve 即可判断是否指向 site 外。
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            p = Path(root) / name
            try:
                real = p.resolve(strict=False)
            except OSError:
                real = p
            try:
                inside = os.path.commonpath([str(real), str(site_root)]) == str(site_root)
            except ValueError:
                inside = False
            if not inside:
                raise PkgError(f"落盘路径逃逸：{p} -> {real}")
    return nfiles, nbytes


def _tail_log(max_chars=4000):
    try:
        text = _log_path().read_text(encoding="utf-8", errors="replace")
        return text[-max_chars:]
    except OSError:
        return ""


def add(specs):
    """添加包 = 把新声明并进现有集合后重建。

    必须与 remove 对称：install 是「重建整个集合」，绝不能只传新包，
    否则已装的包会被冲掉（装 B 时 A 消失）。按完整 spec 字符串去重。
    """
    with _lock:
        cur = list(_state["specs"] if _state else _load_specs())
    if not isinstance(specs, list):
        return {"ok": False, "error": "specs 必须是数组"}
    merged = list(cur)
    for s in specs:
        if isinstance(s, str) and s not in merged:
            merged.append(s)
    # install 内部有自己的串行锁；不要在 _lock 里调用，否则整段 pip 又持有它。
    return install(merged)


def remove(specs):
    """移除包 = 用剩下的声明重建。"""
    with _lock:
        cur = list(_state["specs"] if _state else _load_specs())
    if not isinstance(specs, list):
        return {"ok": False, "error": "specs 必须是数组"}
    drop = set(s.strip() for s in specs if isinstance(s, str))
    left = [s for s in cur if s not in drop]
    if len(left) == len(cur):
        return {"ok": False, "error": "没有匹配的包"}
    return install(left)


def reset():
    return install([])


def status():
    with _lock:
        if _state is None:
            return {"ok": False, "error": "未初始化"}
        return {
            "ok": True,
            "state": _state["state"], "stage": _state["stage"],
            "error": _state["error"], "log": _tail_log(),
            "specs": _state["specs"], "installed": _installed(),
            "site": str(_root / "site"),
        }


def usage():
    """运行时包占盘明细，供设置 → 存储页展示。

    site / site.prev 是已安装内容，不能从存储页直接清；wheels / staging /
    logs 是可再生的下载或临时文件。packages 按 RECORD 统计每个包的字节数，
    让用户能看到「不可清理」的具体构成。
    """
    global _usage_cache
    with _lock:
        root = _root
        if root is None:
            return {
                "root": "", "site": 0, "sitePrev": 0, "wheels": 0,
                "staging": 0, "logs": 0, "meta": 0, "total": 0,
                "packages": [],
            }
        now = time.time()
        if _usage_cache[1] is not None and now - _usage_cache[0] < 15:
            return _usage_cache[1]
        site = root / "site"
        site_prev = root / "site.prev"
        wheels = root / "wheels"
        staging = root / "staging"
        logs = root / "logs"
        site_bytes = _tree_size(site)
        prev_bytes = _tree_size(site_prev)
        wheel_bytes = _tree_size(wheels)
        staging_bytes = _tree_size(staging)
        log_bytes = _tree_size(logs)
        total = _tree_size(root)
        known = site_bytes + prev_bytes + wheel_bytes + staging_bytes + log_bytes
        meta = max(0, total - known)

        packages = []
        try:
            site_root = site.resolve()
            for di in sorted(site.glob("*.dist-info")):
                m = re.fullmatch(r"(.+)-([^-]+)\.dist-info", di.name)
                if not m:
                    continue
                name = m.group(1).replace("_", "-")
                version = m.group(2)
                nbytes = 0
                record = di / "RECORD"
                try:
                    lines = record.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = []
                for line in lines:
                    rel = line.split(",", 1)[0].strip()
                    if not rel:
                        continue
                    p = (site / rel).resolve()
                    try:
                        p.relative_to(site_root)
                    except ValueError:
                        continue
                    try:
                        if p.is_file():
                            nbytes += p.stat().st_size
                    except OSError:
                        pass
                if not nbytes:
                    # 老 wheel 可能没有完整 RECORD，退化为包目录 + dist-info。
                    nbytes = _tree_size(site / name) + _tree_size(di)
                packages.append({
                    "name": name,
                    "version": version,
                    "bytes": nbytes,
                    "dist": di.name,
                })
        except OSError:
            pass
        packages.sort(key=lambda p: (-p["bytes"], p["name"].lower()))

        data = {
            "root": str(root),
            "site": site_bytes,
            "sitePrev": prev_bytes,
            "wheels": wheel_bytes,
            "staging": staging_bytes,
            "logs": log_bytes,
            "meta": meta,
            "total": total,
            "packages": packages,
        }
        _usage_cache = (now, data)
        return data


def clear_cache():
    global _usage_cache
    with _lock:
        freed = _tree_size(_root / "wheels")
        _rmtree(_root / "wheels")
        (_root / "wheels").mkdir(parents=True, exist_ok=True)
        # staging / logs 也是可再生的；安装函数持锁，等到这里时不会撞上半套安装。
        freed += _tree_size(_root / "staging")
        _rmtree(_root / "staging")
        (_root / "staging").mkdir(parents=True, exist_ok=True)
        freed += _tree_size(_root / "logs")
        _rmtree(_root / "logs")
        (_root / "logs").mkdir(parents=True, exist_ok=True)
        _invalidate_usage()
        return {"ok": True, "freed": freed}


def clear_log():
    """清空安装日志（磁盘 + 内存状态里的尾部快照）。安装中拒绝。"""
    with _lock:
        if _state is not None and _state["state"] == STATE_RUNNING:
            return {"ok": False, "error": "安装进行中，不能清空日志"}
        try:
            _log_path().write_text("", encoding="utf-8")
        except OSError:
            pass
        _set_state(log="")
        return {"ok": True}


# ---------------------------------------------------------------- 动态目录
# 抓两个 Android 专有源的 simple index 包名，缓存到 catalog.json。
# PyPI 主源包量太大（数十万），不在手机上抓；纯 Python 包走主索引按需装。
_CATALOG_TTL = 24 * 60 * 60          # 缓存有效期（秒）
_CATALOG_SOURCES = (
    ("chaquo", "https://chaquo.com/pypi-13.1/"),
    ("py-extra", "https://ririv.github.io/py-extra-wheels/"),
)
_PKG_LINK_RE = re.compile(r'<a\s+href="/?([^"/?#]+)/?"[^>]*>\s*([^<]+?)\s*</a>', re.I)


def _catalog_path():
    return _root / "catalog.json"


def _parse_index(html):
    """从 simple index 页提取包名（大小写规范化的 PyPI 名）。"""
    names = set()
    for href, text in _PKG_LINK_RE.findall(html):
        name = (text or href).strip().rstrip("/")
        if not name or "/" in name or "?" in name or name.lower() in ("parent directory", ".."):
            continue
        if name.endswith(".whl") or name.endswith(".gz"):
            continue
        names.add(re.sub(r"[-_.]+", "-", name).lower())
    return names


def _fetch_index(url):
    """抓一个 simple index，返回包名集合。失败抛异常给调用方。"""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "PotentialPkgMgr/1.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        html = resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
    return _parse_index(html)


def refresh_catalog():
    """联网重抓两个专有源的包名，写 catalog.json。返回 {ok, count, ts, error}。"""
    all_names, sources = set(), {}
    errors = []
    for label, url in _CATALOG_SOURCES:
        try:
            names = _fetch_index(url)
            sources[label] = len(names)
            all_names |= names
        except Exception as e:
            errors.append(f"{label}: {e}")
    if not all_names:
        return {"ok": False, "count": 0, "ts": 0,
                "error": "全部源抓取失败：" + "；".join(errors)}
    import time
    payload = {
        "ts": int(time.time()),
        "sources": sources,
        "packages": sorted(all_names),
        "error": "；".join(errors) or None,
    }
    try:
        _catalog_path().write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        return {"ok": False, "count": len(all_names), "ts": payload["ts"],
                "error": f"写缓存失败：{e}"}
    return {"ok": True, "count": len(all_names), "ts": payload["ts"],
            "error": payload["error"]}


def _load_catalog():
    """读缓存；不存在或损坏返回 None。"""
    try:
        return json.loads(_catalog_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def catalog():
    """可安装库清单：已验证清单 + 动态抓到的全量包名。

    verified 保持静态（人工确认过版本/兼容性）；all 来自 catalog.json 缓存，
    过期由前端提示刷新，不在读取时联网。
    """
    cfg = _cfg or DEFAULTS
    cache = _load_catalog()
    import time
    stale = not cache or (time.time() - cache.get("ts", 0)) > _CATALOG_TTL
    return {
        "ok": True,
        "indexes": [cfg["index"]] + list(_EXTRA_INDEXES),
        "verified": VERIFIED,
        "all": (cache or {}).get("packages", []),
        "catalog_ts": (cache or {}).get("ts", 0),
        "catalog_sources": (cache or {}).get("sources", {}),
        "catalog_stale": stale,
        "catalog_error": (cache or {}).get("error"),
    }


# 已验证/推荐清单（cp310 · arm64 · API26）。native 标记需要预加载。
VERIFIED = [
    {"name": "numpy", "version": "1.26.2", "kind": "native", "cat": "科学计算", "note": "Chaquopy 源；需预加载 openblas/gfortran"},
    {"name": "scipy", "version": "1.8.1", "kind": "native", "cat": "科学计算", "note": "Chaquopy 源"},
    {"name": "pandas", "version": "2.1.3", "kind": "native", "cat": "科学计算", "note": "Chaquopy 源"},
    {"name": "matplotlib", "version": "3.6.0", "kind": "native", "cat": "绘图", "note": "后端 Agg + BytesIO 出图"},
    {"name": "pillow", "version": "11.0.0", "kind": "native", "cat": "图像", "note": "已内置基线，运行时升级不覆盖"},
    {"name": "lxml", "version": "6.1.3", "kind": "native", "cat": "解析", "note": "Py Extra；自带 RUNPATH"},
    {"name": "cryptography", "version": "50.0.2", "kind": "native", "cat": "加密", "note": "Py Extra"},
    {"name": "zstandard", "version": "0.25.0", "kind": "native", "cat": "压缩", "note": "Py Extra"},
    {"name": "msgpack", "version": "1.2.4", "kind": "native", "cat": "序列化", "note": "Py Extra"},
    {"name": "cffi", "version": "2.1.1", "kind": "native", "cat": "工具", "note": "Py Extra"},
    {"name": "pyyaml", "version": "6.0.3", "kind": "native", "cat": "解析", "note": "Chaquopy 稳定版"},
    {"name": "requests", "version": "2.x", "kind": "pure", "cat": "网络", "note": "已内置基线，运行时升级不覆盖"},
]


# ---------------------------------------------------------------- 内核能力 facade


class PkgFacade:
    """运行时包内核原语，供 core-pkg 内核级扩展经 ctx.kernel.pkg 调用。

    启动期挂载（sys.path / .so 预加载）、扩展依赖检查（check_deps）与存储
    用量统计仍由内核直接调用本模块；管理面的路由、安装任务编排与页面在
    core-pkg 扩展里。
    """

    def supported(self) -> bool:
        try:
            from . import platform
            return bool(platform.get().capabilities().get("pkgs"))
        except Exception:
            return False

    def status(self):
        return status()

    def diagnose(self):
        return diagnose()

    def catalog(self):
        return catalog()

    def refresh_catalog(self):
        return refresh_catalog()

    def config_state(self):
        return config_state()

    def set_config(self, index=None, gh_proxy=None):
        return set_config(index=index, gh_proxy=gh_proxy)

    def validate_specs(self, specs):
        return validate_specs(specs)

    def add(self, specs):
        return add(specs)

    def remove(self, specs):
        return remove(specs)

    def reset(self):
        return reset()

    def clear_cache(self):
        return clear_cache()

    def clear_log(self):
        return clear_log()

    def usage(self):
        return usage()
