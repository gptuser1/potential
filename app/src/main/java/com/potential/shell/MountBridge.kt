package com.potential.shell

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.util.Log
import androidx.documentfile.provider.DocumentFile
import org.json.JSONArray
import org.json.JSONObject
import java.nio.charset.Charset

/**
 * 命名挂载卷的宿主实现（Adapter 的被适配端）。
 *
 * Python 侧的 Volume 只认「卷名 + 相对路径」，这里把相对路径翻译成 SAF 授权树上的
 * DocumentFile 操作。为什么放 Kotlin：content:// 的遍历、建文件、持久化权限
 * 都是 Android API，在 Python 里拼 Document URI 既啰嗦又容易漏 flag。
 *
 * 返回值约定：
 *  - listJson 返回 JSON 数组字符串（错误时返回 {"ok":false,"error":...}）
 *  - 其余方法失败时抛异常，由 Python 侧 mountio 统一转成 MountIOError
 *  - 所有路径参数都已过 Volume._resolve 的防线，这里只做最低限度的兜底
 */
object MountBridge {

    private const val TAG = "MountBridge"
    private const val MIME = "application/octet-stream"

    @Volatile
    private var appCtx: Context? = null

    @JvmStatic
    fun init(ctx: Context) {
        appCtx = ctx.applicationContext
    }

    // ---------------------------------------------------------------- 路径

    private fun ctx(): Context =
        appCtx ?: throw IllegalStateException("MountBridge 尚未初始化")

    private fun segments(rel: String?): List<String> {
        if (rel.isNullOrBlank() || rel == ".") return emptyList()
        val parts = rel.trim('/').split('/').filter { it.isNotEmpty() }
        for (p in parts) {
            if (p == "." || p == ".." || p.contains('\\')) {
                throw SecurityException("非法路径段：$rel")
            }
        }
        return parts
    }

    /** 从 treeUri 出发，顺着相对路径走到目标 DocumentFile。不存在返回 null。 */
    private fun find(uri: String, rel: String?): DocumentFile? {
        var node = DocumentFile.fromTreeUri(ctx(), Uri.parse(uri))
            ?: throw IllegalArgumentException("不是有效的目录授权 URI：$uri")
        for (seg in segments(rel)) {
            node = node.findFile(seg) ?: return null
        }
        return node
    }

    /** 走到父目录，最后一段作为文件名交给调用方创建/打开。 */
    private fun parentOf(uri: String, rel: String?): Pair<DocumentFile, String> {
        val parts = segments(rel)
        if (parts.isEmpty()) throw IllegalArgumentException("路径为空")
        var dir = DocumentFile.fromTreeUri(ctx(), Uri.parse(uri))
            ?: throw IllegalArgumentException("不是有效的目录授权 URI：$uri")
        for (seg in parts.dropLast(1)) {
            dir = dir.findFile(seg) ?: dir.createDirectory(seg)
                ?: throw IllegalStateException("无法创建目录：$seg")
        }
        return dir to parts.last()
    }

    // ---------------------------------------------------------------- 读

    @JvmStatic
    fun listJson(uri: String, rel: String?): String {
        return try {
            val dir = find(uri, rel)
            val arr = JSONArray()
            if (dir != null && dir.isDirectory) {
                for (child in dir.listFiles()) {
                    val o = JSONObject()
                    o.put("name", child.name ?: "")
                    o.put("dir", child.isDirectory)
                    o.put("size", if (child.isFile) child.length() else 0L)
                    o.put("mtime", child.lastModified() / 1000L)
                    arr.put(o)
                }
            }
            arr.toString()
        } catch (t: Throwable) {
            Log.w(TAG, "list failed: $uri $rel", t)
            JSONObject().put("ok", false).put("error", msg(t)).toString()
        }
    }

    @JvmStatic
    fun readText(uri: String, rel: String?, encoding: String?): String {
        val node = find(uri, rel) ?: throw java.io.FileNotFoundException(rel)
        val cs = try {
            Charset.forName(encoding ?: "UTF-8")
        } catch (t: Throwable) {
            Charsets.UTF_8
        }
        ctx().contentResolver.openInputStream(node.uri)?.use { input ->
            return String(input.readBytes(), cs)
        } ?: throw java.io.FileNotFoundException(rel)
    }

    @JvmStatic
    fun readBytes(uri: String, rel: String?): ByteArray {
        val node = find(uri, rel) ?: throw java.io.FileNotFoundException(rel)
        ctx().contentResolver.openInputStream(node.uri)?.use { input ->
            return input.readBytes()
        } ?: throw java.io.FileNotFoundException(rel)
    }

