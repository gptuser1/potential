# Potential

一个自用的 Android **可编程应用容器**。壳是 Kotlin，运行时是内嵌的 CPython（Chaquopy），
扩展 = 一个目录 = 一个小应用：`manifest.json` + `main.py` + `web/`。装进 `plugins/` 就出现在桌面，
不需要重新编译 APK。

界面走 WebView + HTML，Python 起本地 HTTP 服务；内核提供 kv / fs / db / http / 通知 / 定时 /
端口 / 总线 / 服务 / 共享存储，扩展通过 `ctx` 调用。

## 当前状态

| 项 | 值 |
|---|---|
| 版本 | **0.8.0**（versionCode 13），内核 `KERNEL_VERSION = 0.8.0` |
| 进度 | **B1–B7 已完成**；运行时 pip（实验性）已接入，真机待验；下一步 B8 |
| 运行环境 | Android 8.0+（minSdk 26），arm64-v8a |
| 构建产物 | debug APK ≈ 15 MB |

已完成：骨架、扩展导入/热重载/日志、九项能力面、存储管理、总线/服务/共享存储、
桌面宫格/图标/拖动排序/快捷方式/卡片/多 WebView 返回栈、设置页多级目录（扩展 / 运行时 / 关于）、
扩展总开关/创建向导/编辑器/全量备份恢复、
可调看门狗与 stopped 状态、进程级重启、WebView 缓存清理、原生启动图与冷启动日志、
内核参数设置（看门狗、HTTP 读取超时、卡片刷新间隔）、
远端扩展仓库（清单、线路选择与回退、按需下载、配置与缓存）、
命名挂载卷（系统 SAF 授权文件夹 → 扩展可见的卷名，Adapter 接口与 ctx.fs 同构）。

WebView 容器已补齐文件选择、下载、`window.open` / `target="_blank"`、HTML5 视频全屏、
`mailto:` / `tel:` 等外部协议、渲染进程崩溃恢复与 HTTP 5xx 错误页。

未开始：release 签名、示例扩展收尾与安装说明（B8）。
详见 [docs/PROGRESS.md](docs/PROGRESS.md)。

## 快速开始

### 只改前端 / Python：在电脑上跑

```bash
python3.10 tools/dev_server.py          # 需要 CPython 3.10
# 打开 http://127.0.0.1:31000/
```

脚本会用临时目录启动，退出即丢弃；当前没有随 APK 内置的示例扩展。
加 `--plugins ./plugins --data ./data` 可以固定目录、保留状态。

### 构建 APK

| 依赖 | 版本 | 说明 |
|---|---|---|
| JDK | 17 | AGP 8.5.2 要求 |
| Android SDK | Platform 34 + Build-Tools 34.0.0 | `compileSdk = 34` |
| Gradle | 8.7 | 由 wrapper 自动下载 |
| CPython | **3.10.x** | 仅构建期使用；Chaquopy 用它解析 pip wheel |
| AGP / Kotlin / Chaquopy | 8.5.2 / 1.9.24 / 17.2.0 | 见 `build.gradle.kts` |

```bash
# local.properties 写 sdk.dir，或设置 ANDROID_HOME
echo "sdk.dir=$HOME/Android/Sdk" > local.properties

# Chaquopy 需要能找到 python3.10；不在默认路径时显式指定
export BUILD_PYTHON=/path/to/python3.10

./gradlew assembleDebug
# 产物：app/build/outputs/apk/debug/app-debug.apk
```

本仓库在沙箱里的实际构建环境与逐项版本，见下方「构建 APK」依赖表。

### 回归测试

```bash
python3.10 -m pip install requests   # 内核 httpclient 依赖
python3.10 tests/test_b35.py         # 67 项：存储统计与清理
python3.10 tests/test_b4.py          # 85 项：Store / Bus / Service / 拓扑
python3.10 tests/test_b5.py          # 56 项：桌面布局 / 图标 / 卡片 / 深链
python3.10 tests/test_b6.py          # 138 项：设置 / 开关 / 内核参数 / 创建 / 编辑器 / 备份 / 关于
python3.10 tests/test_b7.py          # 72 项：看门狗 / stopped / 缓存口径 / 启动接线
python3.10 tests/test_repo.py        # 55 项：仓库配置 / 线路 / 清单 / 按需下载 / 更新
python3.10 tests/test_mount.py       # 52 项：挂载卷 / 路径防线 / 卷名约束 / 重命名
python3.10 tests/test_theme.py       # 30 项：主题包加载与桌面样式
```

测试直接驱动 `server.dispatch`，不需要 Android 环境，失败时返回非 0。

