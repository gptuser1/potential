# 交接文档

> **一句话**：壳、运行时、能力面、通信、桌面、管理投放、稳定性与远端仓库都已经落地，当前版本 **0.7.3
> （versionCode 12）**；B6 / B7 沙箱验证通过，下一批是 **B8 交付**（release 签名、示例、安装说明）。
>
> 最后更新：2026-11-29 · 对应规格 `docs/SPEC.md` v0.14 · 任务表 `docs/TASKS.md`

---

## 1. 现在的状态

### 1.1 能用什么

| 能力 | 状态 | 入口 |
|---|---|---|
| 内嵌 CPython 运行时 + 本地 HTTP | 可用 | 内核 `127.0.0.1:31000`，冲突顺延至 31009 |
| 扩展导入 zip / 热重载 / 停止 / 日志 | 可用 | 主页右上角菜单、扩展卡片 |
| 能力面 kv / fs / db / http / notify / task / port / route | 可用 | `ctx.*`，见 SPEC §4 FR-5 |
| 命名挂载卷（SAF 授权文件夹） | 可用（真机待验） | `ctx.mount`，设置 → 挂载卷；见 EXTENSIONS §5.14 |
| 总线 / 服务 / 共享存储 | 可用 | `ctx.bus` / `ctx.service` / `ctx.store`，主页「拓扑」 |
| 存储统计与清理（缓存 / 数据 / 残留 / 日志 / 备份） | 可用 | 主页「存储」 |
| 桌面宫格 / 图标 / 拖动排序 / 快捷方式 / 卡片 / 多 WebView 返回栈 | 可用 | 桌面本体 |
| 扩展管理 / 启用禁用 / 全局开关 | 可用 | 「⋯ → 管理扩展」 |
| 新建扩展 / App 内最小编辑器 / 回滚 | 可用 | 管理页 → 新建 / 编辑 |
| 全量备份 / 恢复 | 可用 | 管理页 → 备份与恢复 |
| 看门狗 / 运行时重启 / WebView 缓存清理 / 启动图 | 可用 | 管理页「稳定性」、主菜单「重启运行时」 |
| 远端扩展仓库（清单 / 镜像 / 按需下载 / 缓存） | 可用 | 管理页或主菜单「扩展仓库」 |
| release 签名 / 安装说明 / 首启引导 | **未做** | B8 |

### 1.2 验证到哪一步

- **真机**：B1–B5 每一批都由用户在 arm64 Android 真机上装 APK 验证通过；B6 / B7 待验。
- **沙箱**：`tests/` 下 456 项端到端断言全过（B3.5 67 / B4 85 / B5 56 / B6 121 / B7 72 / 仓库 55），
  跑法见 §3.3。测试直接驱动 `server.dispatch`，不需要起 Android。
- **打包产物**：从 APK 里解出 `.pyc` 用 CPython 3.10.9 复跑同一套测试，结果一致。
- **前端**：Chromium 实测长按、拖动、移除恢复、跨扩展跳转、管理/编辑面板、B7 维护入口，无 JS 报错。

逐批明细与截图见 [`docs/PROGRESS.md`](docs/PROGRESS.md)。

---

## 2. 环境依赖

### 2.1 构建机（沙箱实测版本）

| 组件 | 版本 | 说明 |
|---|---|---|
| OS | Ubuntu 22.04 x86_64 | 只影响构建，不影响 APK |
| JDK | OpenJDK **17.0.21.1**（Microsoft build） | AGP 8.5.2 要求 17；任意 17.x 均可 |
| Gradle | **8.7** | wrapper 固定，`gradle/wrapper/gradle-wrapper.properties` |
| Android Gradle Plugin | **8.5.2** | `build.gradle.kts`（根） |
| Kotlin | **1.9.24** | 同上 |
| Chaquopy | **17.2.0** | Python 插件；自带 CPython 3.10 |
| compileSdk / targetSdk | **34** | |
| minSdk | **26**（Android 8.0） | |
| Build-Tools | **34.0.0** | `aapt2` / `d8` 用 |
| Android SDK 路径 | `/opt/android-sdk` | 只写在本地 `local.properties`，不入库 |
| 构建期 CPython | **3.10.9**（pyenv） | Chaquopy 用它解析 pip wheel，见 §2.2 |
| APK 内 CPython | **3.10** | Chaquopy 17.2.0 内置 |
| Python 依赖 | requests **2.34.2**、pillow **11.0.0** | 本次构建实际解析版本；未锁死，见 §7 |
| ABI | **arm64-v8a** | `abiFilters`，模拟器 x86 装不上 |

