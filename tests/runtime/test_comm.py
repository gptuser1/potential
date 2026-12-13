"""扩展间通信：shared / bus / service 的沙箱端到端测试。

shared 前缀与持久化、Bus 通配与异常隔离、Service 调用与撤销、
两个示例扩展的完整链路、拓扑 API、与存储清理的联动。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get("SRC", ROOT / "app/src/main/python"))
ASSETS = Path(os.environ.get("ASSETS", ROOT / "tests/fixtures/extensions"))
sys.path.insert(0, str(SRC))

from shell import (  # noqa: E402
    bus as bus_mod,
    loader,
    platform,
    ports,
    sched,
    server,
    service as service_mod,
    storage,
    store as store_mod,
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


root = Path(tempfile.mkdtemp(prefix="b4-"))
plugins = root / "plugins"
data = root / "files"
data.mkdir(parents=True)
for name in ("pulse", "counter", "lab"):
    shutil.copytree(ASSETS / name, plugins / name)

# ---------------------------------------------------------------- Store

print("\n[1] Store：命名空间、跨扩展读、持久化")
db_path = data / "store.db"
st = store_mod.Store(db_path)
a = store_mod.StoreAPI(SimpleNamespace(id="alpha"), st)
b = store_mod.StoreAPI(SimpleNamespace(id="beta"), st)

a.set("alpha.count", 3)
a.set("alpha.conf", {"on": True, "list": [1, 2]})
eq("B 读 A 的值", b.get("alpha.count"), 3)
eq("JSON 结构不变", a.get("alpha.conf"), {"on": True, "list": [1, 2]})
eq("不存在的键给缺省", b.get("alpha.none", "d"), "d")

try:
    a.set("beta.count", 1)
    check("写别人前缀被拒", False)
except PermissionError as e:
    check("写别人前缀被拒", "alpha." in str(e))
try:
    b.delete("alpha.count")
    check("删别人的键被拒", False)
except PermissionError:
    check("删别人的键被拒", True)
check("自己的键还在", a.get("alpha.count") == 3)
check("自己的键可删", a.delete("alpha.conf") is True)
eq("删后读不到", a.get("alpha.conf"), None)

try:
    a.set("alpha.big", "x" * (300 * 1024))
    check("超大值被拒", False)
except store_mod.StoreError:
    check("超大值被拒", True)

try:
    a.set("alpha.bad", {1, 2})
    check("不可序列化被拒", False)
except store_mod.StoreError:
    check("不可序列化被拒", True)

st2 = store_mod.Store(db_path)
eq("重开后值仍在", store_mod.StoreAPI(SimpleNamespace(id="beta"), st2).get("alpha.count"), 3)
u = st2.usage()
check("usage 统计键数", u["keys"] >= 1, u)
check("usage 有 owner 分组", any(x["owner"] == "alpha" for x in u["owners"]), u)
st2.close()

eq("前缀列表", a.keys("alpha."), ["alpha.count"])
eq("drop_owner 删掉 1 个", st.drop_owner("alpha"), 1)
eq("drop 后为空", st.get("alpha.count"), None)

# ---------------------------------------------------------------- Bus

print("\n[2] Bus：通配、异步、异常隔离")
b1 = bus_mod.Bus()
b1.start()
got = []
b1.on("demo.*", lambda p: got.append(("wild", p)), "w")
b1.on("demo.tick", lambda p: got.append(("exact", p)), "e")

eq("发布匹配 2 个", b1.publish("demo.tick", {"n": 1}), 2)
b1.publish("demo.a.b", {"n": 2})
b1.publish("demox.tick", {"n": 3})
time.sleep(0.4)
eq("通配收到 demo.tick 与 demo.a.b", len([g for g in got if g[0] == "wild"]), 2)
eq("精确只收 demo.tick", len([g for g in got if g[0] == "exact"]), 1)
eq("demox 不匹配 demo.*", all(g[1]["n"] != 3 for g in got), True)

slow_done = threading.Event()


def slow(p):
    time.sleep(0.5)
    slow_done.set()


b1.on("slow.*", slow, "s")
t0 = time.time()
b1.publish("slow.go")
dt = time.time() - t0
check("publish 不阻塞（<100ms）", dt < 0.1, f"{dt:.3f}s")
check("后台确实在执行", slow_done.wait(2.0))

ok_after = []
b1.on("boom.*", lambda p: (_ for _ in ()).throw(RuntimeError("boom")), "bad")
b1.on("boom.*", lambda p: ok_after.append(1), "good")
b1.publish("boom.x")
time.sleep(0.4)
eq("坏订阅者不影响好订阅者", len(ok_after), 1)
check("统计记录了失败", b1.stats()["failed"] >= 1, b1.stats())

sub = b1.on("off.*", lambda p: got.append(("off", p)), "o")
b1.publish("off.x")
time.sleep(0.3)
check("off 后不再收到", len([g for g in got if g[0] == "off"]) == 1)
b1.off(sub)
b1.publish("off.x")
time.sleep(0.3)
eq("退订生效", len([g for g in got if g[0] == "off"]), 1)

for bad in ("a.*.c", "a b", ""):
    try:
        b1.on(bad, lambda p: None, "x")
        check(f"非法模式被拒 {bad!r}", False)
    except ValueError:
        check(f"非法模式被拒 {bad!r}", True)

eq("owner 退订 2 个", b1.off_owner("w"), 1)
eq("退订后通配不再匹配", b1.publish("demo.tick"), 1)

topo = b1.topology()
check("topology 有 demo.tick", any(t["pattern"] == "demo.tick" for t in topo), topo)
check("topology 聚合了 owner", all(t["count"] >= 1 for t in topo), topo)
b1.stop()

# ---------------------------------------------------------------- Service

print("\n[3] Service：注册、调用、错误、撤销")
sv = service_mod.Services()

ledger = {"add": lambda x: x + 1, "total": lambda: 42}
res = sv.provide("ledger", ledger, "ledger")
eq("注册返回方法", res["methods"], ["add", "total"])

h = service_mod.Handle(sv, "ledger")
eq("调用 add", h.add(1), 2)
eq("调用 total", h.total(), 42)
eq("methods()", h.methods(), ["add", "total"])

try:
    sv.provide("ledger", {"x": lambda: 1}, "other")
    check("重名注册被拒", False)
except service_mod.ServiceError:
    check("重名注册被拒", True)

try:
    h.nope()
    check("缺方法报错", False)
except service_mod.ServiceError as e:
    check("缺方法报错含方法名", "nope" in str(e))

try:
    service_mod.Handle(sv, "ghost").x()
    check("未注册报错", False)
except service_mod.ServiceNotFound as e:
    check("未注册报错含名字", "ghost" in str(e))

sv.provide("boom", {"go": lambda: (_ for _ in ()).throw(ValueError("x"))}, "boom")
try:
    service_mod.Handle(sv, "boom").go()
    check("提供方异常被包装", False)
except service_mod.ServiceError as e:
    check("提供方异常被包装", "ValueError" in str(e))

old = service_mod.Handle(sv, "swap")
sv.provide("swap", {"v": lambda: 1}, "one")
eq("换之前", old.v(), 1)
sv.withdraw("swap", "one")
sv.provide("swap", {"v": lambda: 2}, "two")
eq("代理在提供方重载后仍有效", old.v(), 2)

callable_res = sv.provide("double", lambda x: x * 2, "d")
eq("可调用服务", service_mod.Handle(sv, "double")(21), 42)
eq("withdraw 非 owner 无效", sv.withdraw("ledger", "nobody"), False)
eq("withdraw_owner", sv.withdraw_owner("ledger"), 1)

# ---------------------------------------------------------------- 内核集成

print("\n[4] 内核集成：两个示例扩展")
k = loader.init(str(plugins), str(data))
platform.init(str(data), log=k.log, force_sandbox=True)
sched.init(k.log)
ports.init(k.log)
store_mod.init(data / "store.db", k.log)
bus_mod.init(k.log)
service_mod.init(k.log)

eq("pulse 加载", k.load("pulse").state, "running")
eq("counter 加载", k.load("counter").state, "running")

resp = server.dispatch("POST", "/ext/pulse/api/fire", "", b"", {})
eq("fire 200", resp.status, 200)
first = json.loads(resp.body)
check("fire 时 counter 在线", first["listeners"] == 1, first)
time.sleep(0.45)
resp = server.dispatch("GET", "/ext/counter/api/state", "", b"", {})
s1 = json.loads(resp.body)
eq("计数器 +1", s1["total"], 1)
eq("计数器读到脉冲的最近发布", s1["pulseLast"]["n"], 1)

server.dispatch("POST", "/ext/pulse/api/fire", "", b"", {})
time.sleep(0.45)
s2 = json.loads(server.dispatch("GET", "/ext/counter/api/state", "", b"", {}).body)
eq("再发一次变 2", s2["total"], 2)
eq("Service 问到 pulse 的发送数", (s2.get("service") or {}).get("sent"), 2)
check("Service 返回的不是 store 旧值", (s2.get("service") or {}).get("last", {}).get("n") == 2, s2.get("service"))
eq("counter 的键在自己前缀下", k.get("counter").ctx.shared.get("counter.total"), 2)
eq("pulse 能读 counter 的键", k.get("pulse").ctx.shared.get("counter.total"), 2)

try:
    k.get("counter").ctx.shared.set("pulse.hacked", 1)
    check("扩展不能改别人的前缀", False)
except PermissionError:
    check("扩展不能改别人的前缀", True)

print("\n[5] 权限门禁")
eq("lab 加载", k.load("lab").state, "running")
try:
    k.get("lab").ctx.bus.publish("x")
    check("未声明 bus 抛错", False)
except PermissionError as e:
    check("未声明 bus 抛错", "bus" in str(e))

print("\n[6] 拓扑 API")
t = json.loads(server.dispatch("GET", "/api/topology", "", b"", {}).body)
check("ok", t["ok"] is True)
subs = {x["pattern"]: x for x in t["subscriptions"]}
check("看到 demo.* 订阅", "demo.*" in subs, t["subscriptions"])
eq("订阅者是 counter", subs["demo.*"]["subs"], ["counter"])
check("store 有 counter 与 pulse", {o["owner"] for o in t["store"]["owners"]} >= {"counter", "pulse"}, t["store"])
check("bus 有统计", t["bus"]["delivered"] >= 2, t["bus"])

print("\n[7] 卸载撤销")
k.unload("counter")
t = json.loads(server.dispatch("GET", "/api/topology", "", b"", {}).body)
check("订阅随卸载消失", not any(x["pattern"] == "demo.*" for x in t["subscriptions"]), t["subscriptions"])
resp = server.dispatch("POST", "/ext/pulse/api/fire", "", b"", {})
eq("没人听时 listeners=0", json.loads(resp.body)["listeners"], 0)
eq("卸载不删 store 数据", k.get("pulse").ctx.shared.get("counter.total"), 2)
k.load("counter")
time.sleep(0.1)
check("重新加载后订阅回来", any(x["pattern"] == "demo.*" for x in json.loads(server.dispatch("GET", "/api/topology", "", b"", {}).body)["subscriptions"]))

print("\n[8] Service 在扩展间调用")
k.load("lab")

def svc_provide():
    ctx = k.get("pulse").ctx
    ctx.service.provide("pulse.info", {"last": lambda: ctx.shared.get("pulse.last")})
    ctx.route.get("/via-service", lambda: {"ok": True, **ctx.use("pulse.info").last()})

# 通过重新加载 pulse 让 setup 里注册新服务不现实（setup 是固定的），
# 这里直接在内核侧验证 Service 与 ctx.use 的接线
pctx = k.get("pulse").ctx
pctx.service.provide("probe", {"ping": lambda: "pong"})
eq("ctx.use 跨扩展可用", pctx.use("probe").ping(), "pong")
try:
    pctx.use("nope")
    check("ctx.use 未注册报错", False)
except service_mod.ServiceNotFound:
    check("ctx.use 未注册报错", True)

names = [x["name"] for x in pctx.list_services()]
check("ctx.list_services 含 pulse.info 与 probe", {"pulse.info", "probe"} <= set(names), names)
check("ctx.list_subscribers 看到 counter", [x["owner"] for x in pctx.list_subscribers("demo.tick")] == ["counter"], pctx.list_subscribers("demo.tick"))

print("\n[9] 与存储清理的联动")
ov = storage.overview(k)
eq("parts 合计 = total", sum(ov["parts"].values()), ov["total"])
check("共享库计入占用", ov["parts"]["store"] > 0, ov["parts"])

k.unload("counter")
ext = k.get("counter")
r = storage.clear_data(k, ext)
check("清数据报告删除的 store 键", r["storeKeys"] >= 2, r)
eq("counter 的键没了", store_mod.get().get("counter.total"), None)
eq("pulse 的键还在", store_mod.get().get("pulse.last") is not None, True)

print("\n[10] 删除扩展与残留")
r = storage.delete_ext(k, "pulse", keep_data=True)
check("删代码保留数据", r["ok"] and (store_mod.get().get("pulse.last") is not None))
eq("pulse 成为残留 owner", any(o["owner"] == "pulse" for o in store_mod.get().usage()["owners"]), True)
r = storage.clear_orphans(k)
check("清残留报告 store", any("store" in x for x in r["removed"]), r)
eq("pulse 的共享键被清", store_mod.get().get("pulse.last"), None)

print("\n[11] 页面")
html = server.dispatch("GET", "/", "", b"", {}).body.decode("utf-8")
check("设置里有拓扑二级页入口", "mgGo('topo')" in html)
check("拓扑二级页渲染函数存在", "function mgTopoLoad" in html)
check("存储页有共享分类", "共享" in html)

shutil.rmtree(root, ignore_errors=True)

print(f"\n{'='*54}")
print(f"通过 {len(PASSES)} 项，失败 {len(FAILS)} 项")
for f in FAILS:
    print("  ✗", f)
sys.exit(1 if FAILS else 0)
