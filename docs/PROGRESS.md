# 进度台账

> 快照：2026-11-29 11:40 · 版本 **0.5.0**（versionCode 7）· 内核 `KERNEL_VERSION = 0.5.0`
>
> 这份文档记录「做到哪、验过什么、还欠什么」。需求以 `SPEC.md` 为准，任务拆分以
> `TASKS.md` 为准；两者与本文冲突时，先改前两者，再回来更新这里。

---

## 1. 批次总览

| 批次 | 目标 | 状态 | 真机验证 |
|---|---|---|---|
| B1 | 骨架跑通（Kotlin + Chaquopy + HTTP + WebView） | ✅ 完成 | 通过 |
| B2 | 扩展能装能改（扫描 / 加载 / 热重载 / 导入 / 日志 / 停止） | ✅ 完成 | 通过 |
| B3 | 能力面 P0（kv / fs / db / http / notify / task / route / port） | ✅ 完成 | 通过 |
| B3.5 | 存储管理（T6.3 提前） | ✅ 完成 | 通过 |
| B4 | 通信三层（Store / Bus / Service）+ 拓扑 | ✅ 完成 | 通过 |
| B5 | 桌面成形（宫格 / 图标 / 排序 / 快捷方式 / 卡片 / 页面栈） | ✅ 完成 | 通过 |
| B6 | 管理与投放（管理页 / 全局开关 / 备份 / 新建 / 编辑器） | ⏳ 未开始 | — |
| B7 | 稳定性（看门狗 / 重启 / 缓存 / 冷启动） | ⬜ 未开始 | — |
| B8 | 交付（示例扩展 / release / 安装说明 / 首启引导） | ⬜ 未开始 | — |

关键路径 B1 → B5 已贯通。剩余 3 个批次按 `TASKS.md` 推进。

---

## 2. 已完成内容

### B1 骨架跑通

- 版本三角落地：AGP 8.5.2 / Kotlin 1.9.24 / Chaquopy 17.2.0 / Gradle 8.7 / JDK 17 /
  compileSdk 34 / minSdk 26 / arm64-v8a。
- Chaquopy 在后台线程启动 Python，Kotlin 取回内核端口。
- Python 起 `ThreadingHTTPServer`，绑 `127.0.0.1:31000`，WebView 加载首页。
- INTERNET 权限、`network_security_config` 放行 loopback、启动图。

### B2 扩展能装能改

- 目录扫描：`manifest.json` 7 类错误各自给出可读原因，扫描期不 import 扩展代码。
- 加载器：`plugins/` append 进 `sys.path`，模块名 `<id>.<entry>`，`setup(ctx)`。
- 热重载：倒序回放撤销栈 + 清 `sys.modules` + 删 `__pycache__`。
- 故障隔离：`SyntaxError` 与 `setup` 异常只标记自己，其余扩展照常。
- zip 导入：系统文件选择器 → 解压 → 校验 → 旧版本进 `.backup/<id>/<ts>/`，数据保留。
- 日志：按扩展分文件，App 内查看最近 200 行，可复制。
- 停止：撤销全部注册、摘 `sys.modules`、释放引用；再访问按惰性加载重起。

两处与原计划的偏差：`ctx.route` 最小版提前到 B2（注册表记账需要真实注册对象）；
静态资源黑名单为计划外新增（同 origin 下不拦就能读别人的 `data/` 与源码，FR-3.6）。

### B3 能力面 P0

- `shell/platform/`：base / sandbox / android 三实现。同一份能力层逻辑在沙箱可测。
- `ctx.kv`：JSON 原子写（tmp + rename），4 MB 上限，坏文件隔离成 `kv.bad.<ts>.json`。
- `ctx.fs`：绝对路径 / `../` / 符号链接三类越界在一处拦下。
- `ctx.db`：thread-local 连接、WAL、`busy_timeout 8s`、`query()` 返回 `list[dict]`。
- `ctx.http`：requests + Retry(2)（仅幂等方法），超时 (5, 15)，可设 UA。
- `ctx.notify`：Kotlin `Notifier` + 渠道 + 点击跳 `potential://ext/<id>`。
- `ctx.task`：单调度线程 + 4 线程池，cron 五字段（`*/n`、`a,b`、`a-b`），落后 60 s 不补跑。
- `ctx.route`：`{name}` / `<name>` 路径参数，path → body → query 接线。
- `ctx.port`：31001–31999 池 + `socket.bind` 审计，停止时自动归还。
- 扩展数据迁到 `extdata/<id>/`，老数据自动迁移；`state.json` 记录运行集合。

### B3.5 存储管理（T6.3 提前）

- `ctx.cache`：`extdata/<id>/cache/`，与 `files/` 分开，可整目录清。
- `shell/storage.py`：代码 / 数据 / 日志 / 备份 / 临时 / 共享六类统计，六种清理动作。
- 存储页：总量、分类、逐扩展 kv/db/files/cache/日志明细；危险操作双点确认。
- 导入临时目录收敛到 `filesDir/tmp/`，启动清空。
- 修复 `ctx.close()` 在扩展未声明 `net` 时抛 `PermissionError` 导致卸载中断。
- 清数据采用「整目录删掉重建」，避免逐文件列举漏掉隔离文件与杂项。

### B4 通信三层

- `store.py`：`files/store.db`（SQLite WAL），key 按 owner 记账，写/删限 `<id>.` 前缀，
  读不限，单键 256 KB；`wal_autocheckpoint=64`、`journal_size_limit=0`。