### 2.2 构建期 Python 为什么必须是 3.10

Chaquopy 在构建时调用本机 CPython 执行 pip，**minor 版本必须与打包进 APK 的解释器一致**。
3.11 解析出来的 wheel 可能是 `cp311`，装进 3.10 的解释器直接失败。

解析顺序（`app/build.gradle.kts`）：

```kotlin
System.getenv("BUILD_PYTHON")
  ?: 依次尝试 /usr/bin/python3.10、/usr/local/bin/python3.10、
     /opt/homebrew/bin/python3.10、/root/.pyenv/versions/3.10.9/bin/python3.10
  ?: 交给 Chaquopy 用 PATH 里的 python3.10
```

没有 3.10 时最省事的装法：

```bash
# macOS
brew install python@3.10
# Ubuntu（deadsnakes）
sudo add-apt-repository ppa:deadsnakes/ppa && sudo apt install python3.10 python3.10-venv
# 或者 pyenv
pyenv install 3.10.9
```

### 2.3 设备

- Android 8.0+，**arm64-v8a**。
- 首次安装需允许「未知来源」；国产 ROM 还需给 App 开「自启动 / 后台运行」权限，
  否则定时任务在息屏后被冻结（WorkManager 可靠性排后续批次，见 TASKS）。

### 2.4 选型备注

原 `DESIGN-T1.md` 是 B1 阶段的验证方案，里面的代码骨架已被实现取代，验证完成后删除。
三条仍然成立的结论留在这里：

- **View 体系，不用 Compose**：界面主体是 WebView，Compose 与 WebView 的互操作、
  多 WebView 的返回栈管理都更麻烦；View 体系下 `addView` / `removeView` 足够。
- **标准库 `http.server`，不用 aiohttp**：本机单用户、并发个位数，加异步框架只增加打包
  体积与生命周期负担。真要换，`server.dispatch` 是唯一入口，替换面很小。
- **单 Activity**：扩展页面都是 WebView，不需要多 Activity；返回栈在 `MainActivity` 里
  自己管，Activity 重建用 `saveState/restoreState`。

将来若要升版本三角（例如 compileSdk 36），顺序是：先升 AGP + Gradle（Kotlin 与 Chaquopy
不动），再升 Kotlin，最后升 Chaquopy。报错里出现 `chaquo` 且提到 AGP 版本时才考虑降
Chaquopy；出现 Kotlin 元数据不兼容时降 Kotlin。

---

## 3. 从零跑起来

### 3.1 构建

```bash
git clone https://github.com/gptuser1/potential.git
cd potential

echo "sdk.dir=$HOME/Android/Sdk" > local.properties   # 或 export ANDROID_HOME
export BUILD_PYTHON=/usr/bin/python3.10                 # 按实际路径

./gradlew assembleDebug
# app/build/outputs/apk/debug/app-debug.apk
```

首次构建会下载 Gradle 8.7、AGP、Chaquopy 与两个 pip wheel，约 3–8 分钟；
之后走缓存约 10 秒。构建失败先看 §9。

### 3.2 不装 APK，在电脑上看界面

```bash
python3.10 tools/dev_server.py
# http://127.0.0.1:31000/
```

