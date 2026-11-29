# T1 详细设计 — 骨架跑通

对应：TASKS.md v1.0 / B1（T1.1 – T1.4）
规格来源：SPEC.md v0.4 §FR-9.1–9.4、§TC-1、§TC-4、NFR-2
日期：2026-11-29

---

## 1. 范围

### 1.1 这一批要证明什么

| 待证命题 | 证明方式 |
|---|---|
| Chaquopy 能在当前 AGP / Kotlin / Gradle 组合下编译 | T1.1 产出 APK |
| CPython 能在 Android 上初始化 | T1.2 屏幕出现 Python 版本号 |
| Python 能起本地 HTTP 服务并被 WebView 加载 | T1.3 页面渲染 + JS 时钟走动 |
| 系统配置到位（权限、明文、启动图） | T1.4 冷启动无白屏、无 cleartext 报错 |

### 1.2 这一批明确不做

| 不做 | 推迟到 | 原因 |
|---|---|---|
| 扩展加载、manifest、热重载 | B2 | 先证明引擎能跑，再谈引擎跑什么 |
| Compose | B5 | 多一个版本约束，多一倍试错面积 |
| 通知、前台 Service、定时 | B3 / B7 | 同上 |
| 签名、release 优化 | B8 | debug 够验证 |
| aiohttp / Flask | B3 | 标准库 `http.server` 零依赖，先跑通 |

---

## 2. 三个前置决策

### 2.1 用 View 体系，不用 Compose

B1 的全部界面只有一个 `WebView` 加一行状态文字。用 Compose 需要额外满足：Kotlin 版本、Compose Compiler 版本、`compileSdk` 三者对齐，而这三者与 Chaquopy 的约束无关。

**决定**：B1 用 `AppCompatActivity` + `FrameLayout` + 原生 `WebView`。B5 做桌面时再引入 Compose——那时 Chaquopy 已经验证过，新增变量出问题时能立刻区分是"Compose 的问题"还是"Python 的问题"。

### 2.2 用标准库 `http.server`，不用 aiohttp

`aiohttp` 需要 wheels、需要 event loop 与 Android 线程模型对齐，任何一个出问题都会让 B1 的失败原因变得模糊。

**决定**：`ThreadingHTTPServer`，单文件 30 行。性能足够（一个人用），依赖为零。B3 若需要 WebSocket 或长连接再换。

### 2.3 单 Activity，不用 SplashActivity

启动图用 `windowBackground` 实现，系统在 Activity 首帧前就会绘制它，效果等同于独立启动页，但少一个 Activity、少一次跳转、少一处状态同步。

**决定**：`MainActivity` 单页 + 主题背景图。

---

## 3. 版本矩阵

### 3.1 首选组合

| 组件 | 版本 | 选择理由 |
|---|---|---|
| Gradle | **8.7**（wrapper） | 本地已装，且满足 AGP 8.5 要求 |
| AGP | **8.5.2** | 与 Gradle 8.7 匹配，与 compileSdk 34 匹配 |
| Kotlin | **1.9.24** | 稳定，不引入 Kotlin 2.0 的新约束 |
| Chaquopy | **17.2.0** | 最新维护版，Maven Central 可下载 |
| JDK | **17** | 已装 |
| compileSdk | **34** | 已装 platform 与 build-tools |
| minSdk | **26** | 覆盖 Android 8.0+，WebView 特性足够 |
| targetSdk | **34** | 与 compileSdk 一致 |
| Python | **3.10**（显式声明） | Chaquopy 17.x 的稳定档位 |

> 关键：**除了 Chaquopy 自身，其余全部使用本地已有组件**。首次构建只需下载 Chaquopy 插件与 Python target，把网络变量降到最低。

### 3.2 试配顺序

```
① AGP 8.5.2 + Gradle 8.7 + Kotlin 1.9.24 + Chaquopy 17.2.0
        │ 失败
        ▼
② 保持 AGP/Gradle，Kotlin 降到 1.9.10
        │ 失败
        ▼
③ Chaquopy 降到 16.1.0（若报 AGP 版本不兼容）
        │ 失败
        ▼
④ AGP 升到 8.13.2 + Gradle 8.13 + 下载 compileSdk 35/36
```

**判据**：报错信息里出现 `chaquo` 且提到 AGP 版本 → 走 ③；出现 Kotlin 元数据不兼容 → 走 ②；出现 Gradle API 缺失 → 走 ④。

### 3.3 wrapper 配置

`gradle/wrapper/gradle-wrapper.properties`：