### 安装

两种来源：

- **GitHub Release（推荐，不用配环境）**：打开
  [ci-latest](https://github.com/gptuser1/potential/releases/tag/ci-latest) 下载
  `potential-debug.apk`；也可以到 Actions → `Build APK` → Run workflow 自己构建一次。
- **本地构建**：`adb install -r app/build/outputs/apk/debug/app-debug.apk`。

CI 与本地构建共用 `ci/debug.keystore` 签名，可以直接覆盖安装，数据不丢。

首次启动桌面为空，不再预置内置扩展。示例「计数器 / 能力实验室 / 脉冲」已发布到
扩展仓库，可在设置页 →「扩展仓库」中按需获取。

### 获取远端扩展

设置页 →「扩展仓库」或主菜单 →「扩展仓库」。默认源：

```
https://github.com/gptuser1/potential-extensions
```

仓库根 `index.json` 列出每个扩展的 `id / version / path / files`；App 只下载你选中的扩展
在 `files` 里列出的文件。更新线路可在「扩展仓库」里选择：自动（默认直连优先）、
直连 GitHub、jsDelivr 或某个内置镜像；自动模式失败后才依次回退。
也可以自定义镜像前缀或含 `{url}` 的模板。面板会显示本次实际使用的来源；
jsDelivr 可能有 CDN 缓存延迟，确认要最新清单时选「直连 GitHub」。
仓库格式与镜像说明见 [docs/EXTENSIONS.md](docs/EXTENSIONS.md#12-发布到远端仓库)。

## 目录结构

```
app/
  src/main/java/com/potential/shell/   Kotlin 壳
    MainActivity.kt                    WebView 栈、返回键、JS 桥、重建恢复
    PyRuntime.kt                       Chaquopy 启动与内核端口
    Notifier.kt                        通知渠道、点击跳转
    ShellApp.kt                        进程级初始化
  src/main/python/
    bootstrap.py                       内核启动入口（HTTP server + 各层组装）
    shell/                             Python 内核
  src/main/assets/                     静态资源（当前不含内置扩展）
docs/
  README.md                            文档索引（从这里进）
  PHILOSOPHY.md                        设计哲学：缘起、主线、架构、业界参照
  SPEC.md                              需求规格（v0.14，唯一事实来源）
  EXTENSIONS.md                        扩展开发指南：清单、ctx 接口、网页、示例
  PROGRESS.md                          进度台账、已知问题、下一步
  features/runtime-pip/                运行时 pip 特性文档
  features/themes/                     桌面主题包规范
tests/                                 沙箱端到端测试（572 项）与扩展夹具
tools/dev_server.py                    电脑上直接跑内核
.github/workflows/release.yml          CI：测试 → 构建 → 发 Release
ci/debug.keystore                      固定的 debug 签名（公开，保证覆盖安装）
```

## 文档

完整索引见 [docs/README.md](docs/README.md)。常用的几份：

| 文档 | 什么时候看 |
|---|---|
| [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md) | **先读这份**：为什么做、设计主线、架构与业界参照 |
| [docs/EXTENSIONS.md](docs/EXTENSIONS.md) | **写扩展先看**：清单格式、ctx 全部接口、网页桥、完整示例 |
| [docs/features/themes/README.md](docs/features/themes/README.md) | **做主题包先看**：外挂样式规范、CSS 覆盖契约、切换机制 |
| [docs/features/runtime-pip/README.md](docs/features/runtime-pip/README.md) | 运行时 pip：设计、限制、已知问题 |
| [docs/PROGRESS.md](docs/PROGRESS.md) | 做到哪了、验过什么、还欠什么 |
| [docs/SPEC.md](docs/SPEC.md) | 要做什么、边界在哪（FR / NFR / TC） |

## 协作约定

- **main 必须可构建**。功能走 `feat/<topic>` 分支，PR 合并；`main` 不接收构建不过的提交。
- **commit 信息用英文**，格式 `type: subject`（`feat` / `fix` / `docs` / `chore` / `refactor` / `test`），
  一行说清做了什么，正文可选。
- **不提交** APK、`local.properties`、`.gradle/`、`__pycache__`、发布签名；`ci/debug.keystore`
  是公开的 debug key，只用于让 CI 产物能覆盖安装，属于例外。
- **改行为先改 SPEC**：新增或修改 FR 时同步更新 `docs/SPEC.md` 与修订记录；进度与落地
  情况更新到 `docs/PROGRESS.md`。
- **版本号**：每次交付 APK 时 `versionCode + 1`，`versionName` 与 `KERNEL_VERSION` 保持一致。