脚本把 `app/src/main/assets/builtin` 复制到临时目录，起同一套 Python 内核。
改 `views.py` 或扩展的 `web/index.html` 后刷新浏览器即可，**前端调试不用碰 Android**。

固定目录、保留数据：

```bash
python3.10 tools/dev_server.py --plugins ./plugins --data ./data
```

### 3.3 回归测试

```bash
python3.10 -m pip install requests   # 内核 httpclient 依赖；APK 内由 Chaquopy 打包
python3.10 tests/test_b35.py         # 67 项：存储统计与清理
python3.10 tests/test_b4.py          # 85 项：Store / Bus / Service / 拓扑
python3.10 tests/test_b5.py          # 56 项：桌面布局 / 图标 / 卡片 / 深链 / 删除
python3.10 tests/test_b6.py          # 121 项：管理 / 开关 / 新建 / 引导创建 / 编辑器 / 备份恢复
python3.10 tests/test_b7.py          # 72 项：看门狗 / stopped / 缓存口径 / 启动接线
python3.10 tests/test_repo.py        # 55 项：仓库配置 / 线路 / 清单 / 按需下载 / 更新
```

六个脚本都返回非 0 表示失败；用 `SRC=` / `ASSETS=` 可以指向解包后的 APK 验证 `.pyc`。

### 3.4 装到真机

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

覆盖安装保留 `files/` 与 `plugins/`；**卸载会清掉全部数据**（备份在 B6 才做）。

30 秒自检：桌面 4 个图标 → 打开「计数器」→ 返回 → 长按「脉冲」选「发一次」→
回「计数器」数字 +1。这条链路同时验证了加载、总线、共享存储、页面栈与 `__onShow`。

### 3.5 在 GitHub Actions 上构建（推荐）

本地什么都不用配：

- **手动触发**：Actions → `Build APK` → Run workflow。tag 留空会更新固定的
  `ci-latest` Release，下载地址始终是
  <https://github.com/gptuser1/potential/releases/tag/ci-latest>。
- **打 tag**：`git tag v0.7.3 && git push origin v0.7.3`，生成同名 Release。

每次先跑 456 项测试再构建，APK 与 `.sha256` 同时出现在 Release 和 run 页面的 Artifacts。
CI 使用仓库里的 `ci/debug.keystore` 签名，与早期本地构建同签名，可以直接覆盖安装；
这是公开的 debug key，只服务于自用安装，B8 的正式签名另行配置。

---

## 4. 代码地图

### 4.1 分层

```
Kotlin 壳（app/src/main/java/com/potential/shell/）
  MainActivity.kt   894 行  桌面 + 每扩展一个 WebView、返回栈、JS 桥、启动图、重启/清缓存
  PyRuntime.kt      140 行  Chaquopy 启动、取内核端口、生命周期
  Notifier.kt       102 行  通知渠道、点击跳转 potential://ext/<id>
  ShellApp.kt        15 行  进程级初始化（通知渠道 + Python 预热）

Python 内核（app/src/main/python/）
  bootstrap.py             HTTP 入口：start(plugins_dir, data_dir, port)
  shell/server.py   780 行 路由分发 / 静态资源 / API
  shell/loader.py   524 行 扫描、加载、热重载、停止、惰性加载、stopped 状态
  shell/watchdog.py 264 行 调用级看门狗：deadline、栈 dump、异步异常注入
  shell/views.py   2242 行 所有 HTML + CSS + JS（含桌面、管理、存储、拓扑、仓库）
  shell/repo.py     561 行 远端仓库：配置、镜像候选、清单、按需下载
  shell/ctx.py      220 行 扩展看到的 ctx，权限门控
  shell/manifest.py 219 行 清单解析与静态校验（7 类错误）
  shell/storage.py  351 行 占用统计（含 app_webview）与六种清理
  shell/importer.py 571 行 zip 导入 / 备份 / 回滚支撑
  shell/sched.py    397 行 定时任务（cron / interval / at）
  shell/bus.py      295 行 事件总线（单派发线程）
  shell/service.py  275 行 服务注册与同步调用
  shell/store.py    263 行 跨扩展 KV（SQLite WAL）
  shell/fs.py       206 行 私有文件系统（越界拦截）
  shell/routes.py   172 行 扩展路由表
  shell/ports.py    157 行 端口池与 bind 审计
  shell/kv.py       153 行 单扩展 KV（JSON 原子写）
  shell/desktop.py  140 行 桌面布局持久化
  shell/db.py       138 行 SQLite 薄封装
  shell/logs.py     121 行 每扩展日志文件
  shell/httpclient.py 110 行 requests 封装
  shell/registry.py  50 行 撤销栈
  shell/platform/           base / sandbox / android 三实现

内置扩展（app/src/main/assets/builtin/）
  convert  单位换算：无权限、快捷方式 ?cat=N、icon.png
  counter  计数器：bus + store + service，桌面卡片
  pulse    脉冲：发 demo.tick、提供 pulse.info、卡片、快捷方式 ?fire=1
  lab      能力实验室：逐项验证 B3 九项能力
```

