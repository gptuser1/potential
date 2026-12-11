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

                // App 只有一个版本：foxbuild 打进 APK 的 versionName。读出来传给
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
     * 首次启动把内置示例放进 plugins/。
     *
     * 只在目标不存在时复制：用户改过示例、或者改名换姓，都不能被下次启动覆盖。
     * 删掉整个 plugins 目录后重进 App，示例会重新出现——这正是想要的行为。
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
            if (dest.exists()) continue
            try {
                copyAssetTree(ctx, "builtin/$n", dest)
                Log.i(TAG, "seeded builtin/$n")
            } catch (t: Throwable) {
                Log.w(TAG, "seed $n failed", t)
                dest.deleteRecursively()
            }
        }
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
