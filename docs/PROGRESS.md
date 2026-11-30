# 进度台账

> 快照：2026-11-29 · 版本 **0.7.3**（versionCode 12）· 内核 `KERNEL_VERSION = 0.7.3`
>
> 这份文档记录「做到哪、验过什么、还欠什么」。需求以 `SPEC.md` 为准；两者与本文冲突时，
> 先改 SPEC，再回来更新这里。

## 0. 拆分方法论（原 TASKS.md，压缩收录）

任务按**交付批次**拆，不按模块：真正的推进单位是「一次可验证的交付」——
我写代码 → 构建 APK → 你安装 → 30 秒验证 → 反馈 → 下一批。每个批次必须满足：
产出一个可安装的 APK；有一个 30 秒内做完的验证动作；失败时问题范围能收敛到本批内。

验证分两方：沙箱（编译、Python 单测、静态检查、APK 结构）约占 40%，真机（安装、界面、
通知、后台存活、权限）约占 60%。为了把沙箱占比做大，Python 能力层采用 backend 抽象
（Android 走 Chaquopy 桥，沙箱走 mock），同一份逻辑两处都能跑。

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
| B6 | 管理与投放（管理页 / 全局开关 / 备份 / 新建 / 编辑器） | ✅ 沙箱完成 | 待验证 |
| B7 | 稳定性（看门狗 / 重启 / 缓存 / 冷启动） | ✅ 沙箱完成 | 待验证 |
| B8 | 交付（示例扩展 / release / 安装说明 / 首启引导） | ⏳ 下一步 | — |

关键路径 B1 → B5 已贯通，B6 管理与投放、B7 稳定性已落地。剩余 B8 交付。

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

**B5 补遗：设置收敛与个性化**（未升版本号，纯前端 + 设置字段）

- 右上角 `⋯` 收敛成单一「设置」入口；原平铺的能力归位到设置各级：
  导入 zip / 重扫 → 扩展组，通信拓扑 / 存储 → 运行时与数据组（删独立面板），
  编辑桌面 / 隐藏恢复 → 新增「个性化」组。
- `shell/settings.py` 新增 `ui` 子对象（theme / view / density / font / accent / cards /
  collapsed），合并式更新 + 枚举校验，非法值回退默认；写进同一个 `settings.json`，
  随「备份与恢复」整份迁移。`/api/settings` POST 支持 `ui`。
- 个性化二级页：主题（深 / 纯黑）、视图（宫格 / 列表）、图标密度、字号、强调色、
  卡片开关、分组折叠、编辑桌面、隐藏图标恢复、卡片刷新间隔（从内核参数移入）。
- 列表视图与宫格共用 `.tile` DOM，只切容器 class，长按 / 拖动 / 编辑态全部复用。
  纯黑主题只换 CSS 变量，不动 Kotlin 宿主、`color-scheme` 保持 dark。
- 外观只作用于桌面壳，不影响扩展自己的 WebView 页面。
- 测试：三套沙箱 67 + 85 + 73 = 225 项全过；手机视口 390×844 实测切换无 JS 错误。

**B5 补遗：桌面美化与外挂主题包**（未升版本号，内核改造 + 扩展仓库主题包）
- 主界面每个分组改为毛玻璃面板：边框 + 圆角 + 间距 + `backdrop-filter`，背景加柔和光晕；
  右上角的「收起 ▴」按钮从主界面移除（折叠功能仍可在设置里操作）。
- 主题外挂（oh-my-zsh 式）：新增 `type: theme` 扩展类型，主题包从扩展仓库安装，
  不在桌面占图标；`manifest.theme` 指向 CSS，首屏注入 `<style data-skin>`，
  `ui.skin` 选择后切 `disabled` 即时生效、零请求；CSS 注入前清洗 `</style`/`@import`/执行向量。
- 样式变量化：`--glass` / `--glow1/2` / `--pane-radius/blur/sat/pad/gap` 供主题覆写。
- 规范见 `docs/features/themes/README.md`，示例包 `potential-extensions/theme-midnight/`。


### B6 管理与投放

- **设置页**：独立面板改为多级目录，根目录按「扩展 / 运行时 / 关于」分组；
  「管理扩展」子页收拢列表、状态、版本、权限、体积、启停、卸载、日志与编辑，
  内核参数、存储、备份与恢复、关于各自成独立子页，二级页左上角返回。