```properties
distributionBase=GRADLE_USER_HOME
distributionPath=wrapper/dists
distributionUrl=https\://services.gradle.org/distributions/gradle-8.7-bin.zip
zipStoreBase=GRADLE_USER_HOME
zipStorePath=wrapper/dists
```

不用系统 `gradle` 命令，一律 `./gradlew`，避免"我这能编你那不能"的扯皮。

---

## 4. 工程结构

```
<repo>/
├── settings.gradle.kts
├── build.gradle.kts
├── gradle.properties
├── gradle/wrapper/
│   ├── gradle-wrapper.properties
│   └── gradle-wrapper.jar
├── gradlew
└── app/
    ├── build.gradle.kts
    ├── proguard-rules.pro
    └── src/main/
        ├── AndroidManifest.xml
        ├── java/com/potential/shell/
        │   ├── ShellApp.kt        # Application：启动 Python
        │   ├── MainActivity.kt    # 单 Activity：WebView + 状态条
        │   └── PyRuntime.kt       # 解释器生命周期与就绪同步
        ├── python/
        │   ├── bootstrap.py       # 入口：起 HTTP 服务
        │   └── shell/
        │       ├── __init__.py
        │       └── page.py        # 内置首页 HTML（B1 临时）
        └── res/
            ├── xml/network_security_config.xml
            ├── values/themes.xml
            ├── drawable/splash_bg.xml
            └── mipmap-anydpi-v26/ic_launcher.xml
```

**为什么 Python 目录不在 assets**：Chaquopy 用 `sourceSets` 里的 `python.srcDirs` 指定，编译期会被打进 `assets/chaquopy/`，由 `AndroidImporter` 读取。放在 `src/main/python` 是这个插件约定的位置，也便于后续 `plugins/` 用相同的 `sys.path` 机制拼接。

---

## 5. 配置清单

### 5.1 `settings.gradle.kts`

```kotlin
pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}
rootProject.name = "shell"
include(":app")
```

### 5.2 根 `build.gradle.kts`

```kotlin
plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "1.9.24" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}
```

### 5.3 `gradle.properties`

```properties
org.gradle.jvmargs=-Xmx3g -XX:MaxMetaspaceSize=768m -Dfile.encoding=UTF-8
org.gradle.parallel=true
org.gradle.workers.max=4
org.gradle.caching=true
android.useAndroidX=true
android.nonTransitiveRClass=true
kotlin.code.style=official
```

> `workers.max=4` 是实测结果：容器 CPU 配额是 4 核，超了会排队，反而更慢。

### 5.4 `app/build.gradle.kts`

```kotlin
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.potential.shell"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.potential.shell"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "0.1.0"

        ndk { abiFilters += listOf("arm64-v8a") }

        python {
            version = "3.10"
            // B1 不装任何 pip 包，先把引擎跑通
            pip { }
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
            isDebuggable = true
        }
        release {
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }

    sourceSets["main"].python.srcDirs("src/main/python")

    packaging {
        jniLibs { useLegacyPackaging = true }
    }
}

dependencies {
    implementation("androidx.appcompat:appcompat:1.6.1")
    implementation("androidx.core:core-ktx:1.12.0")
}
```

> `useLegacyPackaging = true`：让 `.so` 在安装时解压到 `lib/`，而不是从 APK 内 mmap。Chaquopy 17 对此有要求，设错会报 `dlopen failed`。

### 5.5 `AndroidManifest.xml`

```xml
<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">

    <uses-permission android:name="android.permission.INTERNET" />

    <application
        android:name=".ShellApp"
        android:allowBackup="false"
        android:icon="@mipmap/ic_launcher"
        android:label="Shell"
        android:networkSecurityConfig="@xml/network_security_config"
        android:supportsRtl="true"
        android:theme="@style/Theme.Shell">

        <activity
            android:name=".MainActivity"
            android:exported="true"
            android:configChanges="orientation|screenSize|keyboardHidden"
            android:windowSoftInputMode="adjustResize">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
```

`configChanges` 是必要的：旋转时不重建 Activity，避免 WebView 状态丢失。B5 做多页时再重新评估。

### 5.6 `res/xml/network_security_config.xml`

```xml
<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <domain-config cleartextTrafficPermitted="true">
        <domain includeSubdomains="false">127.0.0.1</domain>
        <domain includeSubdomains="false">localhost</domain>
    </domain-config>
</network-security-config>
```

### 5.7 `res/values/themes.xml`

```xml
<resources>
    <style name="Theme.Shell" parent="Theme.AppCompat.NoActionBar">
        <item name="android:windowBackground">@drawable/splash_bg</item>
        <item name="android:statusBarColor">#0B0D10</item>
        <item name="android:navigationBarColor">#0B0D10</item>
        <item name="android:windowLightStatusBar">false</item>
    </style>
</resources>
```

