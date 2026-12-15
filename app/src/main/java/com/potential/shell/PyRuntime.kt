package com.potential.shell

import android.content.Context
import android.os.SystemClock
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * Python 解释器的生命周期与就绪状态。
 *
 * 四条硬约束：
 * 1. Python.start() 不能在主线程调用，会 ANR
 * 2. Python.start() 不可重复调用，进程重建时会再次执行 onCreate
 * 3. 失败原因必须能被界面读到，不能只写日志
 * 4. 扩展目录走 getExternalFilesDir，Python 侧需要真实路径，只能由这里传
 */
object PyRuntime {

    private const val TAG = "PyRuntime"

    private val ready = CountDownLatch(1)

    @Volatile
    private var starting = false

    @Volatile
    var port: Int = 0
        private set

    @Volatile
    var version: String = ""
        private set

    @Volatile
    var initMs: Long = 0
        private set

    @Volatile
    var pluginsPath: String = ""
        private set

    @Volatile
    var error: String? = null
        private set

    fun startAsync(ctx: Context) {
        synchronized(this) {
            if (starting) return
            starting = true
        }

        val appCtx = ctx.applicationContext
        val t0 = SystemClock.elapsedRealtime()

        thread(name = "py-init", priority = Thread.NORM_PRIORITY) {
            try {
                // 外部存储不可用（极少见）时退回内部目录，功能不受影响，
                // 只是文件管理器更看不到了
                val extRoot = appCtx.getExternalFilesDir(null) ?: appCtx.filesDir
                val plugins = File(extRoot, "plugins")
                val data = appCtx.filesDir
                plugins.mkdirs()

                seedBuiltins(appCtx, plugins)

                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(appCtx))
                }

                // App 只有一个版本：ci-build 打进 APK 的 versionName。读出来传给
                // 内核，让 /state、备份、ctx.kernel 都显示实际出包版本，而不是写死值。
                val versionName = try {
                    @Suppress("DEPRECATION")
                    appCtx.packageManager.getPackageInfo(appCtx.packageName, 0).versionName ?: ""
                } catch (t: Throwable) {
                    Log.w(TAG, "read versionName failed", t)
                    ""
                }

                val boot = Python.getInstance().getModule("bootstrap")
                port = boot.callAttr(
                    "start_from_host", plugins.absolutePath, data.absolutePath, versionName
                ).toInt()
                version = boot.callAttr("py_version").toString()
                pluginsPath = plugins.absolutePath
                initMs = SystemClock.elapsedRealtime() - t0
                Log.i(TAG, "ready: py=$version port=$port ${initMs}ms plugins=$pluginsPath")
            } catch (t: Throwable) {
                error = t.message ?: t.javaClass.simpleName
                Log.e(TAG, "init failed", t)
            } finally {
                ready.countDown()
            }
        }
    }

    fun awaitReady(timeoutMs: Long = 25_000L): Boolean =
        ready.await(timeoutMs, TimeUnit.MILLISECONDS)

    fun statusLine(): String = when {
        error != null -> "Python 启动失败：$error"
        port > 0 -> "Python $version · 127.0.0.1:$port · ${initMs}ms"
        else -> "Python 启动中…"
    }

    /**
     * 启动时把 APK 内置目录（assets/builtin/<id>/）放进 plugins/。
     *
     * 目标不存在：直接复制，并写 .builtin 标记（内核据此把内置种子视为免确认）。
     * 目标已存在：只有内置版本更高（或本地清单损坏）才覆盖——用户从仓库更新到
     * 更高版本后，不能被 APK 里的旧种子回退；覆盖后旧标记随目录一起消失，
     * 新版本会按普通 core 走一次授权确认。
     * 删掉整个 plugins 目录后重进 App，种子会重新出现——这正是想要的行为。
     */
    private fun seedBuiltins(ctx: Context, plugins: File) {
        val names = try {
            ctx.assets.list("builtin") ?: return
        } catch (t: Throwable) {
            Log.w(TAG, "list builtin failed", t)
            return
        }

        for (n in names) {
            val dest = File(plugins, n)
            try {
                val assetVer = assetVersion(ctx, "builtin/$n").orEmpty()
                if (dest.exists()) {
                    val localVer = localManifestVersion(dest)
                    if (assetVer.isNotEmpty() && localVer != null &&
                        compareVersion(localVer, assetVer) >= 0) {
                        continue
                    }
                    dest.deleteRecursively()
                }
                copyAssetTree(ctx, "builtin/$n", dest)
                File(dest, ".builtin").writeText(assetVer)
                Log.i(TAG, "seeded builtin/$n $assetVer")
            } catch (t: Throwable) {
                Log.w(TAG, "seed $n failed", t)
                dest.deleteRecursively()
            }
        }
    }

    private fun assetVersion(ctx: Context, src: String): String? = try {
        ctx.assets.open("$src/manifest.json").use { ins ->
            val txt = ins.readBytes().toString(Charsets.UTF_8)
            org.json.JSONObject(txt).optString("version", "")
        }
    } catch (t: Throwable) {
        null
    }

    private fun localManifestVersion(dest: File): String? = try {
        val mf = File(dest, "manifest.json")
        if (!mf.isFile) null
        else org.json.JSONObject(mf.readText(Charsets.UTF_8)).optString("version", "")
    } catch (t: Throwable) {
        null
    }

    /** 语义化版本比较（1.2.3 形式）：a>b 正，a<b 负，相等 0。 */
    private fun compareVersion(a: String, b: String): Int {
        fun parts(s: String) = s.substringBefore('-').substringBefore('+')
            .split('.').map { it.toIntOrNull() ?: 0 }
        val pa = parts(a)
        val pb = parts(b)
        for (i in 0 until maxOf(pa.size, pb.size)) {
            val c = pa.getOrElse(i) { 0 }.compareTo(pb.getOrElse(i) { 0 })
            if (c != 0) return c
        }
        return 0
    }

    private fun copyAssetTree(ctx: Context, src: String, dst: File) {
        val children = ctx.assets.list(src) ?: emptyArray()
        if (children.isEmpty()) {
            dst.parentFile?.mkdirs()
            ctx.assets.open(src).use { input ->
                dst.outputStream().use { out -> input.copyTo(out) }
            }
        } else {
            dst.mkdirs()
            for (c in children) {
                copyAssetTree(ctx, "$src/$c", File(dst, c))
            }
        }
    }
}