- **关于页**：程序名、简介、版本与内核版本、CPython / 平台 / WebView / Android、
  扩展数量、看门狗、运行时长、定时任务与端口，以及源码仓库 / 扩展仓库外链。
- **禁用与总开关**：`settings.json` 保存 `extensionsEnabled` 与 `disabled`；
  禁用后扩展不加载、不被页面访问惰性拉起、重启不恢复；关闭总开关时记录运行快照并全部下线，
  重新打开按快照恢复；桌面只保留内核入口。
- **创建扩展**：管理页只保留「创建扩展」向导，不再提供快速模板入口。向导分步填写基本信息（说明 / 颜色 / 权限 /
  卡片 / 是否要页面）、`main.py`、`index.html`，最后确认清单预览；服务端先校验 id、
  Python 语法、`setup`、权限白名单再落盘，创建后自动扫描并加载。
- **最小编辑器**：允许入口 `.py`、`manifest.json` 与清单声明的页面（如 `web/index.html`），
  单文件 512 KB 上限；保存前整份备份到 `.backup/<id>/<stamp>/`（保留 10 份），保存后自动重载；
  改坏代码 / 清单会标红，可在编辑器里一键回滚。
- **全量备份 / 恢复**：新增 `shell/backup.py`，打包 `plugins/`（去 `.backup`）、`extdata/`、
  `store.db`（SQLite backup API 取一致快照）、`desktop.json`、`state.json`、`settings.json`；
  备份落在 `plugins` 同级的 `backups/`，可在文件管理器里取走。恢复前停全部扩展并关闭 Store 连接，
  校验每份 manifest 后整份替换，再用备份的 state 恢复运行集合。
- **Kotlin 桥**：桌面新增 `Shell.pickBackup()`，选中的 zip 交给 `shell.backup.restore_json`
  执行恢复；扩展 WebView 仍然不挂桥。

### B7 稳定性

- **看门狗**：新增 `shell/watchdog.py`。按线程登记 deadline，监控线程每 50 ms 扫描；
  超时 dump 调用栈并注入 `CallTimeout`（`BaseException` 子类），随后由独立线程
  `loader.stop_ext`：teardown、撤销注册、摘模块、标记 `stopped`。覆盖扩展 HTTP
  handler / 总线订阅者 / 定时任务 / 桌面卡片；HTTP 返回 504，其他路径记日志并让
  派发线程存活。`ensure_loaded` 不会把 stopped 扩展惰性拉起，只有手动 load / reload /
  enable 才恢复。默认时限 5 s，可在设置页「内核参数」按 2–120 s 调整；`/api/state` 暴露超时统计。
- **内核参数**：设置页「内核参数」子页提供看门狗、HTTP 读取超时、桌面卡片刷新间隔三项设置，
  写入 `settings.json`；看门狗与 HTTP 超时对后续调用生效，卡片刷新由页面即时重设定时器。
- **重启运行时**：Chaquopy 的 `Python.start()` 一个进程只能一次，因此重启落为进程级——
  桥 `Shell.restartKernel()` → `Intent.makeRestartActivityTask` + `exit(0)`；新进程重新
  初始化解释器并按 `state.json` 恢复扩展。设置页「内核参数」与主菜单均有入口。
- **WebView 缓存**：`/api/storage` 新增 `app_webview` 体积（含 200 MB 阈值），设置页与
  存储页显示；桥 `Shell.clearWebCache()` 先销毁扩展 WebView，再调
  `WebStorage.deleteAllData` / `CookieManager.removeAllCookies` /
  `WebViewDatabase.clearFormData` / `clearCache`，最后 best-effort 删目录并回报释放量。
- **禁用缓存**：首页、API、静态资源、错误页与 413 全部带 `no-store`；WebView 保持
  `LOAD_NO_CACHE`；测试断言 10 类响应且无 ETag / Last-Modified。
- **冷启动**：原生启动图覆盖 Python 启动阶段，首屏 `onPageFinished` 淡出并留 20 s 兜底；
  `ShellApp` 进程创建即预热 Python；日志记录 WebView 版本与 `startup Nms`；
  HTTP 先起、扩展恢复后置的既有顺序保持不变。

**三个边界**