### 5.8 `res/drawable/splash_bg.xml`

```xml
<?xml version="1.0" encoding="utf-8"?>
<layer-list xmlns:android="http://schemas.android.com/apk/res/android">
    <item>
        <shape android:shape="rectangle">
            <solid android:color="#0B0D10" />
        </shape>
    </item>
    <item android:gravity="center">
        <shape android:shape="oval">
            <size android:width="72dp" android:height="72dp" />
            <solid android:color="#1B1F26" />
        </shape>
    </item>
</layer-list>
```

纯色 + 一个圆点，不做 logo。启动图的作用是"不白屏"，不是"品牌展示"。

---

## 6. 关键实现

### 6.1 `PyRuntime.kt` — 解释器生命周期

```kotlin
package com.potential.shell

import android.content.Context
import android.os.SystemClock
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

object PyRuntime {
    private const val TAG = "PyRuntime"
    private val ready = CountDownLatch(1)

    @Volatile private var starting = false
    @Volatile var port: Int = 0; private set
    @Volatile var version: String = ""; private set
    @Volatile var initMs: Long = 0; private set
    @Volatile var error: String? = null; private set

    fun startAsync(ctx: Context) {
        synchronized(this) {
            if (starting) return
            starting = true
        }
        val appCtx = ctx.applicationContext
        val t0 = SystemClock.elapsedRealtime()

        thread(name = "py-init", priority = Thread.NORM_PRIORITY) {
            try {
                // Python.start 只能调一次，重复调用抛异常
                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(appCtx))
                }
                val boot = Python.getInstance().getModule("bootstrap")
                port = boot.callAttr("start").toInt()
                version = boot.callAttr("py_version").toString()
                initMs = SystemClock.elapsedRealtime() - t0
                Log.i(TAG, "ready: py=$version port=$port ${initMs}ms")
            } catch (t: Throwable) {
                error = t.message ?: t.javaClass.simpleName
                Log.e(TAG, "init failed", t)
            } finally {
                ready.countDown()
            }
        }
    }

    fun awaitReady(timeoutMs: Long = 25_000): Boolean =
        ready.await(timeoutMs, TimeUnit.MILLISECONDS)

    fun statusLine(): String = when {
        error != null -> "Python 启动失败：$error"
        port > 0 -> "Python $version · 127.0.0.1:$port · ${initMs}ms"
        else -> "Python 启动中…"
    }
}
```

**三个约束**：

1. `Python.start()` 必须工作在**非主线程**。它会 `System.load` 原生库并初始化解释器，主线程调用直接 ANR。
2. `Python.start()` 不可重复调用，`isStarted()` 判断是必需的——Application 在进程重建时会重新执行。
3. `error` 要落到状态条上，不能只打日志。用户看得到才有意义。

### 6.2 `ShellApp.kt` — 尽早启动

```kotlin
package com.potential.shell

import android.app.Application

class ShellApp : Application() {
    override fun onCreate() {
        super.onCreate()
        // 在 Application 而非 Activity 启动，避免 Activity 重建时重复初始化
        PyRuntime.startAsync(this)
    }
}
```

### 6.3 `bootstrap.py` — 起服务

```python
import platform
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from shell.page import PAGE

_server = None
_port = 0


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # 静默默认的 stderr 日志，否则每个请求都刷一条
        pass


def start(preferred: int = 31000, tries: int = 10) -> int:
    """绑定 127.0.0.1，端口冲突时在 31000–31009 内顺延。返回实际端口。"""
    global _server, _port
    if _server is not None:
        return _port
    for p in range(preferred, preferred + tries):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), _Handler)
        except OSError:
            continue
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True, name="http").start()
        _server, _port = srv, p
        return p
    raise RuntimeError(f"no free port in {preferred}..{preferred + tries}")


def py_version() -> str:
    return platform.python_version()
```

**要点**：

- `daemon_threads = True`，否则进程退出时 `serve_forever` 会挡住。
- `protocol_version = "HTTP/1.1"` 配合 `Content-Length`，浏览器不会卡在等待响应结束。
- 幂等：重复调用 `start()` 返回已绑定端口，不重复起服务。
- `log_message` 静默：B1 阶段每个请求打一行会淹没有用日志。

### 6.4 `shell/page.py` — 内置页面

