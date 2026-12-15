"""远端仓库：配置、镜像候选、清单、按需下载、安装与更新。

跑法：
    python3 tests/delivery/test_repo.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
sys.path.insert(0, str(SRC))

from shell import desktop, loader, repo, server, settings  # noqa: E402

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


root = Path(tempfile.mkdtemp(prefix="repo-"))
plugins = root / "plugins"
data = root / "files"
remote = root / "remote"
plugins.mkdir()
data.mkdir()
remote.mkdir()

MAIN_V1 = """def setup(ctx):
    def ping():
        return {"ok": True, "v": 1}

    def count():
        return {"ok": True, "n": ctx.kv.get("n", 0)}

    def bump():
        n = ctx.kv.get("n", 0) + 1
        ctx.kv.set("n", n)
        return {"ok": True, "n": n}

    ctx.route.get("/ping", ping)
    ctx.route.get("/count", count)
    ctx.route.post("/bump", bump)
"""
MAIN_V2 = MAIN_V1.replace('"v": 1', '"v": 2')


def write_ext(ext_id, version, code):
    d = remote / ext_id
    (d / "web").mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(
        json.dumps(
            {
                "id": ext_id,
                "name": "远端示例",
                "version": version,
                "entry": "main",
                "permissions": [],
                "web": "web/index.html",
                "color": "#7C5CFF",
                "description": "从远端仓库获取",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (d / "main.py").write_text(code, encoding="utf-8")
    (d / "web/index.html").write_text(
        "<!doctype html><html><body>remote page</body></html>\n",
        encoding="utf-8",
    )


write_ext("remote-demo", "1.0.0", MAIN_V1)
(remote / "broken").mkdir()
(remote / "broken/manifest.json").write_text(
    json.dumps({"id": "broken", "name": "Broken", "version": "1.0.0", "entry": "main"}),
    encoding="utf-8",
)
(remote / "broken/main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")


def index(version="1.0.0", extra=None):
    items = [
        {
            "id": "remote-demo",
            "name": "远端示例",
            "version": version,
            "description": "从远端仓库获取",
            "color": "#7C5CFF",
            "permissions": [],
            "path": "remote-demo",
            "files": ["manifest.json", "main.py", "web/index.html"],
        },
        {
            "id": "broken",
            "name": "缺文件",
            "version": "1.0.0",
            "path": "broken",
            "files": ["manifest.json", "missing.py"],
        },
        {
            "id": "escape",
            "name": "越界",
            "version": "1.0.0",
            "path": "../escape",
            "files": ["manifest.json"],
        },
    ]
    return {
        "schema": 1,
        "name": "测试仓库",
        "updated": "2026-11-29",
        "extensions": items + (extra or []),
    }


(remote / "index.json").write_text(
    json.dumps(index(), ensure_ascii=False), encoding="utf-8"
)

REQUESTS = []


class Handler(SimpleHTTPRequestHandler):

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        REQUESTS.append(self.path)
        super().do_GET()


httpd = ThreadingHTTPServer(
    ("127.0.0.1", 0), partial(Handler, directory=str(remote))
)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_address[1]}"

settings.init(data)
desktop.init(data)
k = loader.init(plugins, data)
repo.init(data)
repo.set_config(url=BASE, branch="main", mirror="")
print(f"repo test server: {BASE}")


def call(method, path, body=None):
    p, _, q = path.partition("?")
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    r = server.dispatch(method, p, q, raw, {})
    try:
        return r.status, json.loads(r.body)
    except ValueError:
        return r.status, r.body.decode("utf-8", "replace")


def reqs(path):
    return [x for x in REQUESTS if x.split("?", 1)[0] == path]


print("\n[1] 配置与镜像候选")

eq("默认仓库保存", repo.get_config()["url"], BASE)
eq(
    "配置文件落盘",
    json.loads((data / "repo.json").read_text(encoding="utf-8"))["url"],
    BASE,
)

status, d = call("GET", "/api/repo")
eq("仓库状态 200", status, 200)
eq("仓库状态默认源", d["defaultRepo"], "https://github.com/gptuser1/potential-extensions")
check("内置镜像 >= 4", len(d["mirrors"]) >= 4, d["mirrors"])

eq(
    "仓库状态默认线路",
    d["defaultSource"],
    "auto",
)
check("内置线路可选", any(x["value"] == "custom" for x in d["sources"]), d["sources"])

repo.set_config(url="https://github.com/gptuser1/potential-extensions")
raw = "https://raw.githubusercontent.com/gptuser1/potential-extensions/main/x.py"
cands = repo._candidates(raw)
eq("GitHub 首个候选", cands[0], raw)
eq(
    "GitHub 末个候选",
    cands[-1],
    "https://ghproxy.net/" + raw,
)
check("GitHub 候选含镜像与直连", len(cands) >= 8, len(cands))

repo.set_config(mirror="https://my.proxy/{url}")
eq("自定义模板镜像", repo._candidates(raw)[0], "https://my.proxy/" + raw)
repo.set_config(mirror="https://my.proxy")
eq("自定义前缀镜像", repo._candidates(raw)[0], "https://my.proxy/" + raw)

repo.set_config(source="direct", mirror="")
eq("直连线路", repo._candidates(raw), [raw])
repo.set_config(source="jsdelivr", mirror="")
check(
    "jsDelivr 线路",
    all("cdn.jsdelivr.net" in u or "fastly.jsdelivr.net" in u or "gcore.jsdelivr.net" in u
        for u in repo._candidates(raw)),
    repo._candidates(raw),
)
repo.set_config(source="mirror", mirror="https://my.proxy/{url}")
eq("指定镜像线路", repo._candidates(raw), ["https://my.proxy/" + raw])
repo.set_config(source="https://my.proxy/", mirror="")
eq("内置镜像可直接选", repo.get_config()["mirror"], "https://my.proxy/")
eq("内置镜像线路", repo.get_config()["source"], "mirror")
repo.set_config(source="auto", mirror="")

# 测速扩展的镜像 service 弱依赖注入
from shell import service as svc_mod  # noqa: E402

raw_gh = "https://raw.githubusercontent.com/gptuser1/potential-extensions/main/x.py"
svc = svc_mod.init()
check("无测速服务时首个候选仍为直连", repo._candidates(raw_gh)[0] == raw_gh)
svc.provide("gh-mirror-bench.mirror", {"best": lambda: {
    "ok": True, "mirror": "https://fast.example/", "eq": 0.2, "at": 1, "age": 1,
}}, "test-bench")
eq("测速镜像插到候选最前", repo._candidates(raw_gh)[0],
   "https://fast.example/" + raw_gh)
check("测速镜像不重复", repo._candidates(raw_gh).count("https://fast.example/" + raw_gh) == 1)
# 服务报 ok=false 时降级到直连
svc.withdraw("gh-mirror-bench.mirror", "test-bench")
svc.provide("gh-mirror-bench.mirror", {"best": lambda: {"ok": False, "reason": "stale"}}, "test-bench")
eq("测速无结果时降级直连", repo._candidates(raw_gh)[0], raw_gh)
# 服务抛异常时降级，不影响仓库下载
svc.withdraw("gh-mirror-bench.mirror", "test-bench")
svc.provide("gh-mirror-bench.mirror", {"best": lambda: (_ for _ in ()).throw(RuntimeError("boom"))}, "test-bench")
eq("测速服务异常时降级直连", repo._candidates(raw_gh)[0], raw_gh)
svc.withdraw("gh-mirror-bench.mirror", "test-bench")

for bad in (
    {"url": "http://example.com/x"},
    {"branch": "../main"},
    {"mirror": "ftp://mirror/x"},
):
    try:
        repo.set_config(**bad)
        check(f"拒绝非法配置 {bad}", False)
    except repo.RepoError:
        check(f"拒绝非法配置 {bad}", True)

repo.set_config(url=BASE, branch="main", mirror="")


print("\n[2] 清单拉取与缓存")

d = repo.refresh()
eq("清单扩展数（跳过越界项）", len(d["index"]["extensions"]), 2)
eq("清单名称", d["index"]["name"], "测试仓库")
eq("远端扩展 id", d["index"]["extensions"][0]["id"], "remote-demo")
check("清单记录来源", "127.0.0.1" in d["source"], d["source"])
check("清请求命中 index", reqs("/index.json"), REQUESTS)

st = repo.state()
eq("缓存就绪", st["cache"]["ready"], True)
eq("缓存扩展数", len(st["cache"]["index"]["extensions"]), 2)
check("缓存文件存在", (data / "repo-cache.json").is_file())

# 重启后仍能读到配置与缓存
repo.init(data)
eq("重启后仓库配置", repo.get_config()["url"], BASE)
eq("重启后缓存就绪", repo.state()["cache"]["ready"], True)


print("\n[3] 按需下载与安装")

REQUESTS.clear()
res = repo.install(k, "remote-demo")
eq("安装返回 ok", res["ok"], True)
eq("安装 id", res["id"], "remote-demo")
eq("下载文件数", res["repo"]["files"], 3)
check("只请求所选扩展", all(x.startswith("/remote-demo/") for x in REQUESTS if x != "/index.json"), REQUESTS)
check("未请求 broken", not any("/broken/" in x for x in REQUESTS), REQUESTS)
eq("安装后运行", k.get("remote-demo").state, "running")

status, d = call("GET", "/ext/remote-demo/api/ping")
eq("远端路由可调用", status, 200)
eq("远端代码版本", d["v"], 1)

status, html = call("GET", "/ext/remote-demo/")
eq("远端页面可打开", status, 200)
check("远端页面内容", "remote page" in html, str(html)[:120])

status, d = call("POST", "/ext/remote-demo/api/bump")
eq("写入 KV", d["n"], 1)


print("\n[4] 更新保留数据")

write_ext("remote-demo", "1.0.1", MAIN_V2)
(remote / "index.json").write_text(
    json.dumps(index("1.0.1"), ensure_ascii=False), encoding="utf-8"
)
repo.refresh()
res = repo.install(k, "remote-demo")
eq("更新版本", res["version"], "1.0.1")
status, d = call("GET", "/ext/remote-demo/api/ping")
eq("新代码生效", d["v"], 2)
status, d = call("GET", "/ext/remote-demo/api/count")
eq("更新保留 KV", d["n"], 1)


print("\n[5] 失败与边界")

try:
    repo.install(k, "broken")
    check("缺文件安装失败", False)
except repo.RepoError as e:
    check("缺文件安装失败", True, str(e))
check("失败不留目录", not (plugins / "broken").exists())

try:
    repo.install(k, "nope")
    check("未知扩展报错", False)
except repo.RepoError as e:
    eq("未知扩展 404", e.status, 404)

status, d = call("POST", "/api/repo/install", {"id": "nope"})
eq("未知扩展 API 404", status, 404)
check("未知扩展错误文案", "没有扩展" in d.get("error", ""), d)

status, d = call("POST", "/api/repo/install", {"id": "remote-demo"})
eq("安装 API 200", status, 200)
eq("安装 API 返回 id", d["id"], "remote-demo")
check("安装 API 返回扩展", d["ext"]["state"] == "running", d.get("ext"))

status, d = call("POST", "/api/repo/refresh")
eq("刷新 API 200", status, 200)
eq("刷新 API 扩展数", len(d["index"]["extensions"]), 2)

# 非法 index
(remote / "index.json").write_text("{not json", encoding="utf-8")
try:
    repo.refresh()
    check("坏清单报错", False)
except repo.RepoError as e:
    check("坏清单报错", True, str(e))

print("\n[6] 仓库清单 deps 解析")
ent = repo._entry({
    "id": "plot", "name": "绘图", "version": "1.0.0",
    "path": "plot", "files": ["manifest.json", "main.py"],
    "deps": ["matplotlib", "numpy==1.26.2", "bad name", "matplotlib"],
})
eq("解析出合法 deps", ent["deps"], ["matplotlib", "numpy==1.26.2"])
ent2 = repo._entry({
    "id": "plot2", "name": "绘图2", "version": "1.0.0",
    "path": "plot2", "files": ["manifest.json"],
})
eq("无 deps 默认为空数组", ent2["deps"], [])

(httpd.shutdown(), httpd.server_close())
print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)

shutil.rmtree(root, ignore_errors=True)
