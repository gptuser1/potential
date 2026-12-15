"""宿主桥收敛：原子能力表、请求中转、来源/权限门控、页面与 Kotlin 接线。

跑法：
    python3 tests/runtime/test_hostbridge.py
"""
import io
import json
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(ROOT / "app/src/main/python")
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    backup,
    bus,
    desktop,
    hostbridge,
    importer,
    loader,
    mount,
    mountio,
    platform,
    server,
    service,
    settings,
    store as store_mod,
    watchdog,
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


root = Path(tempfile.mkdtemp(prefix="host-"))
plugins = root / "plugins"
data = root / "files"
plugins.mkdir()
data.mkdir(parents=True)

settings.init(data)
desktop.init(data)
store_mod.init(data / "store.db")
service.init()
bus.init()
k = loader.init(plugins, data)
watchdog.init(k.log, timeout=5)
mount.init(data, io=mountio.LocalDirIO(root))


def make_ext(ext_id, perms=None):
    d = plugins / ext_id
    d.mkdir()
    (d / "manifest.json").write_text(
        json.dumps(
            {
                "id": ext_id, "name": ext_id, "version": "1.0.0",
                "entry": "main", "permissions": perms or [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (d / "main.py").write_text("def setup(ctx):\n    pass\n", encoding="utf-8")


make_ext("stor", ["storage"])
make_ext("neter", ["net"])
make_ext("plain", [])
k.scan()


class FakeHost(platform.Host):
    """模拟嵌入式宿主：能力全开，原子动作记录调用并按预设返回。"""

    name = "fake"

    def __init__(self):
        self.calls = []
        self.pick_result = {
            "ok": True, "uri": "content://docs/1", "name": "doc.txt",
            "size": 5, "mime": "text/plain", "path": "",
        }
        self.mount_result = {"ok": True, "uri": str(root / "tree"), "name": "photos"}
        self.clip = ""

    def capabilities(self):
        return {
            "notify": True, "cancel_notify": True,
            "pick_document": True, "request_mount": True,
            "share_file": True, "open_external": True,
            "clipboard": True, "save_download": True,
            "restart_kernel": True, "clear_web_cache": True,
            "mount": True, "pkgs": True,
        }

    def pick_document(self, mime="*/*"):
        self.calls.append(("pick_document", mime))
        return dict(self.pick_result)

    def request_mount(self):
        self.calls.append(("request_mount",))
        return dict(self.mount_result)

    def share_file(self, path, mime="", title=""):
        self.calls.append(("share_file", path, mime, title))
        return {"ok": True}

    def open_external(self, url):
        self.calls.append(("open_external", url))
        return True

    def clipboard(self, action="read", text=""):
        self.calls.append(("clipboard", action, text))
        if action == "write":
            self.clip = text
            return {"ok": True}
        return {"ok": True, "text": self.clip}

    def save_download(self, path, name="", mime=""):
        self.calls.append(("save_download", path, name, mime))
        return {"ok": True, "path": "Downloads/" + name}

    def restart_kernel(self):
        self.calls.append(("restart_kernel",))
        return True

    def clear_web_cache(self):
        self.calls.append(("clear_web_cache",))
        return True


fake = FakeHost()
platform._instance = fake


def call(method, path, payload=None, raw=None, headers=None):
    body = raw
    if body is None and payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    path, _, query = path.partition("?")
    return server.dispatch(method, path, query, body or b"", headers or {})


def jcall(method, path, payload=None, headers=None):
    r = call(method, path, payload, headers=headers)
    try:
        return r.status, json.loads(r.body.decode("utf-8"))
    except ValueError:
        return r.status, {"_text": r.body.decode("utf-8", "replace")}


def textcall(method, path, headers=None):
    r = call(method, path, headers=headers)
    return r.status, r.body.decode("utf-8", "replace")


SHELL = {"Referer": "http://127.0.0.1:31000/"}
LITE = {"Referer": "http://127.0.0.1:31000/lite"}


def ext_ref(ext_id):
    return {"Referer": f"http://127.0.0.1:31000/ext/{ext_id}/"}


def staged_file(name, blob):
    p = data / "tmp" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(blob)
    return p


# ---------------------------------------------------------------- 1. 能力表

print("\n[1] 能力表：单一清单、snake_case、系统宿主保守返回")

caps = platform.SystemHost(root).capabilities()
expected = {
    "notify", "cancel_notify", "pick_document", "request_mount", "share_file",
    "open_external", "clipboard", "save_download", "restart_kernel",
    "clear_web_cache", "mount", "pkgs",
}
check("能力键与设计表一致", set(caps) == expected, str(sorted(caps)))
check("不再保留旧 camelCase 键", not any(
    key in caps for key in ("pickZip", "pickMount", "restartKernel", "clearWebCache", "openBrowser")
))
check("能力键全是 snake_case", all(key == key.lower() and " " not in key for key in caps))

syshost = platform.SystemHost(root)
res = syshost.pick_document()
check("系统宿主 pick_document 返回不支持", res.get("ok") is False and "不支持" in res.get("error", ""), str(res))
check("系统宿主 request_mount 返回不支持", syshost.request_mount().get("ok") is False)
check("系统宿主 share_file 返回不支持", syshost.share_file("/tmp/x").get("ok") is False)
check("系统宿主 open_external 为 False", syshost.open_external("https://example.com") is False)
check("系统宿主 clipboard 返回不支持", syshost.clipboard("read").get("ok") is False)
check("系统宿主 save_download 返回不支持", syshost.save_download("/tmp/x").get("ok") is False)
check("系统宿主 restart_kernel 为 False", syshost.restart_kernel() is False)
check("系统宿主 clear_web_cache 为 False", syshost.clear_web_cache() is False)

# ---------------------------------------------------------------- 2. 请求中转

print("\n[2] hostbridge：请求 id、等待、回调、暂存文件读取")

rid = hostbridge.begin("pick_document")
check("request id 是 32 位 hex", len(rid) == 32 and all(c in "0123456789abcdef" for c in rid))
box = {}


def waiter():
    box["res"] = hostbridge.wait(rid, timeout=2.0)


t = threading.Thread(target=waiter)
t.start()
time.sleep(0.05)
r = hostbridge.on_result(rid, json.dumps({"ok": True, "name": "x.zip"}))
t.join(2.0)
check("on_result 命中等待者", r.get("ok") is True)
eq("wait 返回回调结果", box.get("res", {}).get("name"), "x.zip")
r = hostbridge.on_result("not-a-request", "{}")
check("未知 request id 返回错误", r.get("ok") is False)

rid2 = hostbridge.begin("pick_document")
t0 = time.time()
r = hostbridge.wait(rid2, timeout=0.05)
check("等待超时返回错误", r.get("ok") is False and "超时" in r.get("error", ""), str(r))
check("超时后清理等待者", rid2 not in hostbridge._waiters)

rid3 = hostbridge.begin("pick_document")
hostbridge.drop(rid3)
check("drop 后再等立即失效", hostbridge.wait(rid3, timeout=0.05).get("ok") is False)

p = staged_file("picked.bin", b"hello")
out = hostbridge.read_picked({"path": str(p)})
eq("read_picked 读内容", out, b"hello")
check("read_picked 读完删除", not p.exists())
try:
    hostbridge.read_picked({})
    check("read_picked 缺路径报错", False, "没抛异常")
except FileNotFoundError:
    check("read_picked 缺路径报错", True)

# ---------------------------------------------------------------- 3. /api/host/*

print("\n[3] /api/host/*：来源校验与扩展权限")

status, d = jcall("POST", "/api/host/pick_document", {"mime": "text/plain"}, headers=SHELL)
eq("内核页面选文档 200", status, 200)
check("返回宿主结果", d.get("name") == "doc.txt", str(d))
check("宿主收到 mime 参数", ("pick_document", "text/plain") in fake.calls)

status, d = jcall("POST", "/api/host/pick_document", {}, headers=LITE)
eq("lite 页面也能调用", status, 200)

status, d = jcall("POST", "/api/host/pick_document", {}, headers={})
eq("无来源被拒 403", status, 403)
check("提示来源校验", "来源" in d.get("error", ""), str(d))

status, d = jcall("POST", "/api/host/pick_document", {}, headers=ext_ref("plain"))
eq("扩展缺 storage 权限被拒 403", status, 403)
check("提示未声明权限", "storage" in d.get("error", ""), str(d))

status, d = jcall("POST", "/api/host/pick_document", {}, headers=ext_ref("stor"))
eq("扩展带 storage 权限可调用", status, 200)

status, d = jcall("POST", "/api/host/open_external", {"url": "https://example.com"}, headers=ext_ref("plain"))
eq("open_external 缺 net 被拒", status, 403)
status, d = jcall("POST", "/api/host/open_external", {"url": "https://example.com"}, headers=ext_ref("neter"))
eq("open_external 带 net 可调用", status, 200)

status, d = jcall("POST", "/api/host/restart_kernel", {}, headers=ext_ref("stor"))
eq("扩展不能重启内核", status, 403)
status, d = jcall("POST", "/api/host/restart_kernel", {}, headers=SHELL)
eq("内核页面可重启", status, 200)
status, d = jcall("POST", "/api/host/clear_web_cache", {}, headers=ext_ref("stor"))
eq("扩展不能清缓存", status, 403)
status, d = jcall("POST", "/api/host/clear_web_cache", {}, headers=SHELL)
eq("内核页面可清缓存", status, 200)

status, d = jcall("POST", "/api/host/clipboard", {"action": "write", "text": "abc"}, headers=SHELL)
eq("剪贴板写入 200", status, 200)
status, d = jcall("POST", "/api/host/clipboard", {"action": "read"}, headers=SHELL)
check("剪贴板读取返回文本", d.get("text") == "abc", str(d))
status, d = jcall("POST", "/api/host/clipboard", {"action": "bad"}, headers=SHELL)
eq("剪贴板非法 action 400", status, 400)

inside = data / "sample.txt"
inside.write_text("hi", encoding="utf-8")
status, d = jcall("POST", "/api/host/share_file", {"path": str(inside), "mime": "text/plain", "title": "样本"}, headers=SHELL)
eq("分享应用内文件 200", status, 200)
status, d = jcall("POST", "/api/host/save_download", {"path": str(inside), "name": "sample.txt"}, headers=SHELL)
eq("保存下载 200", status, 200)
status, d = jcall("POST", "/api/host/share_file", {"path": "/etc/passwd"}, headers=SHELL)
eq("分享应用外路径 403", status, 403)
status, d = jcall("POST", "/api/host/save_download", {"path": "/etc/passwd"}, headers=SHELL)
eq("保存应用外路径 403", status, 403)

status, d = jcall("POST", "/api/host/request_mount", {}, headers=ext_ref("stor"))
eq("扩展可请求目录授权", status, 200)
check("返回 tree uri 与建议名", d.get("name") == "photos", str(d))

status, d = jcall("GET", "/api/host/pick_document", headers=SHELL)
eq("宿主能力只接受 POST", status, 405)
status, d = jcall("POST", "/api/host/nope", {}, headers=SHELL)
eq("未知宿主能力 404", status, 404)

# ---------------------------------------------------------------- 4. 内核业务编排

print("\n[4] 内核路由：挑完文件后由 Python 决定怎么用")

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("picked-ext/manifest.json", json.dumps({
        "id": "picked-ext", "name": "picked-ext", "version": "1.0.0",
        "entry": "main", "permissions": [],
    }))
    z.writestr("picked-ext/main.py", "def setup(ctx):\n    pass\n")
zbytes = buf.getvalue()
p = staged_file("pick-import.zip", zbytes)
fake.pick_result = {
    "ok": True, "uri": "content://docs/import", "name": "pick-import.zip",
    "size": len(zbytes), "mime": "application/zip", "path": str(p),
}
status, d = jcall("POST", "/api/import/pick", {}, headers=SHELL)
eq("导入选择 200", status, 200)
check("zip 已安装", d.get("ok") is True and (plugins / "picked-ext").is_dir(), str(d)[:120])
check("暂存副本已清理", not p.exists())

status, d = jcall("POST", "/api/import/pick", {}, headers={})
eq("导入选择也校验来源", status, 403)

fake.pick_result = {"ok": False, "cancelled": True, "error": "已取消选择"}
status, d = jcall("POST", "/api/import/pick", {}, headers=SHELL)
eq("取消选择返回 200 + cancelled", status, 200)
check("标记 cancelled", d.get("cancelled") is True)

tree = root / "tree"
tree.mkdir(parents=True, exist_ok=True)
fake.mount_result = {"ok": True, "uri": str(tree), "name": "photos"}
status, d = jcall("POST", "/api/mounts/pick", {}, headers=SHELL)
eq("选择目录并挂载 200", status, 200)
check("挂载卷已登记", d.get("name") == "photos" and "photos" in mount.get().names(), str(d))
check("默认只读", mount.get().list()[0]["mode"] == "ro", str(mount.get().list()))

# ---------------------------------------------------------------- 5. 旧桥兼容

print("\n[5] legacy_pick：旧 JS 方法仍走同一套原子能力")

p2 = staged_file("legacy.zip", zbytes)
fake.pick_result = {
    "ok": True, "uri": "content://docs/legacy", "name": "legacy.zip",
    "size": len(zbytes), "mime": "application/zip", "path": str(p2),
}
out = json.loads(hostbridge.legacy_pick("import"))
eq("旧 import 回调名", out.get("callback"), "__importResult")
inner = json.loads(out.get("json", "{}"))
check("旧 import 仍能安装", inner.get("ok") is True, str(inner)[:120])

fake.mount_result = {"ok": True, "uri": str(tree), "name": "legacy-vol"}
out = json.loads(hostbridge.legacy_pick("mount"))
eq("旧 mount 回调名", out.get("callback"), "__mountResult")
inner = json.loads(out.get("json", "{}"))
check("旧 mount 仍能挂载", inner.get("ok") is True and inner.get("name") == "legacy-vol", str(inner))

# ---------------------------------------------------------------- 6. 页面与静态接线

print("\n[6] 页面：能力清单注入、走内核 API、不再直连 Shell")

status, html = textcall("GET", "/")
eq("首页 200", status, 200)
check("注入新能力清单", '"pick_document": true' in html and '"request_mount": true' in html)
check("页面走导入选择接口", "/api/import/pick" in html)
check("页面走目录选择接口", "/api/mounts/pick" in html)
check("页面走宿主接口", "/api/host/restart_kernel" in html and "/api/host/clear_web_cache" in html)
check("页面不再调 Shell.pickZip", "Shell.pickZip" not in html and "Shell.pickMount" not in html)
check("页面从 __hostCaps 直接取能力", "window.__hostCaps && window.__hostCaps[name]" in html)

status, lite = textcall("GET", "/lite")
eq("lite 页 200", status, 200)
check("lite 走新接口", "/api/import/pick" in lite and "/api/mounts/pick" in lite)
check("lite 不调旧桥", "Shell.pickZip" not in lite and "Shell.pickMount" not in lite)
check("lite 注入新能力键", '"pick_document": true' in lite)

from shell import nav_assets  # noqa: E402

check("导航用 hostCaps 判断桌面", "IS_DESK: !!window.__hostCaps" in nav_assets.NAV_JS)

print("\n[7] Kotlin / Manifest 静态接线")

kt_dir = ROOT / "app/src/main/java/com/potential/shell"
host_kt = (kt_dir / "HostBridge.kt").read_text(encoding="utf-8")
main_kt = (kt_dir / "MainActivity.kt").read_text(encoding="utf-8")
manifest = (ROOT / "app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")

for fn in ("pickDocument", "requestMount", "shareFile", "openExternal",
           "clipboard", "saveDownload", "restartKernel", "clearWebCache",
           "stageDocument", "stageMount", "deliver"):
    check(f"HostBridge 暴露 {fn}", f"fun {fn}(" in host_kt)
check("HostBridge 回调 Python 中转", "shell.hostbridge" in host_kt and "on_result" in host_kt)
check("HostBridge 不再认识业务模块", all(
    m not in host_kt for m in ("shell.importer", "shell.backup", "shell.mount")
))
check("MainActivity 不再直接做导入/恢复/挂载业务", all(
    m not in main_kt for m in ("importZip", "restoreZip", "grantMount",
                               "shell.importer", "shell.backup", "shell.mount")
))
check("MainActivity 统一启动选择器", "launchPickDocument" in main_kt and "launchRequestMount" in main_kt)
check("MainActivity 挂载 HostBridge", "HostBridge.attach(this)" in main_kt and "HostBridge.detach(this)" in main_kt)
check("页面桥仍保留导航与版本", all(
    f"fun {fn}(" in main_kt for fn in ("open", "back", "version")
))
check("旧桥方法标记废弃", main_kt.count("@Deprecated") >= 3)
check("FileProvider 已登记", "FileProvider" in manifest and "file_paths" in manifest)
check("file_paths 资源存在", (ROOT / "app/src/main/res/xml/file_paths.xml").is_file())

print("\n" + "=" * 58)
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
if FAILS:
    for f in FAILS:
        print("  FAIL", f)
    sys.exit(1)
shutil.rmtree(root, ignore_errors=True)
