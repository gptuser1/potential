# 当前状态

> 状态：现行 · 最后核对：2026-12-15

本页只回答三件事：现在是什么状态、还差什么、哪些只有真机能验。
版本怎么变记在 [CHANGELOG.md](CHANGELOG.md)，需求与验收标准在 [SPEC.md](SPEC.md)。

## 1. 版本口径

项目**没有手写版本号**。CI 每次构建用 `git describe --tags --always --long` 加 `-ci.<构建号>`
生成 `versionName`，该值同时写进 APK、`loader.KERNEL_VERSION`、备份元数据与「关于」页——
全 App 只有一个版本来源，见 [bootstrap.py](../app/src/main/python/bootstrap.py)。

| 项 | 取值 |
|---|---|
| versionName | CI 注入（形如 `<短hash>-ci.<构建号>`）；本地构建回退到 `build.gradle.kts` 的缺省字符串 |
| versionCode | `255 + CI 构建号`，单调不减 |
| 产物 | `app/build/outputs/apk/debug/app-debug.apk` |
| 构建 | Actions 手动触发或推 `v*` tag 触发 `.github/workflows/ci-build.yml`，成功后更新 `ci-latest` 或对应 tag 的 Release |
| 下载 | <https://github.com/gptuser1/potential/releases/tag/ci-latest> |

签名使用仓库内的 `ci/debug.keystore`，保证覆盖安装保留数据；正式签名尚未引入（见 §3）。

## 2. 运行环境

| 项 | 值 |
|---|---|
| 最低系统 | Android 8.0（API 26），arm64-v8a |
| 目标系统 | API 34 |
| 运行时 | Chaquopy，CPython 3.10 |
| 打包依赖 | `requests`、`pillow`，构建期解析后打进 APK |
| 完整界面门槛 | Chromium 87；低于门槛自动进入 `/lite` 降级页 |
| 内置扩展 | APK 内置 `core-repo`、`core-backup`、`core-pkg`、`core-storage` 种子；其余扩展来自 `gptuser1/potential-extensions` |

## 3. 待办

| 事项 | 状态 | 说明 |
|---|---|---|
| 正式签名与 R8 收缩 | 未开始 | 需先定密钥归属（本地保管或 GitHub Secrets），不能进仓库 |
| 首次启动引导 | 未开始 | 空桌面时引导「导入 / 创建扩展」 |
| 低版本 WebView 真机验证 | 待验 | Android 8.0 自带 WebView 58：首页应进 `/lite`，通知与扩展入口交外部浏览器 |
| 挂载卷真机验证 | 待验 | SAF 挂载、只读卷、大文件流式读写 |
| 运行时 pip 真机验证 | 待验 | 方案见 [features/runtime-pip](features/runtime-pip/README.md) |

## 4. 真机待验清单

1. 在扩展里写 `while True: pass`，调用其接口 → 页面变「扩展已停止」，桌面与其他扩展仍可用；重载后恢复。
2. 设置 → 运行时 → 重启内核 → 2–3 秒回到桌面，扩展按上次运行集合恢复。
3. 存储页显示 WebView 缓存体积；清理后报释放量，刷新后体积下降。
4. 改扩展 HTML → 刷新即见，无需手动清缓存。
5. 冷启动无白屏，logcat 有 `startup Nms · Python ... · webview=...`。
6. 低版本内核打开 `31000` → 进入 `/lite`；点扩展通知 → 打开系统浏览器而不是旧内核。
