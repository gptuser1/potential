package com.potential.shell

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.ConsoleMessage
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import com.chaquo.python.Python
import kotlin.concurrent.thread

/**
 * 一个 WebView 装桌面，每个扩展再各装一个。
 *
 * 为什么不是单 WebView 里跳来跳去：那样「返回」只能退全局 history，
 * A 跳到 B 之后返回会回到 A 的上一页而不是 A 本身；而且 B 一加载，
 * A 的 JS 上下文就没了，回到 A 等于重新进。一个扩展一个 WebView，
 * 这两件事都自然成立——这正是 FR-7.6 要的「返回栈按扩展隔离」。
 */
class MainActivity : AppCompatActivity() {

    private lateinit var root: FrameLayout
    private lateinit var desk: WebView
    private lateinit var loading: ProgressBar
    private lateinit var errBox: LinearLayout
    private lateinit var errText: TextView

    /** 栈底在下、栈顶在上。最后一个就是屏幕上看得见的那个。 */
    private class Page(val id: String, var path: String, val view: WebView)

    private val stack = ArrayList<Page>()

    /** onCreate 时从 savedInstanceState 里读出来的待恢复栈，等内核就绪后再建。 */
    private var pending: Bundle? = null

    /** 通知点击带来的扩展 id，等内核就绪后再跳。 */
    @Volatile
    private var pendingExt: String? = null

