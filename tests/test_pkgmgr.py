"""运行时 pip 的沙箱测试：requirement 校验、安装编排、原子替换、回滚、
原生库预加载、只读、状态机。真机 pip/dlopen 路径靠 APK 内诊断接口验证。

跑法：
    python3 test_pkgmgr.py
    SRC=/解包目录 python3 test_pkgmgr.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import pkgmgr  # noqa: E402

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


root = Path(tempfile.mkdtemp(prefix="pkgmgr-"))


def fake_runner(specs, target, api, logfh):
    """模拟 pip：为每个 spec 建一个 dist-info + RECORD + 一个文件。"""
    logfh.write(f"fake install {specs} api={api}\n")
    for spec in specs:
        name = spec.split("==")[0].split()[0]
        ver = spec.split("==")[1] if "==" in spec else "1.0"
        di = Path(target) / f"{name}-{ver}.dist-info"
        di.mkdir(parents=True, exist_ok=True)
        (di / "WHEEL").write_text("Tag: cp310-cp310-android_26_arm64_v8a\n")
        mod = Path(target) / name
        mod.mkdir(parents=True, exist_ok=True)
        (mod / "__init__.py").write_text(f"VERSION='{ver}'\n")
        (di / "RECORD").write_text(f"{name}/__init__.py,,\n{name}-{ver}.dist-info/RECORD,,\n")
    return True, ""


print("[1] requirement 校验")
ok, err = pkgmgr.validate_specs(["numpy==1.26.2", "lxml", "requests>=2.0"])
check("合法 specs 通过", ok and err == "", err)
for bad in ["git+https://x/y", "-e .", "./local", "pkg; import os", "a" * 300, "pkg --index-url x"]:
    ok, err = pkgmgr.validate_specs([bad])
    check(f"拒绝 {bad!r}", not ok)
ok, err = pkgmgr.validate_specs(["good"] * 60)
check("数量上限", not ok)

print("\n[2] init 与目录骨架")
pkgmgr.set_runner(fake_runner)
s = pkgmgr.init(str(root))
eq("初始状态 idle", s["state"], pkgmgr.STATE_IDLE)
for sub in ("site", "site.prev", "wheels", "staging", "logs"):
    check(f"目录 {sub}", (root / "pkg" / sub).is_dir())

print("\n[3] 安装编排")
r = pkgmgr.install(["numpy==1.26.2", "lxml==6.1.3"])
check("安装成功", r.get("ok"), str(r))
eq("已装 2 个包", len(r.get("installed", [])), 2)
check("site 已就位", (root / "pkg" / "site" / "numpy").is_dir())
check("提示重启", r.get("reboot") is True)
st = pkgmgr.status()
eq("状态 ok", st["state"], pkgmgr.STATE_OK)
eq("specs 已持久化", st["specs"], ["numpy==1.26.2", "lxml==6.1.3"])
check("lock.json 存在", (root / "pkg" / "lock.json").is_file())

print("\n[3b] add 合并语义（装 B 不能冲掉 A）")
pkgmgr.set_runner(fake_runner)
pkgmgr.install(["six==1.16.0"])
r = pkgmgr.add(["msgpack==1.2.4"])
check("add 成功", r.get("ok"), str(r))
eq("A 和 B 都在", {p["name"] for p in r.get("installed", [])}, {"six", "msgpack"})
check("six 文件仍在", (root / "pkg" / "site" / "six").is_dir())
check("msgpack 文件也在", (root / "pkg" / "site" / "msgpack").is_dir())
r = pkgmgr.add(["msgpack==1.2.4"])  # 重复 add
eq("重复 add 去重", pkgmgr.status()["specs"], ["six==1.16.0", "msgpack==1.2.4"])

print("\n[4] 空集（reset）不调 pip")
called = []
probe = lambda specs, target, api, logfh: (called.append(specs) or (True, ""))
pkgmgr.set_runner(probe)
r = pkgmgr.install([])
check("reset 成功", r.get("ok"), str(r))
eq("空集未调用 pip", called, [])
eq("已装清空", len(pkgmgr.status()["installed"]), 0)

print("\n[5] 失败回滚")
def bad_runner(specs, target, api, logfh):
    (Path(target) / "numpy-9.9.dist-info").mkdir(parents=True, exist_ok=True)
    return False, "模拟 pip 失败"
pkgmgr.set_runner(fake_runner)
pkgmgr.install(["goodpkg==1.0"])  # 先装一个可用的
before = (root / "pkg" / "site" / "goodpkg").is_dir()
check("回滚前有 goodpkg", before)
pkgmgr.set_runner(bad_runner)
r = pkgmgr.install(["broken==9.9"])
check("失败返回 ok=False", not r.get("ok"))
eq("状态 error", pkgmgr.status()["state"], pkgmgr.STATE_ERROR)
check("回滚后 goodpkg 仍在", (root / "pkg" / "site" / "goodpkg").is_dir())
check("错误信息非空", bool(pkgmgr.status()["error"]))

print("\n[6] RECORD 路径防线")
def evil_runner(specs, target, api, logfh):
    di = Path(target) / "evil-1.0.dist-info"
    di.mkdir(parents=True, exist_ok=True)
    (di / "RECORD").write_text("../../etc/passwd,,\n")
    (Path(target) / "evil").mkdir(exist_ok=True)
    return True, ""
pkgmgr.set_runner(evil_runner)
r = pkgmgr.install(["evil==1.0"])
check("越界路径被拒", not r.get("ok"))

def script_runner(specs, target, api, logfh):
    """numpy/pygments 这类包把 console script 写成 ../../bin/xxx。"""
    di = Path(target) / "tool-1.0.dist-info"
    di.mkdir(parents=True, exist_ok=True)
    (di / "RECORD").write_text("../../bin/tool,,\ntool/__init__.py,,\n")
    (Path(target) / "tool").mkdir(exist_ok=True)
    (Path(target) / "tool" / "__init__.py").write_text("x=1\n")
    return True, ""
pkgmgr.set_runner(script_runner)
r = pkgmgr.install(["tool==1.0"])
check("pip scripts 的 ../../bin 不误杀", r.get("ok"), str(r.get("error")))

def data_runner(specs, target, api, logfh):
    """matplotlib/fonttools 的 .data/data 平铺成 ../../share/man/man1/ttx.1。"""
    di = Path(target) / "fonttools-4.0.dist-info"
    di.mkdir(parents=True, exist_ok=True)
    (di / "RECORD").write_text(
        "../../share/man/man1/ttx.1,,\nfonttools/__init__.py,,\n"
    )
    (Path(target) / "fonttools").mkdir(exist_ok=True)
    (Path(target) / "fonttools" / "__init__.py").write_text("x=1\n")
    return True, ""
pkgmgr.set_runner(data_runner)
r = pkgmgr.install(["fonttools==4.0"])
check("wheel data 的 ../../share 不误杀", r.get("ok"), str(r.get("error")))

def escape_runner(specs, target, api, logfh):
    """白名单根也不能借 .. 逃逸出 site。"""
    di = Path(target) / "sneaky-1.0.dist-info"
    di.mkdir(parents=True, exist_ok=True)
    (di / "RECORD").write_text("../../share/../../../etc/passwd,,\n")
    (Path(target) / "sneaky").mkdir(exist_ok=True)
    return True, ""
pkgmgr.set_runner(escape_runner)
r = pkgmgr.install(["sneaky==1.0"])
check("白名单根下的 .. 逃逸仍被拒", not r.get("ok"), str(r))

print("\n[7] 原生库预加载与只读")
def native_runner(specs, target, api, logfh):
    libdir = Path(target) / "chaquopy" / "lib"
    libdir.mkdir(parents=True, exist_ok=True)
    (libdir / "libfake.so").write_bytes(b"\x7fELF")
    (libdir / "libfake_dep.so.3").write_bytes(b"\x7fELF")
    di = Path(target) / "np-1.0.dist-info"
    di.mkdir(parents=True, exist_ok=True)
    (Path(target) / "np").mkdir(exist_ok=True)
    (Path(target) / "np" / "x.py").write_text("x=1\n")
    return True, ""
pkgmgr.set_runner(native_runner)
r = pkgmgr.install(["np==1.0"])
check("原生安装成功", r.get("ok"), str(r))
check("预加载失败被记录", bool(r.get("native", {}).get("failed")))
import stat as _stat
site = root / "pkg" / "site"
mode = (site / "np" / "x.py").stat().st_mode & 0o777
eq("py 文件只读 0444", mode, 0o444)
# 回归：带 ABI 版本后缀的 .so.3 必须被识别并同样设只读（本次修复核心）。
names = [p.name for p in pkgmgr.native_libs(site)]
check("native_libs 识别 .so.3", "libfake_dep.so.3" in names, str(names))
mode3 = (site / "chaquopy" / "lib" / "libfake_dep.so.3").stat().st_mode & 0o777
eq("so.3 文件只读 0444", mode3, 0o444)

print("\n[7b] GitHub 下载走 gh-proxy 改写")
check("github raw 挂代理",
      pkgmgr._proxy_github("https://github.com/o/r/raw/wheels/a.whl").startswith("https://gh-proxy.com/https://github.com/"))
check("raw.githubusercontent 挂代理",
      pkgmgr._proxy_github("https://raw.githubusercontent.com/o/r/x.whl").startswith("https://gh-proxy.com/https://raw.githubusercontent.com/"))
check("保留 sha256 fragment",
      pkgmgr._proxy_github("https://github.com/o/r/raw/a.whl#sha256=abc").endswith("#sha256=abc"))
check("simple index 不改写",
      pkgmgr._proxy_github("https://ririv.github.io/py-extra-wheels/msgpack/") ==
      "https://ririv.github.io/py-extra-wheels/msgpack/")
check("国内源不改写",
      pkgmgr._proxy_github("https://pypi.tuna.tsinghua.edu.cn/simple/") ==
      "https://pypi.tuna.tsinghua.edu.cn/simple/")

print("\n[8] catalog / diagnose")
cat = pkgmgr.catalog()
check("catalog 有索引", len(cat["indexes"]) == 3)
check("已验证清单非空", len(cat["verified"]) > 0)
diag = pkgmgr.diagnose()
check("diagnose 有 python 版本", bool(diag["python"]))
check("diagnose 有 api", diag["api"] >= 21)

print("\n[9] 镜像配置（预设 + 自定义 + 持久化）")
cst = pkgmgr.config_state()
check("配置有当前值", cst["config"]["index"] == pkgmgr.DEFAULT_INDEX)
check("索引预设非空", len(cst["indexes"]) >= 3)
check("代理预设非空", len(cst["ghProxies"]) >= 3)
check("额外专有源固定", len(cst["extraIndexes"]) == 2)
# 选一个非默认预设
alt = cst["indexes"][1]["value"]
cst2 = pkgmgr.set_config(index=alt)
eq("切换索引预设", cst2["config"]["index"], pkgmgr._clean_index(alt))
check("catalog 跟随当前索引", pkgmgr.catalog()["indexes"][0] == pkgmgr._clean_index(alt))
# 自定义代理（含 {url} 占位符）
cst3 = pkgmgr.set_config(gh_proxy="https://myproxy.example/f?u={url}")
eq("自定义代理占位符", cst3["config"]["ghProxy"], "https://myproxy.example/f?u={url}")
check("代理改写用自定义占位符",
      pkgmgr._proxy_github("https://github.com/o/r/x.whl") ==
      "https://myproxy.example/f?u=https://github.com/o/r/x.whl")
# 持久化：重新加载后仍在
cfg_file = root / "pkg" / "config.json"
check("配置已落盘", cfg_file.is_file())
pkgmgr._cfg = None
pkgmgr._load_config()
eq("重载后索引保持", pkgmgr.config_state()["config"]["index"], pkgmgr._clean_index(alt))
# 非法地址被拒
for bad in ["", "ftp://x/simple", "http://example.com/simple", "https://x/simple?q=1"]:
    try:
        pkgmgr.set_config(index=bad)
        check(f"拒绝非法索引 {bad!r}", False)
    except pkgmgr.ConfigError:
        check(f"拒绝非法索引 {bad!r}", True)
# 代理直连 = 空串
pkgmgr.set_config(gh_proxy="")
check("代理直连不改写",
      pkgmgr._proxy_github("https://github.com/o/r/x.whl") ==
      "https://github.com/o/r/x.whl")

print("\n[10] 动态 catalog")
# 解析两种 simple index 格式
html1 = '<a href="/numpy/">numpy</a><a href="scipy/">scipy</a><a href="/">Parent Directory</a>'
eq("解析 Apache 式索引", pkgmgr._parse_index(html1), {"numpy", "scipy"})
html2 = '<tr><td><a href="argon2-cffi-bindings/">argon2-cffi-bindings</a></td></tr>' \
        '<tr><td><a href="bcrypt/">bcrypt</a></td></tr>'
eq("解析表格式索引", pkgmgr._parse_index(html2), {"argon2-cffi-bindings", "bcrypt"})
eq("包名规范化", pkgmgr._parse_index('<a href="Zope_Interface/">Zope.Interface</a>'), {'zope-interface'})
# 用假抓取避免联网，验证落盘 + TTL 字段
_orig_fetch = pkgmgr._fetch_index
pkgmgr._fetch_index = lambda url: {"numpy", "msgpack"} if "chaquo" in url else {"bcrypt", "lxml"}
r = pkgmgr.refresh_catalog()
check("刷新成功", r.get("ok"), str(r))
eq("合并去重计数", r.get("count"), 4)
cat = pkgmgr.catalog()
eq("catalog.all 落地", cat.get("all"), ["bcrypt", "lxml", "msgpack", "numpy"])
check("catalog 有时间戳", cat.get("catalog_ts", 0) > 0)
check("catalog 未过期", cat.get("catalog_stale") is False)
eq("catalog 来源计数", cat.get("catalog_sources"), {"chaquo": 2, "py-extra": 2})
check("catalog.json 已落盘", (root / "pkg" / "catalog.json").is_file())
# 部分源失败仍成功
pkgmgr._fetch_index = lambda url: (_ for _ in ()).throw(OSError("network")) if "py-extra" in url else {"numpy"}
r2 = pkgmgr.refresh_catalog()
check("部分源失败仍 ok", r2.get("ok"), str(r2))
check("部分源失败有 error", bool(r2.get("error")))
# 全部失败
pkgmgr._fetch_index = lambda url: (_ for _ in ()).throw(OSError("down"))
r3 = pkgmgr.refresh_catalog()
check("全部源失败返回失败", r3.get("ok") is False, str(r3))
pkgmgr._fetch_index = _orig_fetch

print("\n[11] 扩展库依赖检测")
allow = pkgmgr.allowed_pkgs()
check("白名单含基线 requests", "requests" in allow)
check("白名单含基线 pillow", "pillow" in allow)
check("白名单含 numpy", "numpy" in allow)
check("白名单含 matplotlib", "matplotlib" in allow)
check("白名单不含任意包", "evilpkg" not in allow)
# 基线库永远满足
d0 = pkgmgr.check_deps(["requests", "pillow"])
check("基线库满足", d0["ok"] and not d0["missing"], str(d0))
# 未知库（不在白名单）判不满足
d1 = pkgmgr.check_deps(["evilpkg"])
check("未知库不满足", not d1["ok"] and "evilpkg" in d1["unknown"], str(d1))
# 运行时库未装判缺失（当前测试环境 _root 在临时目录，numpy 未装）
d2 = pkgmgr.check_deps(["numpy==1.26.2"])
check("未装的运行时库缺失", not d2["ok"] and len(d2["missing"]) == 1, str(d2))
check("缺失保留原始声明", d2["missing"][0] == "numpy==1.26.2", str(d2))
# 装齐后满足：造一个 numpy dist-info
site_dir = Path(pkgmgr._root) / "site"
(site_dir / "numpy-1.26.2.dist-info").mkdir(parents=True, exist_ok=True)
d3 = pkgmgr.check_deps(["numpy==1.26.2"])
check("装齐后满足", d3["ok"] and "numpy" in d3["satisfied"], str(d3))
# 混合：基线 + 已装 + 缺失
d4 = pkgmgr.check_deps(["requests", "numpy", "pandas"])
check("混合部分缺失", not d4["ok"] and len(d4["missing"]) == 1
      and "requests" in d4["satisfied"] and "numpy" in d4["satisfied"], str(d4))
# 非数组输入不崩
d5 = pkgmgr.check_deps("numpy")
check("非数组输入返回满足（视为无依赖）", d5["ok"], str(d5))

print("\n[12] 实时日志与清空")

def live_runner(specs, target, api, logfh):
    # 模拟 pip 边跑边输出；每次写后 logfh 应已 flush，status() 能立刻读到
    logfh.write("line-one\n")
    got_first = pkgmgr._tail_log()
    logfh.write("line-two\n")
    got_second = pkgmgr._tail_log()
    live_seen.append((got_first, got_second))
    return True, ""

live_seen = []
pkgmgr.set_runner(live_runner)
r = pkgmgr.install(["livepkg==1.0"])
check("安装成功", r["ok"] if isinstance(r, dict) else False, str(r))
check("安装中日志实时可读（行缓冲已 flush）",
      len(live_seen) == 1 and "line-one" in live_seen[0][0], str(live_seen))
check("后续行追加可读", "line-two" in live_seen[0][1], str(live_seen))
st = pkgmgr.status()
check("status 返回日志尾部", "line-two" in st.get("log", ""), str(st.get("log", "")))
clr = pkgmgr.clear_log()
check("清空日志成功", clr["ok"], str(clr))
check("清空后磁盘日志为空", pkgmgr._tail_log() == "", repr(pkgmgr._tail_log()))
check("清空后 status 日志为空", pkgmgr.status().get("log", "") == "")
# 安装中拒绝清空
pkgmgr._set_state(state=pkgmgr.STATE_RUNNING)
clr2 = pkgmgr.clear_log()
check("安装中拒绝清空", not clr2["ok"], str(clr2))
pkgmgr._set_state(state=pkgmgr.STATE_OK)
pkgmgr.set_runner(fake_runner)

# status() 在 pip 长时间运行时必须立即可返回（不会被安装锁卡住）。
# runner 里起一个闸门：进入后等待 gate，主线程此时调 status，用超时判断。
import time as _time
gate = __import__('threading').Event()
entered = __import__('threading').Event()

def gated_runner(specs, target, api, logfh):
    entered.set()
    gate.wait(5)
    return True, ""

pkgmgr.set_runner(gated_runner)
res = {}
def do_install():
    res['r'] = pkgmgr.install(["gated==1.0"])
th = __import__('threading').Thread(target=do_install, daemon=True)
th.start()
check("runner 已进入", entered.wait(3))
t0 = _time.monotonic()
st_during = pkgmgr.status()          # 若卡在 _lock 上，这里会一直阻塞
elapsed = _time.monotonic() - t0
check("安装中 status 立即可返回", elapsed < 1.0, f"耗时 {elapsed:.2f}s")
check("安装中状态是 running", st_during.get("state") == pkgmgr.STATE_RUNNING, str(st_during))
gate.set()
th.join(5)
check("闸门安装完成", res.get('r', {}).get('ok'), str(res.get('r')))
pkgmgr.set_runner(fake_runner)

print("\n======== 结果 ========")
print(f"通过 {len(PASSES)} / {len(PASSES) + len(FAILS)}")
if FAILS:
    print("失败：")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("全部通过")
