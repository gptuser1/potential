package com.potential.shell

import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.util.Log
import androidx.core.content.FileProvider
import com.chaquo.python.Python
import kotlin.concurrent.thread
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream

/**
 * 原子宿主能力的唯一收口（页面 —HTTP→ 内核 —Host→ 这里）。
 *
 * 这里只做 Android 必须由 Kotlin 做的动作：拉起系统选择器、拿 SAF 授权、
 * 分享/保存文件、读写剪贴板、打开外链、重启进程/清缓存。它不认识
 * 「zip 是扩展包还是备份」——选完只回传 uri + 元数据 + 暂存副本路径，
 * 解压、校验、落盘全部由 Python 侧根据调用来源决定。
 */
object HostBridge {

    private const val TAG = "HostBridge"
    private const val MAX_STAGE = 128L * 1024 * 1024

    @Volatile
    private var appCtx: Context? = null

    @Volatile
    private var activity: MainActivity? = null

    fun init(ctx: Context) {
        appCtx = ctx.applicationContext
    }

    fun attach(a: MainActivity) {
        activity = a
    }

    fun detach(a: MainActivity) {
        if (activity === a) activity = null
    }

    private fun ctx(): Context? = appCtx ?: activity?.applicationContext

    // ---------------------------------------------------------------- Python 入口

    /** 选一个文档。结果通过 [deliver] 异步回给 Python，不区分用途。 */
    @JvmStatic
    fun pickDocument(reqId: String, mime: String) {
        val a = activity
        if (a == null) {
            deliver(reqId, errorJson("宿主界面未就绪"))
            return
        }
        a.runOnUiThread { a.launchPickDocument(reqId, mime) }
    }

    /** SAF 目录授权。拿到的 tree uri 与建议卷名回给 Python。 */
    @JvmStatic
    fun requestMount(reqId: String) {
        val a = activity
        if (a == null) {
            deliver(reqId, errorJson("宿主界面未就绪"))
            return
        }
        a.runOnUiThread { a.launchRequestMount(reqId) }
    }

    /** Kotlin 把选择结果交回 Python（shell.hostbridge.on_result）。 */
    @JvmStatic
    fun deliver(reqId: String, payload: String) {
        thread(name = "host-deliver") {
            try {
                Python.getInstance().getModule("shell.hostbridge")
                    .callAttr("on_result", reqId, payload)
            } catch (t: Throwable) {
                Log.w(TAG, "deliver $reqId failed", t)
            }
        }
    }

    // ---------------------------------------------------------------- 结果构造

    @JvmStatic
    fun cancelledJson(): String =
        JSONObject()
            .put("ok", false)
            .put("cancelled", true)
            .put("error", "已取消选择")
            .toString()

    @JvmStatic
    fun errorJson(message: String): String =
        JSONObject().put("ok", false).put("error", message).toString()

