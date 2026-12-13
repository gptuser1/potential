# Potential

[English](README.md) · 中文

Potential 是一个面向 Android 平台的可编程应用容器。应用本体仅提供桌面环境、内嵌 CPython 运行时以及标准化的 `ctx` 能力接口；业务功能以扩展形式部署于 `plugins/` 目录，可在不重新编译 APK 的前提下安装、更新与移除。

## 简介

### 设计定位

本项目将宿主程序与业务功能解耦。宿主层负责运行环境、系统能力桥接与界面容器；
扩展层承载全部用户功能，由 Python 内核在运行期动态装载。
每个扩展由清单文件 `manifest.json`、逻辑入口 `main.py` 与可选的界面目录 `web/` 组成。

### 系统架构

- **宿主层（Kotlin）**：基于 Chaquopy 提供 CPython 运行时，管理 WebView 页面栈、通知与系统授权。
- **内核层（Python）**：提供本地 HTTP 服务、扩展装载、清单校验、`ctx` 能力接口，以及总线、存储、仓库与主题等公共模块。
- **扩展层**：以独立目录为单元，通过 `ctx` 调用宿主能力，使用 HTML 与 JavaScript 构建界面。

## 快速开始

### 获取安装包

项目由 GitHub Actions 构建，调试版本发布到 [ci-latest](https://github.com/gptuser1/potential/releases/tag/ci-latest)。

CI 构建与本地构建使用仓库内统一的调试签名，覆盖安装时保留既有应用数据。
扩展可通过应用内「扩展仓库」页面获取。

### 从源码构建

环境要求：

| 依赖项 | 版本要求 |
| --- | --- |
| JDK | 17 |
| Android SDK | platform 34、build-tools 34.0.0 |
| Gradle | 8.7（由 wrapper 自动下载） |
| CPython | 3.10（仅构建期使用，供 Chaquopy 解析 pip 依赖） |

构建步骤：

1. 配置 Android SDK 路径：写入 `local.properties` 的 `sdk.dir`，或设置 `ANDROID_HOME`。
2. 若 CPython 3.10 不在默认路径，通过 `BUILD_PYTHON` 指定解释器位置。
3. 执行构建命令。

```bash
echo "sdk.dir=$HOME/Android/Sdk" > local.properties
export BUILD_PYTHON=/path/to/python3.10
./gradlew assembleDebug
```

产物路径：`app/build/outputs/apk/debug/app-debug.apk`。

仅需修改 Python 逻辑或前端页面时，可使用开发服务器直接启动内核，无需构建 APK：

```bash
python3 tools/dev_server.py
```

开发服务器默认使用临时目录，退出后即丢弃；可通过 `--plugins` 与 `--data` 指定持久化目录。
内核地址为 `http://127.0.0.1:31000/`。

### 测试

通过 `server.dispatch` 驱动内核，不依赖 Android 运行环境。执行前需安装内核 HTTP 客户端依赖：

```bash
python3 -m pip install requests
python3 tests/run.py
```

用例按 scope 分在 `tests/runtime`、`tests/storage`、`tests/delivery`、`tests/ui` 四个目录，传 scope 名（如 `python3 tests/run.py storage`）只跑其中一组。全部返回 0 表示测试通过。

## License

本项目当前未指定开源许可证。
