"""最小网页扩展：只用于内核测试的夹具。"""


def setup(ctx):
    def ping():
        return {"ok": True, "id": "webby"}

    ctx.route.get("/ping", ping)
    ctx.log.info("webby 已加载")