```python
import datetime as _dt

PAGE = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Shell</title>
<style>
  :root { color-scheme: dark; }
  html,body { margin:0; height:100%; background:#0B0D10; color:#E6E8EB;
              font:16px/1.5 -apple-system,system-ui,sans-serif; }
  .wrap { height:100%; display:flex; flex-direction:column;
          align-items:center; justify-content:center; gap:16px; }
  .dot { width:10px; height:10px; border-radius:50%; background:#4ADE80;
         box-shadow:0 0 0 6px rgba(74,222,128,.15); }
  .clock { font:600 44px/1 ui-monospace,SFMono-Regular,monospace;
           letter-spacing:-1px; font-variant-numeric:tabular-nums; }
  .label { color:#7A828C; font-size:13px; letter-spacing:.08em; text-transform:uppercase; }
  .meta { position:fixed; bottom:24px; font-size:11px; color:#4B535C; }
</style>
<div class="wrap">
  <div class="dot"></div>
  <div class="label">shell is running</div>
  <div class="clock" id="c">--:--:--</div>
  <div class="meta" id="m"></div>
</div>
<script>
  const pad = n => String(n).padStart(2, '0');
  function tick() {
    const d = new Date();
    document.getElementById('c').textContent =
      `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
  tick(); setInterval(tick, 1000);
  document.getElementById('m').textContent =
    `html served at ${new Date().toLocaleTimeString()} · ua ${navigator.userAgent.match(/Chrome\\/[\\d.]+/) || 'unknown'}`;
