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
        // CI (foxbuild) injects the version via env; keep literal defaults for local builds.
        versionCode = (System.getenv("VERSION_CODE") ?: "13").toInt()
        versionName = System.getenv("VERSION_NAME") ?: "0.8.0"

        ndk {
            abiFilters += listOf("arm64-v8a")
        }
    }

    signingConfigs {
        // 本地与 CI 共用仓库里的 debug 签名，保证新构建能覆盖安装、数据不丢。
        // 这是公开的 debug key，不是发布密钥；release 签名在 B8 单独配。
        getByName("debug") {
            val shared = rootProject.file("ci/debug.keystore")
            if (shared.exists()) {
                storeFile = shared
                storePassword = "android"
                keyAlias = "androiddebugkey"
                keyPassword = "android"
            }
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
            isDebuggable = true
        }
        release {
            isMinifyEnabled = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }

    // Chaquopy 的产物在构建期就固定下来：运行时没有 pip，
    // 加库必须重新编译。B3 的 4 个第三方库就是这一次定死的。
}

chaquopy {
    defaultConfig {
        // Chaquopy 需要一个本机 CPython 3.10 来解析 pip 依赖，minor 版本
        // 必须与打包进 APK 的解释器一致（3.10）。BUILD_PYTHON 优先；没设时
        // 依次找常见安装位置，都没有就交给 Chaquopy 用 PATH 里的 python3.10。
        val buildPy = System.getenv("BUILD_PYTHON") ?: listOf(
            "/usr/bin/python3.10",
            "/usr/local/bin/python3.10",
            "/opt/homebrew/bin/python3.10",
            "/root/.pyenv/versions/3.10.9/bin/python3.10",
        ).firstOrNull { file(it).exists() }
        if (buildPy != null) buildPython(buildPy)

        pip {
            // http：ctx.http 的实现。requests 依赖 certifi，Android 上
            // 标准库 ssl 缺 CA 根证书时它能把证书带上，省掉一堆 TLS 问题
            install("requests")
            // 图像：SPEC 定的唯一预置重库。扩展压缩图片、出缩略图、
            // 生成分享长图都靠它，标准库没有替代品
            install("pillow")
        }
    }
}

dependencies {
    implementation("androidx.appcompat:appcompat:1.6.1")
    implementation("androidx.core:core-ktx:1.12.0")
    // 命名挂载卷：DocumentFile 遍历 SAF 授权树
    implementation("androidx.documentfile:documentfile:1.0.1")
}
