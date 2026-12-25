package dev.spectretv.android

import android.annotation.SuppressLint
import android.app.Activity
import android.content.pm.ApplicationInfo
import android.graphics.Bitmap
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextWatcher
import android.view.KeyEvent
import android.view.View
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.window.OnBackInvokedDispatcher
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.audio.AudioCapabilities
import androidx.media3.exoplayer.audio.AudioCapabilitiesReceiver
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject
import java.util.concurrent.Executors

/** The page of the server, the film under it, and the question asked at the first start. */
@OptIn(UnstableApi::class)
class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private val background = Executors.newSingleThreadExecutor()
    private lateinit var web: WebView
    private lateinit var film: Film
    private lateinit var panel: View
    private lateinit var address: EditText
    private lateinit var status: TextView
    private lateinit var connect: Button
    private lateinit var audio: AudioCapabilitiesReceiver
    private lateinit var output: AudioCapabilities
    @Volatile private var origin: String? = null    // The server whose page is open.
    private var page: JavaScriptReplyProxy? = null
    private var turn = 0                            // Only the latest attempt to connect may act.
    private var started = false
    private var later: (() -> Unit)? = null         // What waits until the app is in front again.

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        setContentView(R.layout.main)
        web = findViewById(R.id.web)
        panel = findViewById(R.id.panel)
        address = findViewById(R.id.address)
        status = findViewById(R.id.status)
        connect = findViewById(R.id.connect)
        film = Film(this, findViewById(R.id.film), { origin }) { if (panel.visibility != View.VISIBLE) say("film", it) }
        audio = AudioCapabilitiesReceiver(this, { now -> output = now; describe() }, SOUND, null)
        output = audio.register()
        prepareWeb()
        connect.setOnClickListener { submit() }
        address.setOnEditorActionListener { _, action, _ -> (action == EditorInfo.IME_ACTION_GO).also { if (it) submit() } }
        address.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence, start: Int, count: Int, after: Int) = Unit
            override fun onTextChanged(s: CharSequence, start: Int, before: Int, count: Int) = Unit
            override fun afterTextChanged(s: Editable) { if (address.hasFocus()) turn++ }
        })
        if (Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) { back() }
        }
        saved()?.let(::reach) ?: question(null)
    }

    private fun saved() = getPreferences(MODE_PRIVATE).getString("server", null)

    private fun prepareWeb() {
        WebView.setWebContentsDebuggingEnabled(applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0)
        web.setBackgroundColor(Color.TRANSPARENT)       // The film is behind it.
        with(web.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            useWideViewPort = true                      // The page is drawn 1920 points wide, see web/tv/home.js.
            loadWithOverviewMode = true
            allowFileAccess = false
            allowContentAccess = false
        }
        web.webChromeClient = object : WebChromeClient() {
            // WebView paints a grey picture on a <video> without a source, which is what covers the film here.
            private val nothing = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888)
            override fun getDefaultVideoPoster() = nothing
        }
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) =
                request.isForMainFrame && !Server.inside(origin, request.url.toString())

            /** The frames inside the page do not come by the function above. Without encryption only the server is reached. */
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest) =
                if (request.url.scheme == "http" && !Server.inside(origin, request.url.toString())) WebResourceResponse(null, null, null)
                else null

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) lost()
            }

            override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
                if (request.isForMainFrame) lost()
            }

            private fun lost() {
                page = null     // Nobody there to hear Back.
                saved()?.let(::missing)
            }

            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                // Android takes the memory of the page when it runs short: not the moment to load it behind another app.
                turn++
                if (started) recreate() else later = ::recreate
                return true
            }
        }
    }

    private fun submit() {
        // The keyboard would stay open over the answer.
        getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(address.windowToken, 0)
        val typed = Server.origin(address.text.toString())
        if (typed == null) return question(R.string.invalid)
        status.setText(R.string.connecting)
        reach(typed, 1)
    }

    /** A television just switched on finds its network a few seconds after its apps. */
    private fun reach(server: String, tries: Int = 3) {
        val mine = ++turn
        background.execute {
            val answer = Server.ask(server)
            main.post {
                if (mine != turn || isDestroyed) return@post
                if (!started) {
                    later = { reach(server) }       // The page would play its opening film behind another app.
                    return@post
                }
                when {
                    answer == Server.Answer.READY -> open(server)
                    answer == Server.Answer.EXPOSED -> question(R.string.exposed)
                    tries > 1 -> main.postDelayed({ if (mine == turn) reach(server, tries - 1) }, 1_000)
                    else -> missing(server)
                }
            }
        }
    }

    /** The server may only be starting: keep looking behind the message, until somebody edits the address. */
    private fun missing(server: String) {
        question(R.string.unreachable, server)
        val mine = ++turn
        main.postDelayed({ if (mine == turn) reach(server, 1) }, 10_000)
    }

    private fun open(server: String) {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return question(R.string.old_webview)
        getPreferences(MODE_PRIVATE).edit().putString("server", server).apply()
        if (origin != null) WebViewCompat.removeWebMessageListener(web, APP)
        origin = server
        page = null
        WebViewCompat.addWebMessageListener(web, APP, setOf(server)) { _, message, _, isMainFrame, reply ->
            if (isMainFrame) {
                page = reply
                if (message.type == WebMessageCompat.TYPE_STRING) Order.of(message.data)?.let(::heard)
            }
        }
        web.loadUrl("$server/tv/")
        showPage()
    }

    private fun showPage() {
        panel.visibility = View.GONE
        panel.background = null         // 8 MB, better spent on the film.
        web.visibility = View.VISIBLE
        web.onResume()
        web.requestFocus()
    }

    private fun question(message: Int?, server: String? = saved()) {
        web.visibility = View.INVISIBLE
        web.onPause()       // The page closes its film and saves the place, as when somebody leaves the app.
        if (panel.visibility != View.VISIBLE) {
            panel.visibility = View.VISIBLE
            panel.setBackgroundResource(R.drawable.splash)
            address.setText(server.orEmpty())
            (if (server == null) address else connect).requestFocus()
        }
        film.stop()
        if (message == null) status.text = "" else status.setText(message)
    }

    private fun heard(said: Order) {
        when {
            said.what == "hello" -> describe()
            panel.visibility == View.VISIBLE -> Unit    // Somebody is choosing a server: the page behind has no say.
            said.what == "exit" -> finish()
            said.what == "server" -> { turn++; question(null) }
            else -> film.obey(said)
        }
    }

    private fun describe() {
        val now = output
        val display = web.display
        background.execute {
            val found = Abilities.of(display, now)
            main.post { if (!isDestroyed) say("abilities", found) }
        }
    }

    private fun say(what: String, value: JSONObject) {
        page?.postMessage(JSONObject().put(what, value).toString())
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val code = KEYS[event.keyCode]
        if (code == null || panel.visibility == View.VISIBLE) return super.dispatchKeyEvent(event)
        if (event.action == KeyEvent.ACTION_DOWN) say("key", JSONObject().put("code", code).put("repeat", event.repeatCount > 0))
        return true
    }

    @SuppressLint("GestureBackNavigation")      // Only for Android 12 and before, see onCreate.
    @Deprecated("Android 13 and later use the callback of onCreate")
    override fun onBackPressed() = back()

    private fun back() {
        when {
            panel.visibility == View.VISIBLE && page != null -> { turn++; showPage() }
            panel.visibility != View.VISIBLE && page != null -> say("key", JSONObject().put("code", 461).put("repeat", false))
            else -> finish()
        }
    }

    override fun onStart() {
        super.onStart()
        started = true
        if (panel.visibility != View.VISIBLE) web.onResume()
        later?.let { later = null; it() }
    }

    // The page then closes the film and saves the place.
    override fun onStop() {
        started = false
        film.pause()
        web.onPause()
        super.onStop()
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        audio.unregister()
        background.shutdown()
        film.release()
        web.destroy()
        super.onDestroy()
    }

    private companion object {
        const val APP = "spectreAndroidApp"

        /** Keys the page knows under the codes of an LG remote. Arrows, OK and digits reach it by themselves. */
        val KEYS = mapOf(
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE to 179, KeyEvent.KEYCODE_MEDIA_PLAY to 415, KeyEvent.KEYCODE_MEDIA_PAUSE to 19,
            KeyEvent.KEYCODE_MEDIA_STOP to 413, KeyEvent.KEYCODE_MEDIA_REWIND to 412, KeyEvent.KEYCODE_MEDIA_FAST_FORWARD to 417,
            KeyEvent.KEYCODE_CHANNEL_UP to 427, KeyEvent.KEYCODE_CHANNEL_DOWN to 428,
            KeyEvent.KEYCODE_CAPTIONS to 460, KeyEvent.KEYCODE_MEDIA_AUDIO_TRACK to 460, KeyEvent.KEYCODE_INFO to 457,
        )
    }
}