### 4.2 一次请求怎么走

**打开扩展页面** `GET /ext/convert/?cat=0`

```
bootstrap._Handler.do_GET
  → server.dispatch
    → _ext → kernel.ensure_loaded("convert")   未加载则 import main 并 setup(ctx)
      → _static → _locate(ext, "web/index.html") → _serve  读文件、加 no-store
```

**调扩展 API** `POST /ext/pulse/api/fire`

```
_ext → _ext_api → ext.ctx.route.match(method, path)
  → routes.call(handler, params, query, headers, body, ...)
```

**宿主 API** `POST /api/exts/convert/load`

```
_api → loader.kernel().load("convert")
  → 清 __pycache__ → import <id>.main → setup(ctx) → 注册 route/task/port
```

**桌面首屏**：`MainActivity` 加载 `/` → `views.shell_page()` 把
`window.__BOOT__`（exts / stats / desktop / kernel）内嵌进 HTML，首屏不等 XHR。

### 4.3 数据落点（真机）

| 内容 | 路径 |
|---|---|
| 扩展代码 | `/sdcard/Android/data/com.potential.shell/files/plugins/<id>/` |
| 扩展数据 | `/data/data/com.potential.shell/files/extdata/<id>/`（`kv.json`、`data.sqlite3`、`files/`、`cache/`） |
| 日志 | `files/logs/<id>.log`，内核 `_kernel.log`，单文件 256 KB 截半 |
| 导入临时 | `files/tmp/`，启动清空 |
| 导入备份 | `plugins/.backup/<id>/<ts>/`，每扩展留 10 份 |
| 共享存储 | `files/store.db` |
| 桌面布局 | `files/desktop.json` |
| 运行集合 | `files/state.json`（重启恢复上次运行的扩展） |

---

## 5. 不要踩的坑

按踩到的顺序排，每条都对应过一次真实故障。

1. **扩展 id 不能和 site-packages 里的模块同名**。`plugins/` 是 append 到 `sys.path` 末尾，
   但 `import counter` 仍可能命中三方库。`loader._ensure_package()` 已把 `<id>` 钉成
   `__path__` 指向扩展目录的合成包（TC-13）。**加新依赖时留意同名**。
2. **热重载必须删 `__pycache__`**。mtime + size 相同会命中旧 pyc，表现为「改了没生效」。
   `loader` 已做；手写脚本时别绕过。
3. **`sys.path` 用 append，不要 insert**。用户在 `plugins/` 丢一个 `json.py` 就能让内核崩。
4. **静态资源黑名单**：`data/`、`__pycache__`、`.backup`、`.git`、`*.py/pyc` 一律不对外。
   所有扩展页共享同一 origin，前端隔离靠不住（FR-3.6）。
5. **页面跳转走 `Shell.open(id, path)`**，不要 `location.href`。JS 导航不一定进
   `shouldOverrideUrlLoading`，漏过去就变成 A 的 WebView 里加载 B（TC-14）。