    private val pickZip =
        registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            if (uri != null) importZip(uri)
        }

    private val pickBackup =
        registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            if (uri != null) restoreZip(uri)
        }

    private val askNotify =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (!granted) Log.w(TAG, "通知权限被拒绝，扩展通知不会显示")
        }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        root = FrameLayout(this)
        root.setBackgroundColor(Color.parseColor(BG))

        desk = WebView(this).apply {
            configure(this)
            addJavascriptInterface(Bridge(deskPage = true), "Shell")
            webViewClient = clientFor(null)
            webChromeClient = consoleLogger()
        }

        loading = ProgressBar(this).apply {
            visibility = View.GONE
            indeterminateTintList = android.content.res.ColorStateList.valueOf(
                Color.parseColor("#4C8DFF")
            )
        }

        errBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor(BG))
            setPadding(dp(30), dp(30), dp(30), dp(30))
            visibility = View.GONE

            addView(TextView(this@MainActivity).apply {
                text = "页面打不开"
                setTextColor(Color.parseColor("#E8ECF2"))
                textSize = 17f
                gravity = Gravity.CENTER
            })
            errText = TextView(this@MainActivity).apply {
                setTextColor(Color.parseColor("#7F8B99"))
                textSize = 12.5f
                gravity = Gravity.CENTER
                setPadding(0, dp(10), 0, dp(20))
            }
            addView(errText, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(Button(this@MainActivity).apply {
                text = "重试"
                setOnClickListener {
                    errBox.visibility = View.GONE
                    val top = stack.lastOrNull()
                    if (top != null) top.view.reload() else openDesk()
                }
            }, LinearLayout.LayoutParams(dp(160), WRAP_CONTENT))
        }

        root.addView(desk, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        root.addView(errBox, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        root.addView(
            loading,
            FrameLayout.LayoutParams(dp(40), dp(40), Gravity.CENTER)
        )
        setContentView(root)

        window.statusBarColor = Color.parseColor(BG)
        window.navigationBarColor = Color.parseColor(BG)

        pending = savedInstanceState

        thread(name = "wait-py") {
            val ok = PyRuntime.awaitReady()
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (!ok || PyRuntime.port <= 0) {
                    showError("内核没有起来", PyRuntime.statusLine())
                    return@runOnUiThread
                }
                restoreOrOpenDesk()
            }
        }

        // Android 13 起通知要运行时授权。没授权时 Notifier.show 会返回 false，
        // 扩展能感知到（ctx.notify 的返回值），不会静默失败。
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            askNotify.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    // ---------------------------------------------------------------- 页面栈

    private fun base() = "http://127.0.0.1:${PyRuntime.port}"

    private fun urlOf(id: String, path: String): String {
        val p = if (path.startsWith("/")) path else "/$path"
        return "${base()}/ext/$id$p"
    }

    private fun openDesk() {
        desk.visibility = View.VISIBLE
        if (desk.url.isNullOrEmpty() || desk.url == "about:blank") {
            desk.loadUrl("${base()}/")
        }
    }

    /** 打开扩展。已经在栈里的复用（状态还在），不在的新建一个。 */
    private fun openExt(id: String, path: String = "/") {
        if (PyRuntime.port <= 0) {
            showError("内核还没起来", "稍等一下再点，或者从菜单里重试")
            return
        }

        val idx = stack.indexOfFirst { it.id == id }
        if (idx >= 0) {
            // 往回找到它，把压在它上面的都关掉——和 singleTask 一个语义：
            // 再打开一个已经开着的扩展，是回到它，不是再开一份
            while (stack.size - 1 > idx) {
                closePage(stack.removeAt(stack.size - 1))
            }
            val page = stack[idx]
            if (path != "/" && page.path != path) {
                page.path = path
                page.view.loadUrl(urlOf(id, path))
            }
        } else {
            val page = newPage(id, path)
            stack.add(page)
            root.addView(
                page.view,
                0,
                FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT)
            )
            page.view.loadUrl(urlOf(id, path))
            while (stack.size > MAX_STACK) {
                closePage(stack.removeAt(0))
            }
        }
        showTop()
    }

    private fun popToDesk() {
        while (stack.isNotEmpty()) closePage(stack.removeAt(stack.size - 1))
        showTop()
    }

    private fun showTop() {
        val top = stack.lastOrNull()
        desk.visibility = if (top == null) View.VISIBLE else View.GONE
        stack.forEach { it.view.visibility = if (it === top) View.VISIBLE else View.GONE }
        if (top == null) {
            errBox.visibility = View.GONE
            loading.visibility = View.GONE
            desk.post {
                // 桌面 WebView 一直活着，不会重新加载，只能显式叫它刷新一次
                desk.evaluateJavascript("window.__onShow && window.__onShow()", null)
            }
        }
    }

    private fun closePage(p: Page) {
        root.removeView(p.view)
        try {
            p.view.loadUrl("about:blank")
            p.view.destroy()
        } catch (t: Throwable) {
            Log.w(TAG, "destroy webview ${p.id} failed", t)
        }
    }

    private fun isTop(v: WebView) = stack.lastOrNull()?.view === v

    // ---------------------------------------------------------------- WebView

    @SuppressLint("SetJavaScriptEnabled")
    private fun configure(wv: WebView) {
        wv.setBackgroundColor(Color.parseColor(BG))
        wv.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            cacheMode = WebSettings.LOAD_NO_CACHE
            allowFileAccess = false
            allowContentAccess = false
            mediaPlaybackRequiresUserGesture = true
            // 扩展页是自己写的响应式页面，双指缩放只会让人误触
            setSupportZoom(false)
            builtInZoomControls = false
            displayZoomControls = false
            useWideViewPort = true
            loadWithOverviewMode = false
        }
    }

    private fun newPage(id: String, path: String): Page {
        val wv = WebView(this)
        configure(wv)
        // 扩展也挂桥，但只有 open 一个方法：页面之间要能跳，
        // 而文件选择、导入这些只属于宿主
        wv.addJavascriptInterface(Bridge(deskPage = false), "Shell")
        wv.webViewClient = clientFor(id)
        wv.webChromeClient = consoleLogger()
        return Page(id, path, wv)
    }

    private fun consoleLogger() = object : WebChromeClient() {
        override fun onConsoleMessage(m: ConsoleMessage): Boolean {
            Log.d("WebView", "${m.message()}  @${m.lineNumber()}")
            return true
        }
    }

    /**
     * extId 为 null 的是桌面。桌面里的任何 /ext/<id> 都被拦下来交给宿主，
     * 所以桌面的 history 永远只有一页，返回键从扩展回来时不会退成白页。
     */
    private fun clientFor(extId: String?) = object : WebViewClient() {

        override fun shouldOverrideUrlLoading(
            view: WebView,
            req: WebResourceRequest
        ): Boolean = intercept(view, req.url, extId)

        override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
            if (extId == null) {
                // 桌面的兜底：桥没拦住、WebView 已经开始导航到扩展页时，
                // 立刻停掉再交给宿主。不然桌面会被顶掉。
                if (url != null && url.startsWith("${base()}/ext/")) {
                    view.stopLoading()
                    intercept(view, Uri.parse(url), null)
                    view.loadUrl("${base()}/")
                }
                return
            }
            if (!isTop(view)) return
            errBox.visibility = View.GONE
            loading.visibility = View.VISIBLE
        }

        override fun onPageFinished(view: WebView, url: String?) {
            if (extId == null || !isTop(view)) return
            loading.visibility = View.GONE
            errBox.visibility = View.GONE
        }

        override fun onReceivedError(
            view: WebView,
            req: WebResourceRequest,
            err: WebResourceError
        ) {
            if (extId == null || !req.isForMainFrame || !isTop(view)) return
            loading.visibility = View.GONE
            showError("加载失败", "${err.description}（${err.errorCode}）")
        }
    }

    private fun intercept(from: WebView, uri: Uri, extId: String?): Boolean {
        val host = uri.host ?: return false

        if (host != "127.0.0.1" && host != "localhost") {
            // 外链交给系统浏览器：扩展不该把宿主变成一个脱不出去的壳
            if (uri.scheme == "http" || uri.scheme == "https") {
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                } catch (t: Throwable) {
                    Log.w(TAG, "open external failed: $uri", t)
                }
                return true
            }
            return false
        }

        val segs = (uri.path ?: "/").trim('/').split('/').filter { it.isNotEmpty() }

        if (segs.isEmpty()) {
            popToDesk()
            return true
        }

        if (segs[0] != "ext" || segs.size < 2) return false

        val id = segs[1]
        if (!ID_OK.matches(id)) return true

        val tail = if (segs.size > 2) "/" + segs.drop(2).joinToString("/") else ""
        val path = buildString {
            append(if (tail.isEmpty()) "/" else tail)
            uri.query?.let { append('?').append(it) }
            uri.fragment?.let { append('#').append(it) }
        }

        // 同一个扩展内部的跳转交回 WebView，历史才会真的累积
        val cur = stack.lastOrNull()
        if (extId != null && extId == id && cur != null && isTop(from)) {
            cur.path = path
            return false
        }

        openExt(id, path)
        return true
    }

    private fun showError(title: String, detail: String) {
        errText.text = "$title\n$detail"
        errBox.visibility = View.VISIBLE
        loading.visibility = View.GONE
    }

    // ---------------------------------------------------------------- 恢复

    private fun restoreOrOpenDesk() {
        val saved = pending
        pending = null

        val jump = pendingExt
        pendingExt = null
        if (jump != null) {
            desk.loadUrl("${base()}/")
            openExt(jump)
            return
        }

        val ids = saved?.getStringArrayList(KEY_IDS)
        val paths = saved?.getStringArrayList(KEY_PATHS)

        if (ids.isNullOrEmpty() || paths == null) {
            desk.loadUrl("${base()}/")
            return
        }

        // 逐个把扩展页还原。saveState 存的是 back/forward 链，
        // WebView 会自己重新拉取，内核已经在跑，来得及。
        ids.forEachIndexed { i, id ->
            val path = paths.getOrNull(i) ?: "/"
            val page = newPage(id, path)
            stack.add(page)
            root.addView(
                page.view,
                0,
                FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT)
            )
            val b = saved.getBundle("$KEY_WV$i")
            var ok = false
            if (b != null) {
                try {
                    ok = page.view.restoreState(b) != null
                } catch (t: Throwable) {
                    Log.w(TAG, "restoreState $id failed", t)
                }
            }
            if (!ok) page.view.loadUrl(urlOf(id, path))
        }
        showTop()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putStringArrayList(KEY_IDS, ArrayList(stack.map { it.id }))
        outState.putStringArrayList(KEY_PATHS, ArrayList(stack.map { it.path }))
        stack.forEachIndexed { i, p ->
            try {
                val b = Bundle()
                p.view.saveState(b)
                outState.putBundle("$KEY_WV$i", b)
            } catch (t: Throwable) {
                Log.w(TAG, "saveState ${p.id} failed", t)
            }
        }
    }

    // ---------------------------------------------------------------- 入口

    override fun onNewIntent(intent: Intent?) {
        super.onNewIntent(intent)
        setIntent(intent)
        val ext = extIdFrom(intent) ?: return
        if (PyRuntime.port > 0) openExt(ext) else pendingExt = ext
    }

    /** potential://ext/<id> → id。id 必须符合目录名规则，避免拼出奇怪路径。 */
    private fun extIdFrom(i: Intent?): String? {
        val d = i?.data ?: return null
        if (d.scheme != "potential" || d.host != "ext") return null
        val id = d.lastPathSegment ?: return null
        return if (ID_OK.matches(id)) id else null
    }

    // ---------------------------------------------------------------- 桥

    /**
     * 只有桌面 WebView 挂了这个接口，扩展 WebView 根本没挂——
     * 扩展页里 window.Shell 是 undefined，不是「有但调用失败」。
     */
    private inner class Bridge(private val deskPage: Boolean) {

        /**
         * 页面请求换一个扩展。走桥而不是 location.href，是因为
         * JS 发起的同源导航未必会进 shouldOverrideUrlLoading——
         * 真漏过去，A 的 WebView 里就会加载 B，隔离当场破掉。
         */
        @JavascriptInterface
        fun open(id: String, path: String) {
            if (!ID_OK.matches(id)) return
            val p = if (path.startsWith("/")) path else "/$path"
            runOnUiThread {
                if (!isFinishing && !isDestroyed) openExt(id, p)
            }
        }

        @JavascriptInterface
        fun back() {
            runOnUiThread {
                if (!isFinishing && !isDestroyed) onBackPressed()
            }
        }

        @JavascriptInterface
        fun pickZip() {
            if (!deskPage) return          // 扩展不许弹宿主的选择器
            runOnUiThread {
                try {
                    pickZip.launch(
                        arrayOf("application/zip", "application/octet-stream", "*/*")
                    )
                } catch (t: Throwable) {
                    Log.e(TAG, "launch picker failed", t)
                }
            }
        }

        @JavascriptInterface
        fun pickBackup() {
            if (!deskPage) return
            runOnUiThread {
                try {
                    pickBackup.launch(
                        arrayOf("application/zip", "application/octet-stream", "*/*")
                    )
                } catch (t: Throwable) {
                    Log.e(TAG, "launch backup picker failed", t)
                }
            }
        }

        @JavascriptInterface
        fun version(): String = PyRuntime.statusLine()
    }

    // ---------------------------------------------------------------- 导入

    private fun importZip(uri: Uri) {
        thread(name = "import-zip") {
            val json = try {
                val name = queryName(uri) ?: "upload.zip"
                val bytes = contentResolver.openInputStream(uri)?.use { it.readBytes() }
                    ?: throw IllegalStateException("打不开这个文件")

                if (bytes.size > MAX_ZIP) {
                    throw IllegalStateException(
                        "文件 ${bytes.size / 1048576} MB，超过 32 MB 上限"
                    )
                }

                val py = Python.getInstance()
                val kernel = py.getModule("shell.loader").callAttr("kernel")
                py.getModule("shell.importer")
                    .callAttr("install_json", kernel, name, bytes)
                    .toString()
            } catch (t: Throwable) {
                Log.e(TAG, "import failed", t)
                """{"ok":false,"error":${quote(t.message ?: t.javaClass.simpleName)}}"""
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                desk.evaluateJavascript(
                    "window.__importResult && window.__importResult($json)", null
                )
            }
        }
    }

    private fun queryName(uri: Uri): String? = try {
        contentResolver.query(uri, null, null, null, null)?.use { c ->
            val i = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if (i >= 0 && c.moveToFirst()) c.getString(i) else null
        }
    } catch (t: Throwable) {
        null
    }

    // ---------------------------------------------------------------- 恢复备份

    private fun restoreZip(uri: Uri) {
        thread(name = "restore-zip") {
            val json = try {
                val name = queryName(uri) ?: "backup.zip"
                val bytes = contentResolver.openInputStream(uri)?.use { it.readBytes() }
                    ?: throw IllegalStateException("打不开这个文件")

                if (bytes.size > MAX_ZIP) {
                    throw IllegalStateException(
                        "文件 ${bytes.size / 1048576} MB，超过 32 MB 上限"
                    )
                }

                val py = Python.getInstance()
                val kernel = py.getModule("shell.loader").callAttr("kernel")
                py.getModule("shell.backup")
                    .callAttr("restore_json", kernel, name, bytes)
                    .toString()
            } catch (t: Throwable) {
                Log.e(TAG, "restore failed", t)
                """{"ok":false,"error":${quote(t.message ?: t.javaClass.simpleName)}}"""
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                desk.evaluateJavascript(
                    "window.__restoreResult && window.__restoreResult($json)", null
                )
            }
        }
    }

    // ---------------------------------------------------------------- 生命周期

    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        val top = stack.lastOrNull()
        if (top == null) {
            super.onBackPressed()
            return
        }
        // 先退扩展内部的页面历史，退到底了才退出扩展
        if (top.view.canGoBack()) {
            top.view.goBack()
            return
        }
        closePage(stack.removeAt(stack.size - 1))
        showTop()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        // 转屏不重建 Activity，WebView 也就不会丢页面——但为了验证
        // 真的重建时也站得住，onSaveInstanceState 那条路照样保留着。
    }

    override fun onPause() {
        super.onPause()
        // 后台时暂停定时器，省电；回前台由 WebView 自己恢复
        stack.lastOrNull()?.view?.onPause()
    }

    override fun onResume() {
        super.onResume()
        stack.lastOrNull()?.view?.onResume()
    }

    override fun onDestroy() {
        stack.forEach { closePage(it) }
        stack.clear()
        if (::desk.isInitialized) {
            try {
                desk.loadUrl("about:blank")
                desk.destroy()
            } catch (t: Throwable) {
                Log.w(TAG, "destroy desk failed", t)
            }
        }
        super.onDestroy()
    }

    private fun dp(v: Int): Int =
        (v * resources.displayMetrics.density + 0.5f).toInt()

    companion object {
        private const val TAG = "MainActivity"
        private const val BG = "#0B0D10"
        private const val MAX_ZIP = 32 * 1024 * 1024

        /** 同时开着的扩展页上限。再多几乎都是误触堆出来的。 */
        private const val MAX_STACK = 6

        private const val KEY_IDS = "stack.ids"
        private const val KEY_PATHS = "stack.paths"
        private const val KEY_WV = "wv"

        /** 与 manifest 校验用的是同一套规则：小写字母开头，只含小写字母数字下划线连字符 */
        private val ID_OK = Regex("^[a-z0-9][a-z0-9_-]{0,62}$")
    }
}

/** 把 Java 字符串安全地塞进 JS 字面量。 */
private fun quote(s: String): String {
    val sb = StringBuilder("\"")
    for (c in s) {
        when {
            c == '"' -> sb.append("\\\"")
            c == '\\' -> sb.append("\\\\")
            c == '\n' -> sb.append("\\n")
            c == '\r' -> sb.append("\\r")
            c == '\t' -> sb.append("\\t")
            c < ' ' -> sb.append(String.format("\\u%04x", c.code))
            else -> sb.append(c)
        }
    }
    return sb.append('"').toString()
}