</script>
</html>
"""
```

**设计意图**：页面上的秒在跳，一次性证明三件事——Python 服务活着、WebView 加载成功、JS 引擎正常。任何一环断了，秒就不动。

### 6.5 `MainActivity.kt`

```kotlin
package com.potential.shell

import android.annotation.SuppressLint
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import kotlin.concurrent.thread

class MainActivity : AppCompatActivity() {

    private lateinit var web: WebView
    private lateinit var status: TextView

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val root = FrameLayout(this)
        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            setBackgroundColor(Color.parseColor("#0B0D10"))
            webViewClient = WebViewClient()
        }
        status = TextView(this).apply {
            text = PyRuntime.statusLine()
            setTextColor(Color.parseColor("#4B535C"))
            textSize = 10f
            setPadding(48, 24, 48, 24)
        }

        root.addView(web, MATCH_PARENT, MATCH_PARENT)
        root.addView(
            status,
            FrameLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.BOTTOM or Gravity.START)
        )
        setContentView(root)

        thread(name = "wait-py") {
            val ok = PyRuntime.awaitReady()
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                status.text = PyRuntime.statusLine()
                if (ok && PyRuntime.port > 0) {
                    web.loadUrl("http://127.0.0.1:${PyRuntime.port}/")
                }
            }
        }
    }

    @Deprecated("B1 用旧 API，B5 引入 OnBackPressedDispatcher")
    override fun onBackPressed() {
        if (::web.isInitialized && web.canGoBack()) web.goBack()
        else super.onBackPressed()
    }

    override fun onDestroy() {
        if (::web.isInitialized) {
            web.loadUrl("about:blank")
            web.destroy()
        }
        super.onDestroy()
    }
}
```

**竞态处理**：`awaitReady` 在子线程阻塞，最长 25 秒。回主线程后先查 `isFinishing || isDestroyed`，否则 Activity 已销毁还 `loadUrl` 会崩。

---

## 7. 启动时序

```
t=0    system → ShellApp.onCreate                        [main]
         └─ PyRuntime.startAsync()
              └─ thread "py-init" 启动                    [worker]
                   ├─ Python.start(AndroidPlatform)       ~300–800 ms
                   ├─ getModule("bootstrap")              ~50 ms
                   ├─ bootstrap.start()  → bind 31000    ~20 ms
                   └─ ready.countDown()

t=0    system → MainActivity.onCreate                     [main]
         ├─ 构建 FrameLayout{WebView, TextView}
         ├─ setContentView（此时 windowBackground 已被首帧覆盖）
         └─ thread "wait-py" → ready.await(25s)           [worker]

t≈500  ready 放行
         └─ runOnUiThread → status 更新 → web.loadUrl()
t≈800  首帧渲染，页面出现，秒表开始走
```

**两个可能的卡点**：

1. `Python.start()` 超过 25 秒 → 状态条显示"启动中…"，页面不加载。真机上几乎不会，除非 Python target 没打进 APK。
2. 端口全占 → `bootstrap.start()` 抛错 → `error` 被设置 → 状态条显示失败原因。

---

## 8. 构建与产物

```bash
cd <repo>
./gradlew :app:assembleDebug --no-daemon --stacktrace
```

| 项 | 值 |
|---|---|
| 产物 | `app/build/outputs/apk/debug/app-debug.apk` |
| 预期体积 | 14–20 MB（含 libpython + stdlib + arm64 原生库） |
| 首次构建 | 3–6 分钟（下 Chaquopy 插件 + Python target） |
| 增量构建 | 20–60 秒 |

**产物验证**（我这边做，不需要你）：

```bash
unzip -l app-debug.apk | grep -E "libpython|chaquopy|lib/arm64"
```

必须能看到 `lib/arm64-v8a/libpython3.10.so` 与 `assets/chaquopy/` 下的 stdlib。看不到就是打包配置错了，不用往下走。

---

## 9. 验证清单

### T1.1 — 我能编译

| 检查 | 通过标准 |
|---|---|
| `assembleDebug` 退出码 | 0 |
| APK 内 `lib/arm64-v8a/` | 含 `libpython3.10.so` |
| APK 内 `assets/chaquopy/` | 含 stdlib 压缩包 |
| `aapt2 dump badging` | `package: name='com.potential.shell'`，`native-code: 'arm64-v8a'` |

### T1.2 — 你能看到 Python

装上 APK，打开。

| 观察点 | 通过标准 |
|---|---|
| 屏幕底部小字 | `Python 3.10.x · 127.0.0.1:31000 · NNNms` |
| 数字 | 不是 0，通常在 200–900 之间 |
| 崩溃 | 无 |

### T1.3 — 你能看到页面

| 观察点 | 通过标准 |
|---|---|
| 页面中央 | 一个绿点 + `SHELL IS RUNNING` + 大号时钟 |
| 秒 | 每秒跳动 |
| 底部灰字 | 包含 `Chrome/xx.x` 的 UA 片段 |

秒不动 = JS 没跑；页面全黑但状态条正常 = WebView 加载失败；两者都正常但白屏 = HTML 内容问题。

### T1.4 — 系统配置

| 操作 | 通过标准 |
|---|---|
| 冷启动（后台彻底杀掉再开） | 期间看到深色背景 + 圆点，不是白屏 |
| 旋转屏幕 | 不崩溃，秒继续走 |
| 飞行模式下打开 | 页面照常（全本地，不依赖网络） |
| 返回键 | 退出 App，不报错 |

---

## 10. 故障排查

| 现象 | 原因 | 处置 |
|---|---|---|
| `Namespace not specified` | AGP 8 要求显式 namespace | 检查 `android { namespace = ... }` |
| `Could not find com.chaquo.python` | 仓库缺 Maven Central | `pluginManagement.repositories` 补 `mavenCentral()` |
| `No module named 'bootstrap'` | `python.srcDirs` 没配对 | 确认 `src/main/python/bootstrap.py` 存在且 `sourceSets` 已声明 |
| `dlopen failed: library "libpython3.10.so" not found` | ABI 不匹配或未解压 | 检查 `abiFilters` 只含 arm64；`useLegacyPackaging = true` |
| `Cleartext HTTP traffic to 127.0.0.1 not permitted` | 缺 network config | 检查 manifest 的 `networkSecurityConfig` 与 xml 内容 |
| 状态条一直"启动中…" | Python 初始化抛异常被吞 | 看 logcat `PyRuntime`；或延长 timeout |
| 页面 `ERR_CONNECTION_REFUSED` | 服务未 bind 成功 | 状态条会显示 error；检查端口是否被占 |
| 白屏且状态条正常 | HTML 为空或 WebView 未 attach | 用 `chrome://inspect` 远程调试 |
| 编译报 Kotlin 元数据版本不符 | Kotlin 与 AGP 不配 | 降 Kotlin 到 1.9.10 |
| `Duplicate class` | 依赖冲突 | `./gradlew :app:dependencies` 排查 |

---

## 11. 交付物

| 文件 | 位置 | 给谁 |
|---|---|---|
| `app-debug.apk` | `app/build/outputs/apk/debug/` | 你安装 |
| 构建日志摘要 | 我在对话里贴关键行 | 你判断是否需要重试 |
| 本设计文档 | `docs/DESIGN-T1.md` | 存档 |

---

## 12. T1 通过之后

T1.4 验证通过意味着：**技术选型成立，Chaquopy 可用，本地 HTTP + WebView 链路可用**。

之后 B2 开始写扩展加载器——那部分是纯业务代码，不涉及新的平台风险。届时工程会从"单 Activity 演示"演进成"扩展宿主"，`bootstrap.py` 会被 `shell/server.py` 取代，`page.py` 移出内置页、变成示例扩展的一部分。

这些演进路径在 B2 详设里写。