6. **桌面常驻不重载**。从扩展返回不会触发 `pageshow`，宿主切回时显式调
   `window.__onShow()` 刷新卡片和状态（TC-16）。
7. **数据与代码分离**：代码在 `plugins/<id>/`，数据在 `extdata/<id>/`。重新导入 zip
   不得碰数据；导出扩展也不该把数据带出去。
8. **清数据前先 `unload`**。SQLite 连接握着已删除的 inode，会继续写进「不存在的文件」。
   `storage.clear_data` 已强制要求先卸载。
9. **`ctx.close()` 只关真实存在的对象**。用 `getattr(self, "http")` 会在未声明 `net` 时
   拿到 `Denied` 并抛 `PermissionError`，卸载中断。现在遍历 `self.__dict__`。
10. **store 的写权限按 `<id>.` 前缀**。越界抛 `PermissionError`；删除别人的键同理。
11. **端口**：内核 31000–31009（冲突顺延），扩展池 31001–31999，由 `ctx.port` 分配并审计。
12. **卡片只对 running 扩展求值**。桌面不该为了显示一行数字把所有扩展拉起来；
    未运行的返回 `state` 占位。
13. **深链先按扩展根找，再试 `web/<path>`**。老写法带 `web/` 前缀也要能用（TC-15）。
14. **看门狗注入的不是 `Exception`**。`CallTimeout` 继承 `BaseException`，就是为了穿透
    `except Exception: pass`；内核新增的调用点若裸 `except:` 会把它一起吞掉，记得先单独捕获。
15. **看门狗只认「登记过的调用」**。`setup()` 死循环、C 阻塞调用不在保护范围；加新的
    扩展执行入口时，用 `watchdog.call(owner, fn, what=...)` 包一层。
16. **重启只能整进程**。`Python.start()` 一个进程一次，别尝试在 Kotlin 里销毁 Activity
    重建 Python；`makeRestartActivityTask` + `exit(0)` 是唯一可靠的路径。

---

## 6. 下一步：B8 交付

B7 已落地：看门狗、进程级重启、WebView 缓存清理、no-store/LOAD_NO_CACHE、原生启动图与
启动日志。任务定义见 `docs/TASKS.md` §B8，建议顺序：

| 顺序 | 任务 | 要补什么 | 主要落点 |
|---|---|---|---|
| 0 | **T8.5 远端仓库** | 已落地：`index.json`、线路选择与回退、按需下载、缓存与 UI | `shell/repo.py`、`tests/test_repo.py` |
| 1 | **T8.1 示例扩展 ×2** | 多页 + kv 的「便签」；纯后台 + 通知的「日报」 | `assets/builtin/` |
| 2 | **T8.2 release 构建** | 自签 keystore、R8、ABI 只留 arm64，产物 < 75 MB | `app/build.gradle.kts`、CI |
| 3 | **T8.3 安装说明** | 首次安装、未知来源、后台白名单、仓库地址 | `README.md` 或独立文档 |
| 4 | **T8.4 首次启动引导** | 空桌面提示「导入 / 新建扩展」 | `views.py`、`MainActivity.kt` |

**验收动作**：release APK 可覆盖安装；空 `plugins/` 时桌面有引导；两个新示例装上就能用；
「扩展仓库」能刷新清单并获取 `remote-demo`。
B7 真机清单见 `docs/PROGRESS.md` §5，先验完再开 B8。

## 7. 已知问题与技术债