1. 看门狗不中断 `setup()` 死循环（加载锁被该线程持有），也不保证立刻打断 C 阻塞调用——
   只能等线程回到字节码。
2. 重启是进程级，启动图会覆盖 1–2 秒；好处是解释器、WebView、静态状态全部归零。
3. `app_webview` 目录删除是 best effort，渲染进程握着的个别文件可能残留；页面重新统计。

---

### 远端扩展仓库（B8 前置）

- **仓库约定**：默认 `https://github.com/gptuser1/potential-extensions`，根目录 `index.json`
  描述每个扩展的 `id / version / path / files`，扩展源码按目录存放。App 只下载选中扩展
  在 `files` 里列出的文件，不拉整仓。
- **更新线路**：GitHub 仓库可选自动 / 直连 / jsDelivr / 指定镜像。自动模式先直连
  `raw.githubusercontent.com`，失败后回退 jsDelivr（cdn / fastly / gcore）与
  ghfast.top、ghproxy.cn、gh-proxy.com、gh-proxy.org、ghproxy.net；自定义镜像支持前缀
  或含 `{url}` 的模板。显式选择的线路不静默换源，成功的源会在当前进程内复用。
- **安装**：下载内容在内存里组装成 zip，复用 B6 的导入管线，自动获得清单校验、备份、
  数据保留与失败回滚。更新版本不会清掉扩展数据。
- **配置与缓存**：仓库地址 / 分支 / 线路 / 镜像写入 `files/repo.json`；最近一次成功清单与
  实际来源写入 `files/repo-cache.json`，断网打开仍可查看，重启后仍在。
- **UI**：设置页与主菜单新增「扩展仓库」；显示仓库配置、内置镜像、上次更新时间、可用扩展
  与已装版本，按版本显示「获取 / 更新 / 重新获取」，安装两段确认并提示代码在本机执行。
- **安全**：仅允许 https（本机调试地址除外）；拒绝路径穿越、非法 id、manifest id 不一致；
  单文件 16 MB、单扩展 32 MB、最多 1000 个文件；下载失败不落盘。

**边界**：远端扩展与手动导入 zip 一样拥有完整 Python 执行权限，仓库本身不是安全沙箱；
镜像可用性随网络变化，全部失败时需要用户配置可用镜像或改用直连。

---

## 3. 验证记录

| 批次 | 沙箱断言 | 内容 | 真机 |
|---|---|---|---|
| B3.5 | 67 项 | 统计口径、四类清理、删除保留/不保留、tmp、HTTP API、页面渲染 | 通过 |
| B4 | 85 项 | Store 前缀与持久化、Bus 通配与异常隔离、Service 调用与撤销、示例链路、拓扑 | 通过 |
| B5 | 73 项 | 布局持久化、图标解析与负向用例、卡片范围、深链回退、删除扩展清位置、编辑态拖动 | 通过 |
| B6 | 138 项 | 设置持久化、内核参数、总开关快照恢复、禁用拦截、创建向导、编辑器备份回滚、编辑页面、备份内容与整份恢复、zip slip、设置分组与关于页 | 待真机 |
| B7 | 72 项 | 看门狗 504 / stopped / 不自动重载、总线与定时任务存活、no-store 覆盖、`app_webview` 体积与 200 MB 阈值、Kotlin 接线静态检查 | 待真机 |
| 仓库 | 55 项 | 配置持久化、线路选择、镜像候选与非法配置、清单缓存、越界项跳过、按需下载、更新保留数据、缺文件失败不落盘、API 错误码 | 待真机 |
| 挂载卷 | 52 项 | 路径防线、FS 同构、只读/可写、卷名约束、默认只读、重名后缀、重命名、add_json | 待真机 |
| 主题 | 30 项 | 主题包扫描、CSS 注入、非法主题回退 | 待真机 |
| **合计** | **572 项** | `tests/test_b35.py` / `test_b4.py` / `test_b5.py` / `test_b6.py` / `test_b7.py` / `test_repo.py` / `test_mount.py` / `test_theme.py` | |

补充验证：

- GitHub Actions（`.github/workflows/release.yml`）上同一套 572 项测试通过，APK 发布到
  `ci-latest` Release；构建后断言签名指纹与 `ci/debug.keystore` 一致。