    /**
     * 把选中的文档读成一份元数据 + 缓存副本。
     *
     * 返回 URI + name/size/mime；副本落到 cache/hoststage/，Python 读完即删。
     * 不在这里按 mime 判断业务类型，也不解压。
     */
    @JvmStatic
    fun stageDocument(uri: Uri): String {
        return try {
            val c = ctx() ?: throw IllegalStateException("宿主未初始化")
            val resolver = c.contentResolver
            var name = "document"
            resolver.query(uri, null, null, null, null)?.use { cur ->
                val ni = cur.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (ni >= 0 && cur.moveToFirst()) {
                    name = cur.getString(ni) ?: name
                }
            }
            val safeName = name.replace(Regex("[\\\\/:*?\"<>|\\u0000-\\u001F]"), "_")
                .take(120)
                .ifBlank { "document" }
            val dir = File(c.cacheDir, "hoststage").apply { mkdirs() }
            val cutoff = System.currentTimeMillis() - 24 * 3600 * 1000L
            dir.listFiles()?.forEach {
                if (it.lastModified() < cutoff) it.delete()
            }
            val dst = File(dir, "${System.currentTimeMillis()}-$safeName")
            var total = 0L
            resolver.openInputStream(uri)?.use { input ->
                FileOutputStream(dst).use { out ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        total += n
                        if (total > MAX_STAGE) {
                            throw IllegalStateException(
                                "文件超过 ${MAX_STAGE / 1048576} MB 上限"
                            )
                        }
                        out.write(buf, 0, n)
                    }
                }
            } ?: throw IllegalStateException("打不开这个文件")
            val mime = resolver.getType(uri) ?: "application/octet-stream"
            JSONObject()
                .put("ok", true)
                .put("uri", uri.toString())
                .put("name", name)
                .put("size", total)
                .put("mime", mime)
                .put("path", dst.absolutePath)
                .toString()
        } catch (t: Throwable) {
            Log.e(TAG, "stage document failed", t)
            errorJson(t.message ?: t.javaClass.simpleName)
        }
    }

    /** 持久化 SAF 目录授权，返回 tree uri + 建议卷名。 */
    @JvmStatic
    fun stageMount(uri: Uri): String {
        return try {
            val c = ctx() ?: throw IllegalStateException("宿主未初始化")
            val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or
                Intent.FLAG_GRANT_WRITE_URI_PERMISSION
            c.contentResolver.takePersistableUriPermission(uri, flags)
            JSONObject()
                .put("ok", true)
                .put("uri", uri.toString())
                .put("name", MountBridge.suggestName(uri.toString()))
                .toString()
        } catch (t: Throwable) {
            Log.e(TAG, "grant mount failed", t)
            errorJson(t.message ?: t.javaClass.simpleName)
        }
    }

    // ---------------------------------------------------------------- 同步原子能力

    @JvmStatic
    fun shareFile(path: String, mime: String, title: String): String {
        return try {
            val c = ctx() ?: throw IllegalStateException("宿主未初始化")
            val f = File(path).canonicalFile
            if (!allowed(c, f)) throw SecurityException("只能分享应用自己的文件")
            if (!f.isFile) throw java.io.FileNotFoundException("文件不存在")
            val uri = FileProvider.getUriForFile(c, "${c.packageName}.fileprovider", f)
            val send = Intent(Intent.ACTION_SEND).apply {
                type = mime.ifBlank { "application/octet-stream" }
                putExtra(Intent.EXTRA_STREAM, uri)
                if (title.isNotBlank()) putExtra(Intent.EXTRA_SUBJECT, title)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            val chooser = Intent.createChooser(send, title.ifBlank { "分享" })
            val a = activity
            if (a != null) a.startActivity(chooser)
            else c.startActivity(chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            JSONObject().put("ok", true).toString()
        } catch (t: Throwable) {
            Log.w(TAG, "share file failed", t)
            errorJson(t.message ?: t.javaClass.simpleName)
        }
    }

    @JvmStatic
    fun openExternal(url: String): Boolean {
        val c = ctx() ?: return false
        val uri = Uri.parse(url)
        val scheme = uri.scheme?.lowercase() ?: return false
        if (scheme in BLOCKED_SCHEMES) return false
        return try {
            val it = Intent(Intent.ACTION_VIEW, uri)
            val a = activity
            if (a != null) a.startActivity(it)
            else c.startActivity(it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            true
        } catch (t: Throwable) {
            Log.w(TAG, "open external failed: $url", t)
            false
        }
    }

    @JvmStatic
    fun clipboard(action: String, text: String): String {
        return try {
            val c = ctx() ?: throw IllegalStateException("宿主未初始化")
            val cm = c.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                ?: throw IllegalStateException("剪贴板不可用")
            if (action == "write") {
                cm.setPrimaryClip(ClipData.newPlainText("Potential", text))
                JSONObject().put("ok", true).toString()
            } else {
                val clip = cm.primaryClip
                val out = if (clip != null && clip.itemCount > 0) {
                    clip.getItemAt(0).coerceToText(c)?.toString() ?: ""
                } else ""
                JSONObject().put("ok", true).put("text", out).toString()
            }
        } catch (t: Throwable) {
            Log.w(TAG, "clipboard $action failed", t)
            errorJson(t.message ?: t.javaClass.simpleName)
        }
    }

    @JvmStatic
    fun saveDownload(path: String, name: String, mime: String): String {
        return try {
            val c = ctx() ?: throw IllegalStateException("宿主未初始化")
            val f = File(path).canonicalFile
            if (!allowed(c, f)) throw SecurityException("只能保存应用自己的文件")
            if (!f.isFile) throw java.io.FileNotFoundException("文件不存在")
            val display = sanitizeName(name.ifBlank { f.name })
            val type = mime.ifBlank { "application/octet-stream" }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, display)
                    put(MediaStore.Downloads.MIME_TYPE, type)
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                val resolver = c.contentResolver
                val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                    ?: throw IllegalStateException("无法创建下载文件")
                resolver.openOutputStream(uri)?.use { out ->
                    f.inputStream().use { it.copyTo(out) }
                } ?: throw IllegalStateException("写不了下载文件")
                val done = ContentValues().apply {
                    put(MediaStore.Downloads.IS_PENDING, 0)
                }
                resolver.update(uri, done, null, null)
                JSONObject()
                    .put("ok", true)
                    .put("name", display)
                    .put("path", "Downloads/$display")
                    .toString()
            } else {
                @Suppress("DEPRECATION")
                val dir = Environment.getExternalStoragePublicDirectory(
                    Environment.DIRECTORY_DOWNLOADS
                )
                val dst = File(dir, display)
                try {
                    if (!dir.exists()) dir.mkdirs()
                    f.inputStream().use { input ->
                        dst.outputStream().use { out -> input.copyTo(out) }
                    }
                    JSONObject().put("ok", true).put("name", display)
                        .put("path", dst.absolutePath).toString()
                } catch (e: SecurityException) {
                    // Android 10 以下写公共目录要存储权限；没给就退到应用自己的下载目录
                    val fallback = c.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
                        ?: c.cacheDir
                    if (!fallback.exists()) fallback.mkdirs()
                    val outFile = File(fallback, display)
                    f.inputStream().use { input ->
                        outFile.outputStream().use { out -> input.copyTo(out) }
                    }
                    JSONObject().put("ok", true).put("name", display)
                        .put("path", outFile.absolutePath).toString()
                }
            }
        } catch (t: Throwable) {
            Log.w(TAG, "save download failed", t)
            errorJson(t.message ?: t.javaClass.simpleName)
        }
    }

    @JvmStatic
    fun restartKernel(): Boolean {
        val a = activity ?: return false
        a.runOnUiThread { a.restartFromHost() }
        return true
    }

    @JvmStatic
    fun clearWebCache(): Boolean {
        val a = activity ?: return false
        a.runOnUiThread { a.clearWebCacheFromHost() }
        return true
    }

    // ---------------------------------------------------------------- 内部

    private fun allowed(c: Context, f: File): Boolean {
        val roots = listOfNotNull(
            c.filesDir,
            c.cacheDir,
            c.getExternalFilesDir(null),
            c.externalCacheDir,
        )
        for (root in roots) {
            val rp = root.canonicalPath
            if (f.path == rp || f.path.startsWith(rp + File.separator)) return true
        }
        return false
    }

    private fun sanitizeName(raw: String): String {
        val cleaned = raw.replace(Regex("[\\\\/:*?\"<>|\\u0000-\\u001F]"), "_")
            .trim()
            .take(120)
        return cleaned.ifBlank { "download.bin" }
    }

    private val BLOCKED_SCHEMES = setOf(
        "file", "content", "javascript", "about", "data", "blob"
    )
}