- `bus.py`：单派发线程、队列上限 1024（满丢最旧）、`demo.*` 与 `*` 通配、
  `publish` 立即返回订阅者数、异常写扩展日志、不持久化。
- `service.py`：`provide(name, obj|dict)`、`ctx.use(name).method()` 同步调用；
  代理每次现查，提供方重载后仍有效；同名重复注册失败；未注册抛 `ServiceNotFound`。
- `ctx` 新增 `store` / `bus` / `service`（需权限）与 `use()` / `list_services()` /
  `list_subscribers()`。
- `GET /api/topology` + 主页「拓扑」面板。
- 内置示例 `pulse`（发事件、写 Store、提供服务）与 `counter`（订阅、累加、调服务）。
- 修复扩展 id 与 site-packages 同名导致的导入遮蔽（`loader._ensure_package`，TC-13）。

### B5 桌面成形

- `shell/desktop.py`：`layout()` / `save()` / `drop()`，布局存 `files/desktop.json`。
- 图标解析：`manifest.icon` → `icon.png/webp/svg` → `web/icon.*`，512 KB 上限，防穿越。
- 宫格：4 列自适应（`minmax(72px,1fr)`），按 `desktop.group` 分段。
- 长按菜单：打开 / 快捷方式 / 置顶 / 移除 / 停止 / 重载 / 日志。
- 编辑态：静态缩放 0.9 + × 角标；拖动用 pointer events + `elementFromPoint`，FLIP 修正。
- 卡片：`desktop.card` 指向 GET 路由，`/api/cards` 汇总，只对 running 扩展求值。
- 页面容器：一个扩展一个 WebView，栈深 6，singleTask 语义，返回键先扩展内历史。
- Activity 重建：`saveState/restoreState` 还原整条栈。
- 首屏：`window.__BOOT__` 内嵌 exts/stats/desktop/kernel，不等 XHR。
- 修复：JS 跳转改走 `Shell.open`（TC-14）；深链按扩展根 + `web/` 两次尝试（TC-15）；
  宿主切回桌面调 `__onShow()`（TC-16）。

---

## 3. 验证记录

| 批次 | 沙箱断言 | 内容 | 真机 |
|---|---|---|---|
| B3.5 | 67 项 | 统计口径、四类清理、删除保留/不保留、tmp、HTTP API、页面渲染 | 通过 |
| B4 | 85 项 | Store 前缀与持久化、Bus 通配与异常隔离、Service 调用与撤销、示例链路、拓扑 | 通过 |
| B5 | 56 项 | 布局持久化、图标解析与负向用例、卡片范围、深链回退、删除扩展清位置 | 通过 |
| **合计** | **208 项** | `tests/test_b35.py` / `test_b4.py` / `test_b5.py` | |

补充验证：

- GitHub Actions（`.github/workflows/release.yml`）上同一套 208 项测试通过，APK 发布到
  `ci-latest` Release；构建后断言签名指纹与 `ci/debug.keystore` 一致。
- 从 APK 解出 `.pyc`，用 CPython 3.10.9 复跑同一套测试，结果一致（确认打包内容与源码一致）。
- Chromium 实测长按菜单、拖动排序、移除后恢复、跨扩展跳转，控制台无 JS 报错。

---

## 4. 产物与版本

| 项 | 值 |
|---|---|
| 版本 | 0.5.0，versionCode 7 |
| 内核版本 | `loader.KERNEL_VERSION = "0.5.0"` |
| debug APK | 约 15.2 MB（`app/build/outputs/apk/debug/app-debug.apk`） |
| 内置扩展 | convert / counter / lab / pulse，均 1.0.0 |
| Python 依赖 | requests 2.34.2、pillow 11.0.0（构建时解析，未锁版本） |
| 最低系统 | Android 8.0（API 26），arm64-v8a |
| CI 构建 | `.github/workflows/release.yml`：手动触发或推 `v*` tag |
| 下载 | <https://github.com/gptuser1/potential/releases/tag/ci-latest> |

APK 与构建目录不入库；需要时按 `HANDOFF.md` §3 重建。版本历史未逐批打 tag，
0.5.0 是 B5 交付时的版本号。

---

## 5. 下一步：B6

- [ ] **T6.1 扩展管理页**：收拢列表 / 状态 / 权限 / 体积 / 启停 / 卸载 / 日志，
      补启用-禁用与体积排序
- [ ] **T6.2 全局开关**：`files/settings.json` + `/api/settings`，关闭后桌面只留内核入口，
      重启保持
- [ ] **T6.5 新建扩展**：生成 manifest + main.py + 模板页，id 校验复用 `manifest.ID_RE`
- [ ] **T6.6 最小编辑器**：读写 `main.py` / `manifest.json`，保存前备份，可回滚，
      保存后自动 reload
- [ ] **T6.4 全量备份 / 恢复**：`plugins/`（去 `.backup`）+ `extdata/` + `desktop.json` +
      `store.db` 打包；恢复前停全部扩展、校验清单、防 zip slip

验收动作写在 `TASKS.md` §B6 与 `HANDOFF.md` §6。B6 完成后版本升到 0.6.0 / versionCode 8。

---

## 6. 待确认

1. **T6.1 的形态**：独立「管理」页，还是把现有主页抽屉扩成管理面板？当前倾向独立页，
   主页只保留桌面与卡片（扩展多了以后抽屉会太长）。
2. **备份格式**：一旦发布就要向后兼容。建议首版就带 `backup.json` 元数据（版本、时间、
   扩展列表），恢复时先校验再落盘。
3. **release 签名密钥**：B8 之前要定归属（本地保管 / GitHub Secrets），不能进仓库。
