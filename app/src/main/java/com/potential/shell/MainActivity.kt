package com.potential.shell

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.DownloadManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.Message
import android.os.SystemClock
import android.provider.OpenableColumns
import android.util.Base64
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowManager
import android.webkit.ConsoleMessage
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.MimeTypeMap
import android.webkit.RenderProcessGoneDetail
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebChromeClient.FileChooserParams
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.WebViewDatabase
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import com.chaquo.python.Python
import java.io.File
import java.util.Locale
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

    /** 原生启动图：Python 没起来之前盖住整屏，避免一片黑。 */
    private lateinit var splash: LinearLayout
    private lateinit var splashSub: TextView

    private val createAt = SystemClock.elapsedRealtime()
    private var startupLogged = false
    private var restarting = false

    /**
     * 系统 WebView 低于 87 时，桌面改成 /lite 轻量页，扩展入口交给外部浏览器。
     * 完整界面用到 CSS inset（87）和 flex gap（84），旧内核硬加载只会白屏。
     */
    @Volatile
    private var liteMode = false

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

    /**
     * SAF 目录授权：选一个文件夹，拿到长期可读写的 treeUri。
     * takePersistableUriPermission 是关键——不调它，重启后授权就失效，
     * 挂载卷会退化成 MountGone 替身。
     */
    private val pickMount =
        registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
            if (uri != null) grantMount(uri)
        }

    /** WebView 里 <input type="file"> 的回调，选择结束或取消都要回传一次。 */
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null

    /** HTML5 视频全屏时临时盖在界面上的 View。 */
    private var customView: View? = null
    private var customViewCallback: WebChromeClient.CustomViewCallback? = null

    private val pickFile =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            val cb = fileChooserCallback
            fileChooserCallback = null
            if (cb == null) return@registerForActivityResult
            val uris = if (result.resultCode == Activity.RESULT_OK) {
                val clip = result.data?.clipData
                val single = result.data?.data
                when {
                    clip != null -> Array(clip.itemCount) { clip.getItemAt(it).uri }
                    single != null -> arrayOf(single)
                    else -> emptyArray<Uri>()
                }
            } else {
                null
            }
            cb.onReceiveValue(uris)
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
        liteMode = currentWebViewMajor() in 1 until MIN_FULL_MAJOR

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

        // 启动图是原生 View，不依赖 WebView：主题里的 windowBackground 只在
        // 首帧之前有效，Python 启动那几百毫秒仍然会露出黑屏。
        splash = buildSplash()
        root.addView(splash, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        // 兜底：错误路径会自己 hideSplash，这里只防「内核起了但首屏永远不完成」
        Handler(Looper.getMainLooper()).postDelayed({ hideSplash() }, 20_000)

        setContentView(root)

        window.statusBarColor = Color.parseColor(BG)
        window.navigationBarColor = Color.parseColor(BG)

        // FR-9.10：WebView 版本是内核问题的第一排查线索，冷启动就写进日志
        val wvPkg = WebView.getCurrentWebViewPackage()
        Log.i(
            TAG,
            "webview=${wvPkg?.packageName ?: "?"} ${wvPkg?.versionName ?: "?"}"
        )

        pending = savedInstanceState
        // 冷启动也要接住通知里的 potential://ext/<id>；热启动走 onNewIntent。
        if (savedInstanceState == null) pendingExt = extIdFrom(intent)

        thread(name = "wait-py") {
            val ok = PyRuntime.awaitReady()
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (!ok || PyRuntime.port <= 0) {
                    showError("内核启动失败", PyRuntime.statusLine())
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

    /** WebView 内核主版本；从 UA 的 Chrome/xx 取，和服务端、降级页显示同源。
     *  包名 versionName 在部分设备上是 app 版本（可能 < 87），会让新内核被误判降级。
     *  取不到返回 0，交给服务端按 UA 再判断一次。 */
    private fun currentWebViewMajor(): Int = try {
        val ua = desk.settings.userAgentString ?: ""
        Regex("Chrome/(\\d+)").find(ua)?.groupValues?.get(1)?.toIntOrNull() ?: 0
    } catch (t: Throwable) {
        Log.w(TAG, "read WebView version from UA failed", t)
        0
    }

    private fun deskUrl(): String = if (liteMode) "${base()}/lite" else "${base()}/"

    private fun urlOf(id: String, path: String): String {
        val p = if (path.startsWith("/")) path else "/$path"
        return "${base()}/ext/$id$p"
    }

    private fun openDesk() {
        desk.visibility = View.VISIBLE
        if (desk.url.isNullOrEmpty() || desk.url == "about:blank") {
            desk.loadUrl(deskUrl())
        }
    }

    /** 打开扩展。已经在栈里的复用（状态还在），不在的新建一个。 */
    private fun openExt(id: String, path: String = "/") {
        if (PyRuntime.port <= 0) {
            showError("内核尚未就绪", "稍后重试，或从菜单重启")
            return
        }

        // 旧内核不接扩展页：完整页面需要 Chromium 87，直接交给外部浏览器。
        if (liteMode) {
            if (!openExternal(Uri.parse(urlOf(id, path)))) {
                showError(
                    "无法打开浏览器",
                    "系统 WebView 低于 Chromium 87，扩展页需要在浏览器中打开"
                )
            }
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
        }
        // 桌面与扩展 WebView 都是常驻复用的，不会重新加载，只能显式叫它刷新一次。
        // 不给这个通知，扩展（httpd 请求次数等）回到页面时停在旧值，得重进才更新。
        val showView = top?.view ?: desk
        showView.post {
            showView.evaluateJavascript("window.__onShow && window.__onShow()", null)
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
            // target=_blank / window.open 需要打开多窗口，再交给 onCreateWindow 接管
            setSupportMultipleWindows(true)
            useWideViewPort = true
            loadWithOverviewMode = false
        }
        wv.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            startDownload(url, userAgent, contentDisposition, mimeType)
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

        override fun onCreateWindow(
            view: WebView?,
            isDialog: Boolean,
            isUserGesture: Boolean,
            resultMsg: Message?
        ): Boolean {
            val transport = resultMsg?.obj as? WebView.WebViewTransport ?: return false
            val popup = WebView(this@MainActivity).apply {
                configure(this)
                webViewClient = object : WebViewClient() {
                    private var routed = false
                    override fun shouldOverrideUrlLoading(
                        v: WebView,
                        req: WebResourceRequest
                    ): Boolean {
                        if (routed) return true
                        routed = true
                        val uri = req.url
                        try {
                            root.removeView(v)
                            v.destroy()
                        } catch (t: Throwable) {
                            Log.w(TAG, "destroy popup failed", t)
                        }
                        if (uri.scheme == "about") return true
                        val local = uri.host == "127.0.0.1" || uri.host == "localhost"
                        if (local) {
                            intercept(v, uri, null)
                        } else if (uri.scheme != null && uri.scheme !in INTERNAL_SCHEMES) {
                            openExternal(uri)
                        }
                        return true
                    }
                }
            }
            // 临时 WebView 需要一个父容器；0×0 避免窗口打开时闪一下
            root.addView(popup, FrameLayout.LayoutParams(0, 0))
            transport.webView = popup
            resultMsg.sendToTarget()
            return true
        }

        override fun onShowCustomView(
            view: View?,
            callback: WebChromeClient.CustomViewCallback?
        ) {
            if (view == null || customView != null) {
                callback?.onCustomViewHidden()
                return
            }
            customView = view
            customViewCallback = callback
            root.addView(view, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
            window.addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN)
        }

        override fun onHideCustomView() {
            hideCustomView()
        }

        override fun onShowFileChooser(
            webView: WebView?,
            filePathCallback: ValueCallback<Array<Uri>>?,
            fileChooserParams: FileChooserParams?
        ): Boolean {
            if (filePathCallback == null) return false
            fileChooserCallback?.onReceiveValue(null)
            fileChooserCallback = filePathCallback
            val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                // 不按 accept 过滤：不同文件提供方对 CSV 的 MIME 不一致，
                // 过滤后文件会被置灰；类型交给扩展自己校验。
                type = "*/*"
                if (fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE) {
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                }
            }
            return try {
                pickFile.launch(intent)
                true
            } catch (t: Throwable) {
                Log.w(TAG, "open file chooser failed", t)
                fileChooserCallback = null
                filePathCallback.onReceiveValue(null)
                false
            }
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
                // 服务端按 UA 重定向到 /lite；即使版本号读不到，这里也能记住降级状态
                if (url != null && url.contains("/lite")) liteMode = true
                // 桌面的兜底：桥没拦住、WebView 已经开始导航到扩展页时，
                // 立刻停掉再交给宿主。不然桌面会被顶掉。
                if (url != null && url.startsWith("${base()}/ext/")) {
                    view.stopLoading()
                    intercept(view, Uri.parse(url), null)
                    view.loadUrl(deskUrl())
                }
                return
            }
            if (!isTop(view)) return
            errBox.visibility = View.GONE
            loading.visibility = View.VISIBLE
        }

        override fun onPageFinished(view: WebView, url: String?) {
            // 任何一页（桌面或恢复出来的扩展页）先画出来就可以撤启动图了
            hideSplash()
            logStartupOnce()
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

        override fun onReceivedHttpError(
            view: WebView,
            req: WebResourceRequest,
            resp: WebResourceResponse
        ) {
            if (!req.isForMainFrame || resp.statusCode < 500) return
            if (extId != null && !isTop(view)) return
            loading.visibility = View.GONE
            showError("加载失败", "HTTP ${resp.statusCode} ${resp.reasonPhrase ?: ""}".trim())
        }

        override fun onRenderProcessGone(
            view: WebView,
            detail: RenderProcessGoneDetail?
        ): Boolean {
            val crashedId = extId
            if (crashedId == null) {
                // 桌面的渲染进程挂了，只能重建 Activity；Python 进程不受影响
                showError("页面已崩溃", "正在重新打开…")
                Handler(Looper.getMainLooper()).postDelayed({
                    if (!isFinishing && !isDestroyed) recreate()
                }, 300)
                return true
            }
            val page = stack.firstOrNull { it.view === view }
            if (page != null) {
                stack.remove(page)
                try {
                    root.removeView(view)
                    view.destroy()
                } catch (t: Throwable) {
                    Log.w(TAG, "destroy crashed page ${page.id} failed", t)
                }
                showTop()
                Toast.makeText(
                    this@MainActivity,
                    "「${page.id}」页面已崩溃，已关闭",
                    Toast.LENGTH_SHORT
                ).show()
            }
            return true
        }
    }

    private fun intercept(from: WebView, uri: Uri, extId: String?): Boolean {
        val host = uri.host

        if (host != "127.0.0.1" && host != "localhost") {
            // 外链交给系统处理：扩展不该把宿主变成一个脱不出去的壳
            if (uri.scheme == "http" || uri.scheme == "https") return openExternal(uri)
            if (uri.scheme != null && uri.scheme !in INTERNAL_SCHEMES) return openExternal(uri)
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

    /** 打开系统能处理的链接；未知协议返回 false，让 WebView 自己报错。 */
    private fun openExternal(uri: Uri): Boolean {
        val intent = try {
            if (uri.scheme == "intent") {
                Intent.parseUri(uri.toString(), Intent.URI_INTENT_SCHEME)
            } else {
                Intent(Intent.ACTION_VIEW, uri)
            }
        } catch (t: Throwable) {
            Log.w(TAG, "parse external intent failed: $uri", t)
            return false
        }
        return try {
            startActivity(intent)
            true
        } catch (t: Throwable) {
            Log.w(TAG, "open external failed: $uri", t)
            Toast.makeText(this, "没有能打开这个链接的应用", Toast.LENGTH_SHORT).show()
            false
        }
    }

    // ---------------------------------------------------------------- 下载 / 全屏

    private fun startDownload(
        url: String,
        userAgent: String?,
        contentDisposition: String?,
        mimeType: String?
    ) {
        when {
            url.startsWith("data:") -> saveDataUrl(url, mimeType)
            url.startsWith("blob:") -> Toast.makeText(
                this, "暂不支持 blob 下载", Toast.LENGTH_SHORT
            ).show()

            !url.startsWith("http://") && !url.startsWith("https://") -> Toast.makeText(
                this, "暂不支持这种下载链接", Toast.LENGTH_SHORT
            ).show()

            else -> {
                val name = URLUtil.guessFileName(url, contentDisposition, mimeType)
                try {
                    val req = DownloadManager.Request(Uri.parse(url)).apply {
                        setTitle(name)
                        setDescription("正在下载")
                        if (!mimeType.isNullOrBlank()) setMimeType(mimeType)
                        if (!userAgent.isNullOrBlank()) addRequestHeader("User-Agent", userAgent)
                        setNotificationVisibility(
                            DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED
                        )
                    }
                    val dm = getSystemService(android.content.Context.DOWNLOAD_SERVICE) as DownloadManager
                    dm.enqueue(req)
                    Toast.makeText(this, "开始下载：$name", Toast.LENGTH_SHORT).show()
                } catch (t: Throwable) {
                    Log.w(TAG, "enqueue download failed: $url", t)
                    Toast.makeText(this, "下载失败：${t.message ?: "未知错误"}", Toast.LENGTH_SHORT)
                        .show()
                }
            }
        }
    }

    private fun saveDataUrl(url: String, fallbackMime: String?) {
        try {
            val comma = url.indexOf(',')
            if (comma < 0) throw IllegalArgumentException("数据为空")
            val meta = url.substring(5, comma)
            val payload = url.substring(comma + 1)
            val base64 = meta.split(';').any { it.equals("base64", true) }
            val bytes = if (base64) {
                Base64.decode(payload, Base64.DEFAULT)
            } else {
                Uri.decode(payload).toByteArray()
            }
            val mime = meta.substringBefore(';').ifBlank {
                fallbackMime ?: "application/octet-stream"
            }
            val ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime) ?: "bin"
            val name = "download-${System.currentTimeMillis()}.$ext"
            val dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: filesDir
            val file = File(dir, name)
            file.writeBytes(bytes)
            Toast.makeText(this, "已保存到 ${file.absolutePath}", Toast.LENGTH_LONG).show()
        } catch (t: Throwable) {
            Log.w(TAG, "save data url failed", t)
            Toast.makeText(this, "下载失败：${t.message ?: "数据无效"}", Toast.LENGTH_SHORT).show()
        }
    }

    private fun hideCustomView() {
        val view = customView ?: return
        customView = null
        try {
            root.removeView(view)
        } catch (t: Throwable) {
            Log.w(TAG, "remove custom view failed", t)
        }
        window.clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN)
        customViewCallback?.onCustomViewHidden()
        customViewCallback = null
    }

    private fun showError(title: String, detail: String) {
        hideSplash()
        errText.text = "$title\n$detail"
        errBox.visibility = View.VISIBLE
        loading.visibility = View.GONE
    }

    // ---------------------------------------------------------------- 启动图

    private fun buildSplash(): LinearLayout {
        splashSub = TextView(this).apply {
            text = "正在启动…"
            setTextColor(Color.parseColor("#7F8B99"))
            textSize = 12.5f
            gravity = Gravity.CENTER
        }
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor(BG))
            addView(TextView(this@MainActivity).apply {
                text = "Potential"
                setTextColor(Color.parseColor("#E8ECF2"))
                textSize = 25f
                gravity = Gravity.CENTER
                letterSpacing = 0.04f
            })
            addView(splashSub, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply {
                topMargin = dp(8)
            })
        }
    }

    private fun showSplash(message: String) {
        if (!::splash.isInitialized) return
        splashSub.text = message
        splash.animate().cancel()
        splash.alpha = 1f
        splash.visibility = View.VISIBLE
    }

    private fun hideSplash() {
        if (!::splash.isInitialized || splash.visibility != View.VISIBLE) return
        splash.animate().alpha(0f).setDuration(180).withEndAction {
            splash.visibility = View.GONE
        }
    }

    /** NFR-2：冷启动到首屏可交互的耗时写进日志，真机验证时直接读。 */
    private fun logStartupOnce() {
        if (startupLogged) return
        startupLogged = true
        val ms = SystemClock.elapsedRealtime() - createAt
        Log.i(TAG, "startup ${ms}ms · ${PyRuntime.statusLine()}")
    }

    // ---------------------------------------------------------------- 恢复

    private fun restoreOrOpenDesk() {
        val saved = pending
        pending = null

        val jump = pendingExt
        pendingExt = null
        if (jump != null) {
            desk.loadUrl(deskUrl())
            openExt(jump)
            return
        }

        val ids = saved?.getStringArrayList(KEY_IDS)
        val paths = saved?.getStringArrayList(KEY_PATHS)

        if (ids.isNullOrEmpty() || paths == null) {
            desk.loadUrl(deskUrl())
            return
        }

        // 降级模式不恢复扩展页：旧内核渲染不了，恢复了也只会白屏
        if (liteMode) {
            desk.loadUrl(deskUrl())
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
        fun pickMount() {
            if (!deskPage) return
            runOnUiThread {
                try {
                    this@MainActivity.pickMount.launch(null)
                } catch (t: Throwable) {
                    Log.e(TAG, "launch mount picker failed", t)
                }
            }
        }

        @JavascriptInterface
        fun version(): String = PyRuntime.statusLine()

        /** T7.2：整进程重启，等价于「销毁解释器 → 重建 → 重载扩展」。 */
        @JavascriptInterface
        fun restartKernel() {
            if (!deskPage) return
            runOnUiThread {
                if (!isFinishing && !isDestroyed) restartRuntime()
            }
        }

        /** T7.3：清 WebView 缓存，完成后回调页面刷新体积。 */
        @JavascriptInterface
        fun clearWebCache() {
            if (!deskPage) return
            runOnUiThread {
                if (!isFinishing && !isDestroyed) clearWebCacheNow()
            }
        }

        /** 降级页用：把完整界面交给系统浏览器。 */
        @JavascriptInterface
        fun openBrowser() {
            if (!deskPage) return
            val port = PyRuntime.port
            if (port <= 0) return
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                openExternal(Uri.parse("http://127.0.0.1:$port/"))
            }
        }
    }

    // ---------------------------------------------------------------- 稳定性

    /**
     * Chaquopy 的 Python.start() 一个进程只能调一次，所以「重建解释器」
     * 只能落到重启进程：makeRestartActivityTask 起一个新的任务栈，
     * exit(0) 把当前进程连同 Python、全部 WebView 一起带走。
     */
    private fun restartRuntime() {
        if (restarting) return
        restarting = true
        showSplash("正在重启…")
        Handler(Looper.getMainLooper()).postDelayed({
            try {
                startActivity(Intent.makeRestartActivityTask(componentName))
            } catch (t: Throwable) {
                Log.e(TAG, "restart intent failed", t)
                restarting = false
                hideSplash()
                return@postDelayed
            }
            Runtime.getRuntime().exit(0)
        }, 350)
    }

    /** FR-9.8：HTTP / Code Cache / DOM Storage / IndexedDB / Cookie 全清。 */
    @Suppress("DEPRECATION")
    private fun clearWebCacheNow() {
        val dir = File(applicationInfo.dataDir, "app_webview")
        val before = dirSize(dir)

        // 扩展页各有一个 WebView，先销毁，否则它们会继续往缓存里写
        popToDesk()

        try {
            WebStorage.getInstance().deleteAllData()
        } catch (t: Throwable) {
            Log.w(TAG, "clear WebStorage failed", t)
        }
        try {
            val cm = CookieManager.getInstance()
            cm.removeAllCookies(null)
            cm.flush()
        } catch (t: Throwable) {
            Log.w(TAG, "clear cookies failed", t)
        }
        try {
            WebViewDatabase.getInstance(this).clearFormData()
        } catch (t: Throwable) {
            Log.w(TAG, "clear form data failed", t)
        }
        try {
            WebViewDatabase.getInstance(this).clearHttpAuthUsernamePassword()
        } catch (t: Throwable) {
            Log.w(TAG, "clear http auth failed", t)
        }
        try {
            desk.clearCache(true)
            desk.clearFormData()
            desk.clearHistory()
        } catch (t: Throwable) {
            Log.w(TAG, "clear desk cache failed", t)
        }

        // 目录删除是 best effort：WebView 的渲染进程可能还握着个别文件，
        // 所以第一手段永远是上面的官方 API，删目录只是把残留抹掉。
        dir.listFiles()?.forEach { deleteTree(it) }

        val after = dirSize(dir)
        val freed = (before - after).coerceAtLeast(0L)
        Log.i(TAG, "webview cache cleared: before=$before after=$after freed=$freed")
        Toast.makeText(
            this, "已清理 WebView 缓存，释放 ${fmtBytes(freed)}", Toast.LENGTH_SHORT
        ).show()

        if (PyRuntime.port > 0) desk.loadUrl(deskUrl())
        Handler(Looper.getMainLooper()).postDelayed({
            if (isFinishing || isDestroyed) return@postDelayed
            desk.evaluateJavascript(
                "window.__webCacheCleared && window.__webCacheCleared(" +
                    "{\"before\":$before,\"after\":$after,\"freed\":$freed})",
                null
            )
        }, 600)
    }

    private fun dirSize(f: File): Long {
        if (!f.exists()) return 0
        if (f.isFile) return f.length()
        var total = 0L
        f.listFiles()?.forEach { total += dirSize(it) }
        return total
    }

    private fun deleteTree(f: File) {
        if (f.isDirectory) f.listFiles()?.forEach { deleteTree(it) }
        if (!f.delete()) Log.w(TAG, "delete failed: ${f.absolutePath}")
    }

    private fun fmtBytes(n: Long): String {
        var v = n.toDouble()
        val units = arrayOf("B", "KB", "MB", "GB")
        var i = 0
        while (v >= 1024 && i < units.size - 1) {
            v /= 1024
            i++
        }
        return if (i == 0) "${v.toLong()} ${units[i]}"
        else String.format(Locale.US, "%.1f %s", v, units[i])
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

    // ---------------------------------------------------------------- 挂载卷授权

    private fun grantMount(uri: Uri) {
        thread(name = "grant-mount") {
            val json = try {
                val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or
                    Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                contentResolver.takePersistableUriPermission(uri, flags)

                val py = Python.getInstance()
                val suggested = MountBridge.suggestName(uri.toString())
                // add_json 返回 JSON 字符串；直接 toString() 会拿到 Python repr，
                // 拼进 evaluateJavascript 就是语法错误。
                py.getModule("shell.mount").callAttr("get")
                    .callAttr("add_json", suggested, uri.toString(), "ro")
                    .toString()
            } catch (t: Throwable) {
                Log.e(TAG, "grant mount failed", t)
                """{"ok":false,"error":${quote(t.message ?: t.javaClass.simpleName)}}"""
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                desk.evaluateJavascript(
                    "window.__mountResult && window.__mountResult($json)", null
                )
            }
        }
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
        if (customView != null) {
            hideCustomView()
            return
        }
        val top = stack.lastOrNull()
        if (top == null) {
            // 桌面在顶层：先让 JS 逐层回退（模态层 → 设置二级页 → 设置根 →
            // 编辑态）；都退完了才真正退出 APP。evaluateJavascript 是异步的，
            // 所以用回调结果决定是否退出。
            desk.evaluateJavascript("!!(window.__deskBack && window.__deskBack())") { r ->
                if (r.trim() != "true" && !isFinishing && !isDestroyed) {
                    runOnUiThread { super.onBackPressed() }
                }
            }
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
        if (customView != null) hideCustomView()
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

        /** 完整界面需要 Chromium 87（CSS inset）；低于它改走 /lite。 */
        private const val MIN_FULL_MAJOR = 87

        private const val KEY_IDS = "stack.ids"
        private const val KEY_PATHS = "stack.paths"
        private const val KEY_WV = "wv"

        /** 与 manifest 校验用的是同一套规则：小写字母开头，只含小写字母数字下划线连字符 */
        private val ID_OK = Regex("^[a-z0-9][a-z0-9_-]{0,62}$")

        /** 这些协议留在 WebView 内部处理，不交给系统。 */
        private val INTERNAL_SCHEMES = setOf(
            "file", "content", "javascript", "about", "data", "blob"
        )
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