| 项 | 影响 | 建议 |
|---|---|---|
| pip 依赖未锁版本 | 换机器重建可能拉到新版本（本次是 requests 2.34.2 / pillow 11.0.0） | 在 `chaquopy.pip` 里写 `install("requests==2.34.2")`，或提交 `requirements.txt` |
| 测试是脚本不是 pytest | 断言信息够用，但没有 fixture / 覆盖率 | 保持现状即可，别为了形式重写；新增模块按同样风格加 `tests/test_*.py` |
| 后台任务只在进程内 | 进程被杀后错过的不补跑，息屏可能被 ROM 冻结 | 后续批次接 WorkManager，仅日级任务 |
| 只有 arm64 | x86 模拟器装不上 | 自用足够；要模拟器时临时加 `x86_64` |
| 中文硬编码 | 无法切语言 | 自用不做 i18n；若要做，先抽 `views.py` 里的文案 |
| 无 release 签名 | 现在只有 debug APK | B8：自签 keystore，密钥不进仓库 |

---

## 8. 协作约定

- **分支**：`main` 始终可构建；功能用 `feat/b8-delivery` 这类分支，PR 合并。
- **commit**：英文，`type: subject`，type 取 `feat` / `fix` / `docs` / `chore` / `refactor` / `test`。
  例：
  ```
  feat: add extension watchdog and runtime restart
  fix: unload extensions before restoring a backup
  docs: record B7 verification steps
  ```
- **提交前**：
  1. `./gradlew assembleDebug` 过；
  2. `tests/test_b35.py`、`test_b4.py`、`test_b5.py`、`test_b6.py`、`test_b7.py` 全过；
  3. 前端改动跑 `tools/dev_server.py` 手点一遍；
  4. 行为有变就更新 `docs/SPEC.md` 修订记录与 `docs/TASKS.md` 对应批次的「落地情况」。
- **版本号**：交付 APK 时 `versionCode + 1`，`versionName` 与 `loader.KERNEL_VERSION` 同步。
- **不要提交**：APK、`local.properties`、`.gradle/`、`__pycache__`、keystore（已在 `.gitignore`）。

---

## 9. 排障

| 症状 | 原因 | 处理 |
|---|---|---|
| `Could not find python3.10` / pip 解析失败 | 构建机没有 3.10，或 `BUILD_PYTHON` 指错 | 按 §2.2 安装并导出 `BUILD_PYTHON` |
| `Could not resolve com.android.tools.build:gradle:8.5.2` | 网络到 `google()` / `mavenCentral()` 不通 | 配代理或镜像；Chaquopy 插件在 Maven Central |
| `SDK location not found` | 没有 `local.properties` / `ANDROID_HOME` | `echo "sdk.dir=..." > local.properties` |
| 装 APK 报 `INSTALL_FAILED_NO_MATCHING_ABIS` | 设备/模拟器不是 arm64 | 用真机，或临时加 x86_64 |
| 打开 App 白屏 | Python 未起、端口被占、模板异常 | 看 `adb logcat | grep -i chaquopy`；再 `tools/dev_server.py` 复现 |
| 某个扩展红色 / 503 | `setup` 抛异常或清单不合法 | 主页扩展卡片 →「日志」，看 traceback |
| 扩展改了没生效 | pyc 缓存 / 浏览器缓存 | 点「重载」；仍不行看 `__pycache__` 是否被删 |
| 端口被占 | 31000–31009 全被占 | 关掉旧进程；dev_server 换 `--port` |
| 通知不出现 | Android 13+ 未授权 / 渠道被关 | 系统设置里开通知权限 |
| 覆盖安装后数据没了 | 装成了不同签名 / 卸载过 | 同签名覆盖安装；卸载会清 `files/` |

---

## 10. 接手清单

- [ ] clone 后 `./gradlew assembleDebug` 成功
- [ ] `python3.10 tools/dev_server.py` 打开首页，`/api/exts` 有 4 个扩展
- [ ] `tests/` 六个脚本 456 项全过
- [ ] 装到真机，桌面 4 个图标，完成 §3.4 的 30 秒自检
- [ ] 读 `docs/SPEC.md` §4（FR-1 至 FR-12）与 §6（技术约束）
- [ ] 读 `docs/TASKS.md` 的 B7 落地情况与 B8 任务表
- [ ] 确认 §6 的 B8 范围，开分支
