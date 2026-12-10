package com.potential.shell

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.util.Log
import androidx.documentfile.provider.DocumentFile
import org.json.JSONArray
import org.json.JSONObject
import java.io.InputStream
import java.io.OutputStream
import java.nio.charset.Charset
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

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

    /** 走到父目录，最后一段作为文件名交给调用方创建/打开。会补建中间目录。 */
    private fun parentOf(uri: String, rel: String?, create: Boolean = true): Pair<DocumentFile, String> {
        val parts = segments(rel)
        if (parts.isEmpty()) throw IllegalArgumentException("路径为空")
        var dir = DocumentFile.fromTreeUri(ctx(), Uri.parse(uri))
            ?: throw IllegalArgumentException("不是有效的目录授权 URI：$uri")
        for (seg in parts.dropLast(1)) {
            val next = dir.findFile(seg)
            if (next != null) {
                dir = next
            } else if (create) {
                dir = dir.createDirectory(seg)
                    ?: throw IllegalStateException("无法创建目录：$seg")
            } else {
                throw java.io.FileNotFoundException("父目录不存在：$seg")
            }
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
    fun appendBytes(uri: String, rel: String?, data: ByteArray?): String {
        val (dir, name) = parentOf(uri, rel)
        val file = dir.findFile(name) ?: dir.createFile(MIME, name)
            ?: throw IllegalStateException("无法创建文件：$name")
        ctx().contentResolver.openOutputStream(file.uri, "wa")?.use { out ->
            out.write(data ?: ByteArray(0))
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

    /**
     * 同卷内移动/改名。同父目录走 renameDocument（只改名），跨父目录走
     * moveDocument（原生移动 + 保元数据），都比「读+写+删」快且不撞读取上限。
     *
     * 目标已存在时先删（对齐 os.rename 的文件覆盖语义）；源与目标同一文档
     * 时直接返回；禁止把目录移动进它自己（dst 在 src 之下）。
     */
    @JvmStatic
    fun rename(uri: String, srcRel: String?, dstRel: String?): String {
        if (srcRel.isNullOrBlank() || dstRel.isNullOrBlank()) {
            throw SecurityException("不能移动挂载根")
        }
        val srcParts = segments(srcRel)
        val dstParts = segments(dstRel)
        if (srcParts.isEmpty() || dstParts.isEmpty()) {
            throw SecurityException("不能移动挂载根")
        }
        // 不能把目录移动进它自己：dst 以 src 的路径为前缀
        if (dstParts.size > srcParts.size && dstParts.take(srcParts.size) == srcParts) {
            throw SecurityException("不能把目录移动进它自己：$srcRel → $dstRel")
        }

        val source = find(uri, srcRel) ?: throw java.io.FileNotFoundException(srcRel)
        val (dstDir, dstName) = parentOf(uri, dstRel, create = false)
        if (source.uri == dstDir.uri && source.name == dstName) return dstName

        val cr = ctx().contentResolver
        // 同父判定用路径段比较，不依赖两个 Uri 的表示是否完全一致。
        val sameParent = srcParts.dropLast(1) == dstParts.dropLast(1)

        // 目标已存在：先删，对齐覆盖语义（源自身除外）
        dstDir.findFile(dstName)?.let { existing ->
            if (existing.uri != source.uri && !existing.delete()) {
                throw IllegalStateException("无法覆盖目标：$dstName")
            }
        }

        val moved: Uri = if (sameParent) {
            DocumentsContract.renameDocument(cr, source.uri, dstName)
                ?: throw IllegalStateException("无法重命名：$dstName")
        } else {
            val sourceParentUri = source.parentFile?.uri
                ?: throw IllegalStateException("无法取得源父目录：$srcRel")
            val relocated = DocumentsContract.moveDocument(
                cr, source.uri, sourceParentUri, dstDir.uri
            ) ?: throw IllegalStateException("无法移动：$srcRel")
            if (source.name != dstName) {
                DocumentsContract.renameDocument(cr, relocated, dstName) ?: relocated
            } else {
                relocated
            }
        }
        Log.d(TAG, "rename ok: $srcRel -> $dstRel (${moved.lastPathSegment})")
        return dstName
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

    // ---------------------------------------------------------------- 流式 IO
    //
    // 大文件（>64MB）不能靠 readBytes/writeBytes 整块进内存，SAF 也不支持
    // seek。这里用一个整数 id 持有打开的输入/输出流，Python 侧分块读写，
    // close 时统一释放。id 是进程内递增计数，不跨进程共享——停扩展时
    // closeAllStreams 会兜底释放所有未关闭的句柄。

    private class Stream(val input: InputStream?, val output: OutputStream?) {
        fun closeQuietly() {
            input?.close()
            output?.close()
        }
    }

    private val streams = ConcurrentHashMap<Int, Stream>()
    private val streamSeq = AtomicInteger(0)

    /** 打开流返回 id。mode 语义同 Python：含 r 读、含 w/a/x 写（w 截断、a 追加）。 */
    @JvmStatic
    fun openStream(uri: String, rel: String?, mode: String?): Int {
        val m = mode ?: "r"
        val writing = m.any { it in "wax+" }
        val cr = ctx().contentResolver
        if (writing) {
            val (dir, name) = parentOf(uri, rel)
            val file = dir.findFile(name) ?: dir.createFile(MIME, name)
                ?: throw IllegalStateException("无法创建文件：$name")
            val out = cr.openOutputStream(file.uri, if ('a' in m) "wa" else "wt")
                ?: throw IllegalStateException("无法写入：$name")
            val id = streamSeq.incrementAndGet()
            streams[id] = Stream(null, out)
            return id
        }
        val node = find(uri, rel) ?: throw java.io.FileNotFoundException(rel)
        val input = cr.openInputStream(node.uri) ?: throw java.io.FileNotFoundException(rel)
        val id = streamSeq.incrementAndGet()
        streams[id] = Stream(input, null)
        return id
    }

    /** 从读流取 n 字节；n<=0 视为 1。返回空数组表示 EOF。 */
    @JvmStatic
    fun streamRead(id: Int, n: Int): ByteArray {
        val s = streams[id] ?: throw IllegalStateException("无效的流 id：$id（可能已关闭）")
        val input = s.input ?: throw IllegalStateException("该流不可读")
        val want = if (n <= 0) 1 else n
        val buf = ByteArray(want)
        var off = 0
        // 尽量读满，和 Python BufferedReader.read(n) 语义一致
        while (off < want) {
            val got = input.read(buf, off, want - off)
            if (got < 0) break
            off += got
        }
        return if (off == 0) ByteArray(0) else buf.copyOf(off)
    }

    @JvmStatic
    fun streamWrite(id: Int, data: ByteArray?) {
        val s = streams[id] ?: throw IllegalStateException("无效的流 id：$id（可能已关闭）")
        val out = s.output ?: throw IllegalStateException("该流不可写")
        out.write(data ?: ByteArray(0))
    }

    @JvmStatic
    fun streamFlush(id: Int) {
        streams[id]?.output?.flush()
    }

    @JvmStatic
    fun streamClose(id: Int) {
        streams.remove(id)?.closeQuietly()
    }

    /** 停扩展 / 卸载时的兜底：关闭所有仍持有的流。 */
    @JvmStatic
    fun closeAllStreams() {
        for (s in streams.values) s.closeQuietly()
        streams.clear()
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
