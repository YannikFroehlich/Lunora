package de.yfserver.lunora

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.ContentValues
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.MediaStore
import android.util.Base64
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.webkit.CookieManager
import android.webkit.GeolocationPermissions
import android.webkit.PermissionRequest
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import android.window.OnBackInvokedDispatcher
import androidx.webkit.ScriptHandler
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject
import java.io.IOException
import java.security.MessageDigest
import java.security.SecureRandom
import kotlin.concurrent.thread
import kotlin.math.ceil

/** Shows the Lunora website. Everything native is in here only because the page can't do it itself. */
class MainActivity : Activity() {
    private lateinit var root: FrameLayout
    private lateinit var web: WebView
    private val base = Uri.parse(BuildConfig.BASE_URL)
    private var fileChooser: ValueCallback<Array<Uri>>? = null
    /** Runs once the user has answered Android's permission dialog. */
    private var afterPermission: (() -> Unit)? = null
    /** Tells each new page the status bar's height (in CSS pixels), see [tellTopInset]. */
    private var insetScript: ScriptHandler? = null
    private var topInset = -1

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        window.setDecorFitsSystemWindows(false)
        web = WebView(this).apply {
            setBackgroundColor(Color.TRANSPARENT)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = false
            settings.allowContentAccess = false
            isVerticalScrollBarEnabled = false
            webViewClient = Client()
            webChromeClient = Chrome()
            setDownloadListener { url, userAgent, disposition, type, _ -> download(url, userAgent, disposition, type) }
        }
        listenToPage()
        root = FrameLayout(this).apply { addView(web) }
        // The page runs behind the see-through status bar and keeps its own content below it. It stays clear of the
        // other system bars and the keyboard; the strip behind those has the page's color.
        root.setOnApplyWindowInsetsListener { view, insets ->
            val bars = insets.getInsets(BARS or WindowInsets.Type.ime())
            view.setPadding(bars.left, if (tellTopInset(bars.top)) 0 else bars.top, bars.right, bars.bottom)
            WindowInsets.CONSUMED
        }
        // Known before the first page loads, so nothing jumps
        tellTopInset(windowManager.currentWindowMetrics.windowInsets.getInsets(BARS).top)
        setContentView(root)
        applyTheme(resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK == Configuration.UI_MODE_NIGHT_YES)
        if (Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) { back() }
        }
        // Restored after a light/dark switch or when Android had closed the app; the intent is then an old one.
        if (state == null || web.restoreState(state) == null) open(intent)
    }

    override fun onSaveInstanceState(state: Bundle) {
        super.onSaveInstanceState(state)
        web.saveState(state)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        // A tap on the app icon only brings the app back to where it was
        if (intent.action != Intent.ACTION_MAIN) open(intent)
    }

    override fun onStop() {
        super.onStop()
        CookieManager.getInstance().flush()
        // What was just changed in the app belongs in the widgets; also notices signing in and out
        if (Widgets.placed(this)) Sync.schedule(this)
    }

    override fun onDestroy() {
        web.destroy()
        super.onDestroy()
    }

    private fun open(intent: Intent) {
        val data = intent.data
        when {
            data?.scheme == "lunora" -> finishSignIn(data.getQueryParameter("code").orEmpty())
            intent.action == Intent.ACTION_SEND -> web.loadUrl(shareUrl(intent))
            data != null && isLunora(data) -> web.loadUrl(data.toString())
            else -> web.loadUrl("$base/home/")
        }
    }

    /** /share/ reads what was shared from the fragment, as from the installed web app's service worker. */
    private fun shareUrl(intent: Intent): String {
        val fields = listOf("title" to Intent.EXTRA_SUBJECT, "text" to Intent.EXTRA_TEXT)
            .mapNotNull { (name, extra) -> intent.getCharSequenceExtra(extra)?.let { "$name=${Uri.encode(it.toString())}" } }
        // A new address each time: with only the fragment changed, an open share page wouldn't load again
        return "$base/share/?n=${System.currentTimeMillis()}#${fields.joinToString("&")}"
    }

    private fun isLunora(url: Uri) = url.scheme == base.scheme && url.authority == base.authority

    /**
     * Cloudflare Access guards the dev instance. Its sign-in has to stay in here: it ends with a cookie for Lunora's
     * address, which the page needs and the widgets send along (see [Http]).
     */
    private fun isAccessSignIn(url: Uri) =
        BuildConfig.BUILD_TYPE == "dev" && url.scheme == "https" && url.host.orEmpty().endsWith(".cloudflareaccess.com")

    // --- Sign-in through the browser (app/views/app_views.py): Google and passkeys don't work in a WebView ---

    private fun startSignIn() {
        val flags = Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP
        val verifier = Base64.encodeToString(ByteArray(32).also { SecureRandom().nextBytes(it) }, flags)
        val challenge = Base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray()), flags)
        getPreferences(MODE_PRIVATE).edit().putString("verifier", verifier).apply()
        val url = Uri.parse("$base/app/connect/?challenge=$challenge&package=$packageName")
        // This extra makes the browser open it as a tab on top of the app
        val tab = Bundle().apply { putBinder("android.support.customtabs.extra.SESSION", null) }
        launch(Intent(Intent.ACTION_VIEW, url).putExtras(tab))
    }

    private fun finishSignIn(code: String) {
        val prefs = getPreferences(MODE_PRIVATE)
        // Without a sign-in started here the code isn't ours: someone else's link must not sign us in
        val verifier = prefs.getString("verifier", null)
        prefs.edit().remove("verifier").apply()
        thread {
            val ok = verifier != null && try {
                val body = "code=${Uri.encode(code)}&verifier=$verifier"
                Http.request(this, "/app/login/", body, "application/x-www-form-urlencoded").status == 200
            } catch (e: IOException) {
                false
            }
            runOnUiThread {
                if (isDestroyed) return@runOnUiThread
                if (!ok) toast("Die Anmeldung hat nicht geklappt. Bitte versuche es erneut.")
                web.clearHistory()
                web.loadUrl("$base/home/")
            }
        }
    }

    // --- Messages from the page ---

    private fun listenToPage() {
        val origins = setOf(BuildConfig.BASE_URL)
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) ||
            !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)
        ) return
        WebViewCompat.addWebMessageListener(web, "LunoraApp", origins) { _, message, _, isMainFrame, _ ->
            val data = JSONObject(message.data ?: return@addWebMessageListener)
            if (isMainFrame) when (data.getString("type")) {
                "theme" -> applyTheme(data.getBoolean("dark"))
                "file" -> saveFile(data.getString("name"), data.getString("mime"), data.getString("base64"))
            }
        }
        WebViewCompat.addDocumentStartJavaScript(web, PAGE_SCRIPT, origins)
    }

    /**
     * Sets --app-inset-top (base.css) on the open page and on every page to come, because a WebView doesn't reliably
     * fill in env(safe-area-inset-top) for the status bar. False if this WebView can't be told, then the page has to
     * start below the status bar.
     */
    private fun tellTopInset(pixels: Int): Boolean {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) return false
        val inset = ceil(pixels / resources.displayMetrics.density).toInt()
        if (inset == topInset) return true
        topInset = inset
        val script = INSET_SCRIPT.replace("INSET", "${inset}px")
        insetScript?.remove()
        insetScript = WebViewCompat.addDocumentStartJavaScript(web, script, setOf(BuildConfig.BASE_URL))
        web.evaluateJavascript(script, null)
        return true
    }

    private fun applyTheme(dark: Boolean) {
        // Also in the theme; set here too, as in YFAppstore, so no vendor theme can win
        @Suppress("DEPRECATION")
        window.statusBarColor = Color.TRANSPARENT
        @Suppress("DEPRECATION")
        window.navigationBarColor = Color.TRANSPARENT
        root.setBackgroundColor(if (dark) 0xFF0A0A0B.toInt() else 0xFFFAFAF9.toInt())
        val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
        window.insetsController?.setSystemBarsAppearance(if (dark) 0 else light, light)
    }

    // --- Downloads ---

    private fun download(url: String, userAgent: String, disposition: String?, type: String?) {
        if (!isLunora(Uri.parse(url))) return // blob: files come through PAGE_SCRIPT
        val name = fileName(url, disposition, type)
        val request = DownloadManager.Request(Uri.parse(url))
            .addRequestHeader("Cookie", CookieManager.getInstance().getCookie(url).orEmpty())
            .addRequestHeader("User-Agent", userAgent)
            .setMimeType(type)
            .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name)
        getSystemService(DownloadManager::class.java).enqueue(request)
        toast("$name wird heruntergeladen.")
    }

    /** guessFileName alone knows neither names with an umlaut (filename*=) nor those of files meant for the browser. */
    private fun fileName(url: String, disposition: String?, type: String?): String {
        val encoded = disposition?.substringAfter("filename*=utf-8''", "").orEmpty()
        return Uri.decode(encoded).substringAfterLast('/').ifEmpty {
            URLUtil.guessFileName(url, disposition?.replaceFirst("inline", "attachment"), type)
        }
    }

    private fun saveFile(name: String, mime: String, base64: String) = thread {
        val saved = runCatching {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, name)
                put(MediaStore.Downloads.MIME_TYPE, mime.ifEmpty { "application/octet-stream" })
            }
            val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)!!
            contentResolver.openOutputStream(uri)!!.use { it.write(Base64.decode(base64, Base64.DEFAULT)) }
        }.isSuccess
        runOnUiThread { toast(if (saved) "$name liegt unter Downloads." else "$name konnte nicht gespeichert werden.") }
    }

    // --- Small helpers ---

    private fun toast(text: String) = Toast.makeText(this, text, Toast.LENGTH_LONG).show()

    private fun launch(intent: Intent) {
        try {
            startActivity(intent)
        } catch (e: ActivityNotFoundException) {
            toast("Dafür ist keine App installiert.")
        }
    }

    @SuppressLint("GestureBackNavigation") // newer versions use the callback registered in onCreate
    @Deprecated("Android 12")
    override fun onBackPressed() = back()

    /** Closes an open dialog of the page first, then goes back, then leaves the app. */
    private fun back() = web.evaluateJavascript(CLOSE_DIALOG) { closed ->
        if (closed != "true") if (web.canGoBack()) web.goBack() else finish()
    }

    private fun granted(permission: String) = checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    private fun withPermissions(permissions: List<String>, then: () -> Unit) {
        val missing = permissions.filterNot(::granted)
        if (missing.isEmpty()) return then()
        afterPermission = then
        requestPermissions(missing.toTypedArray(), 1)
    }

    override fun onRequestPermissionsResult(request: Int, permissions: Array<String>, results: IntArray) {
        afterPermission?.invoke()
        afterPermission = null
    }

    @Deprecated("Fine without AndroidX activity")
    override fun onActivityResult(request: Int, result: Int, data: Intent?) {
        val clip = data?.clipData
        val files = when {
            result != RESULT_OK -> null
            clip != null -> Array(clip.itemCount) { clip.getItemAt(it).uri }
            else -> data?.data?.let { arrayOf(it) }
        }
        fileChooser?.onReceiveValue(files)
        fileChooser = null
    }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url
            if (isLunora(url)) {
                if (url.path?.startsWith("/login/sso/") != true) return false
                startSignIn()
                return true
            }
            if (isAccessSignIn(url)) return false
            // Only links that belong to other apps; intent: and the like could start anything
            if (request.isForMainFrame && url.scheme in setOf("https", "http", "mailto", "tel", "geo")) {
                launch(Intent(Intent.ACTION_VIEW, url))
            }
            return true
        }

        // Offline the page's service worker answers; this is the first start without a connection
        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (!request.isForMainFrame || isFinishing) return
            view.loadUrl("about:blank")
            AlertDialog.Builder(this@MainActivity)
                .setMessage("Lunora ist gerade nicht erreichbar. Prüfe deine Internetverbindung.")
                .setPositiveButton("Erneut versuchen") { _, _ -> view.loadUrl(request.url.toString()) }
                .setNegativeButton("Schließen") { _, _ -> finish() }
                .setCancelable(false)
                .show()
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
            fileChooser?.onReceiveValue(null)
            fileChooser = callback
            val multiple = params.mode == FileChooserParams.MODE_OPEN_MULTIPLE
            val types = params.acceptTypes.flatMap { it.split(",") }.map { it.trim() }.filter { "/" in it }
            val pick = Intent(Intent.ACTION_GET_CONTENT)
                .addCategory(Intent.CATEGORY_OPENABLE)
                .setType(types.singleOrNull() ?: "*/*")
                .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple)
            // Some fields also list file endings, which Android can't filter by: then show everything
            if (types.size > 1 && params.acceptTypes.none { it.trim().startsWith(".") }) {
                pick.putExtra(Intent.EXTRA_MIME_TYPES, types.toTypedArray())
            }
            @Suppress("DEPRECATION")
            startActivityForResult(pick, 2)
            return true
        }

        override fun onPermissionRequest(request: PermissionRequest) {
            if (!isLunora(request.origin)) return request.deny()
            val wanted = mapOf(
                PermissionRequest.RESOURCE_VIDEO_CAPTURE to Manifest.permission.CAMERA,
                PermissionRequest.RESOURCE_AUDIO_CAPTURE to Manifest.permission.RECORD_AUDIO,
            ).filterKeys { it in request.resources }
            withPermissions(wanted.values.toList()) {
                val allowed = wanted.filterValues(::granted).keys
                if (allowed.isEmpty()) request.deny() else request.grant(allowed.toTypedArray())
            }
        }

        override fun onGeolocationPermissionsShowPrompt(origin: String, callback: GeolocationPermissions.Callback) {
            val location = Manifest.permission.ACCESS_COARSE_LOCATION
            if (!isLunora(Uri.parse(origin.trimEnd('/')))) return callback.invoke(origin, false, false)
            withPermissions(listOf(location)) { callback.invoke(origin, granted(location), false) }
        }
    }

    private companion object {
        val BARS = WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()

        const val INSET_SCRIPT = """
(() => {
  if (window !== window.top) return;
  const set = () => document.documentElement?.style.setProperty("--app-inset-top", "INSET");
  set();
  document.addEventListener("DOMContentLoaded", set);
})();
"""

        const val CLOSE_DIALOG =
            "(() => { const d = [...document.querySelectorAll('dialog:modal')].pop(); if (!d) return false;" +
                " d.requestClose ? d.requestClose() : d.close(); return true; })()"

        /**
         * Tells the app the page's theme (it can differ from the system's), and hands over files the page
         * makes itself (whiteboard and UML exports): a WebView can't download blob: addresses.
         */
        const val PAGE_SCRIPT = """
(() => {
  if (window !== window.top) return;
  const send = (message) => LunoraApp.postMessage(JSON.stringify(message));
  const root = document.documentElement;
  const tellTheme = () => {
    const theme = document.documentElement.dataset.theme;
    send({ type: "theme", dark: theme ? theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches });
  };
  if (root) new MutationObserver(tellTheme).observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  document.addEventListener("DOMContentLoaded", tellTheme);
  window.addEventListener("pageshow", tellTheme);

  const blobs = new Map();
  const create = URL.createObjectURL;
  const revoke = URL.revokeObjectURL;
  URL.createObjectURL = (object) => {
    const url = create.call(URL, object);
    if (object instanceof Blob) blobs.set(url, object);
    return url;
  };
  URL.revokeObjectURL = (url) => {
    blobs.delete(url);
    revoke.call(URL, url);
  };
  const save = (link) => {
    const blob = link.hasAttribute("download") && blobs.get(link.href);
    if (!blob) return false;
    const reader = new FileReader();
    reader.onload = () =>
      send({ type: "file", name: link.download || "lunora", mime: blob.type, base64: reader.result.split(",")[1] || "" });
    reader.readAsDataURL(blob);
    return true;
  };
  const click = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    if (!save(this)) click.call(this);
  };
  document.addEventListener("click", (event) => {
    const link = event.target.closest?.("a[download]");
    if (link && save(link)) event.preventDefault();
  });
})();
"""
    }
}