    // ---------------------------------------------------------------- 写

    @JvmStatic
    fun writeText(uri: String, rel: String?, text: String?, encoding: String?): String {
        return writeBytes(uri, rel, (text ?: "").toByteArray(
            try { Charset.forName(encoding ?: "UTF-8") } catch (t: Throwable) { Charsets.UTF_8 }
        ))
    }

    @JvmStatic
    fun writeBytes(uri: String, rel: String?, data: ByteArray?): String {
        val (dir, name) = parentOf(uri, rel)
        val file = dir.findFile(name) ?: dir.createFile(MIME, name)
            ?: throw IllegalStateException("无法创建文件：$name")
        ctx().contentResolver.openOutputStream(file.uri, "wt")?.use { out ->
            out.write(data ?: ByteArray(0))
        } ?: throw IllegalStateException("无法写入：$name")
        return name
    }

    @JvmStatic
    fun appendText(uri: String, rel: String?, text: String?, encoding: String?): String {
        val bytes = (text ?: "").toByteArray(
            try { Charset.forName(encoding ?: "UTF-8") } catch (t: Throwable) { Charsets.UTF_8 }
        )
        val (dir, name) = parentOf(uri, rel)
        val file = dir.findFile(name) ?: dir.createFile(MIME, name)
            ?: throw IllegalStateException("无法创建文件：$name")
        ctx().contentResolver.openOutputStream(file.uri, "wa")?.use { out ->
            out.write(bytes)
        } ?: throw IllegalStateException("无法追加：$name")
        return name
    }

    @JvmStatic
    fun mkdir(uri: String, rel: String?): String {
        val (dir, name) = parentOf(uri, rel)
        val made = dir.findFile(name) ?: dir.createDirectory(name)
            ?: throw IllegalStateException("无法创建目录：$name")
        return made.name ?: name
    }

    @JvmStatic
    fun remove(uri: String, rel: String?): Boolean {
        val node = find(uri, rel) ?: return false
        if (rel.isNullOrBlank()) throw SecurityException("不能删除挂载根")
        return node.delete()
    }

    // ---------------------------------------------------------------- 查询

    @JvmStatic
    fun exists(uri: String, rel: String?): Boolean = find(uri, rel)?.exists() ?: false

    @JvmStatic
    fun isFile(uri: String, rel: String?): Boolean = find(uri, rel)?.isFile ?: false

    @JvmStatic
    fun isDir(uri: String, rel: String?): Boolean = find(uri, rel)?.isDirectory ?: false

    @JvmStatic
    fun size(uri: String, rel: String?): Long {
        val node = find(uri, rel) ?: return 0L
        return if (node.isFile) node.length() else 0L
    }

    /** 授权名建议：从 treeUri 的 document id 末段取，清洗成合法卷名字符集。 */
    @JvmStatic
    fun suggestName(uri: String): String {
        return try {
            val id = DocumentsContract.getTreeDocumentId(Uri.parse(uri)) ?: ""
            val last = id.substringAfterLast('/').ifBlank { id }
            val cleaned = Uri.decode(last)
                .replace(Regex("[^A-Za-z0-9_-]"), "_")
                .trim('_')
                .take(32)
            cleaned.ifBlank { "volume" }
        } catch (t: Throwable) {
            "volume"
        }
    }

    /**
     * 把 treeUri 解析成给人看的文件系统路径（仅展示，不代表应用有直接文件权限）。
     * 外部存储文档的 document id 形如 "primary:Download" 或 "XXXX-XXXX:DCIM"：
     *   primary -> /storage/emulated/0
     *   卷序列号 -> /storage/<序列号>
     * 其余 provider 无法映射到真实路径时，返回 document id 本身，至少能看出挂的是哪。
     */
    @JvmStatic
    fun describePath(uri: String): String {
        return try {
            val id = DocumentsContract.getTreeDocumentId(Uri.parse(uri)) ?: return uri
            val colon = id.indexOf(':')
            if (colon < 0) return id
            val root = id.substring(0, colon)
            val rest = Uri.decode(id.substring(colon + 1))
            val base = if (root.equals("primary", ignoreCase = true)) {
                "/storage/emulated/0"
            } else if (root.matches(Regex("[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}"))) {
                "/storage/$root"
            } else {
                return "$root:$rest"
            }
            if (rest.isBlank()) base else "$base/$rest"
        } catch (t: Throwable) {
            uri
        }
    }

    private fun msg(t: Throwable): String =
        t.message?.take(200) ?: t.javaClass.simpleName
}