- 从 APK 解出 `.pyc`，用 CPython 3.10.9 复跑同一套测试，结果一致（确认打包内容与源码一致）。
- Chromium 实测长按菜单、拖动排序、移除后恢复、跨扩展跳转，控制台无 JS 报错。
- Chromium 实测 B6：管理面板、体积排序、创建扩展、内核参数、编辑器打开与备份区渲染，控制台无报错。
- Chromium 实测创建向导：菜单进入向导，填基本信息、`main.py`、`index.html`、确认创建，
  桌面出现新扩展且页面与 `api/info` 正常。
- Chromium 实测远端仓库：本地静态仓库作为源，保存地址并刷新、列表显示扩展、两段确认获取，
  安装后桌面出现图标、远端页面可打开；服务端日志只请求了 index 与所选扩展的 4 个文件。
- 默认仓库 `gptuser1/potential-extensions` 已发布 `index.json` 与 `remote-demo`（4 个文件，约 3.9 KB）。
  沙箱直跑 `repo.refresh()` 命中的是 `cdn.jsdelivr.net` 镜像，`repo.install()` 安装后路由、页面与 SVG 图标均正常。
- 0.7.2 修复：刷新失败时不再把 `{ok:false}` 当成清单使用，面板显示具体错误
  （`host: 原因`），不会再出现 `Cannot read properties of undefined (reading 'url')`；
  候选源补 jsDelivr 三个 CDN 域名，并记住本次成功的源供后续文件复用。
- 0.7.3：jsDelivr 调整到内置候选首位；`/api/repo` 额外返回 `jsdelivr` 列表，仓库面板
  按实际顺序展示内置源。

---

## 4. 产物与版本

| 项 | 值 |
|---|---|
| 版本 | 0.7.3，versionCode 12 |
| 内核版本 | `loader.KERNEL_VERSION = "0.7.3"` |
| debug APK | 约 15 MB（`app/build/outputs/apk/debug/app-debug.apk`） |
| 内置扩展 | 无；counter / lab / pulse 已迁移到扩展仓库，convert 已移除 |
| Python 依赖 | requests 2.34.2、pillow 11.0.0（构建时解析，未锁版本） |
| 最低系统 | Android 8.0（API 26），arm64-v8a |
| CI 构建 | `.github/workflows/release.yml`：手动触发或推 `v*` tag |
| 下载 | <https://github.com/gptuser1/potential/releases/tag/ci-latest> |

APK 与构建目录不入库；构建步骤见根 `README.md`「构建 APK」。版本历史未逐批打 tag，
0.6.0 是 B6 交付时的版本号，0.7.0 是 B7，0.7.1 是远端扩展仓库，0.7.2 修复刷新报错，0.7.3 将 jsDelivr 设为内置首选镜像。

---

## 5. 下一步：B8

- [ ] **T8.1 示例扩展 ×2**：多页 + kv 的「便签」，纯后台 + 通知的「日报」
- [ ] **T8.2 release 构建**：自签 keystore、R8 收缩、ABI 只留 arm64，产物 < 75 MB
- [ ] **T8.3 安装说明**：首次安装、未知来源、后台白名单
- [ ] **T8.4 首次启动引导**：空桌面时提示「导入 / 创建扩展」


### B7 真机待验证清单

1. 在「能力实验室」或临时扩展里写 `while True: pass`，调用一次接口 → 页面变「扩展已停止」，
   桌面与其他扩展仍可用；点「重新加载」恢复。
2. 设置页「内核参数 → 重启运行时」→ 约 2–3 秒回到桌面，扩展按上次运行集合恢复。
3. 设置页「内核参数」/ 存储页看 `WebView 缓存` 体积；点清理 → Toast 报释放量，刷新后体积下降。
4. 改一个扩展的 HTML → 刷新即见，无需手动清缓存。
5. 冷启动无白屏，logcat 有 `startup Nms · Python ... · webview=...`。

---

## 6. 待确认

1. ~~T6.1 的形态~~：已落地为独立「扩展管理」面板（从右上角进入），主页保留桌面与卡片。
2. ~~备份格式~~：首版带 `backup.json`（`app=potential`、`version=1`、内核版本、时间、扩展清单），
   恢复时先校验版本与每份 manifest。
3. **release 签名密钥**：B8 之前要定归属（本地保管 / GitHub Secrets），不能进仓库。
