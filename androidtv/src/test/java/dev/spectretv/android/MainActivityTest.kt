package dev.spectretv.android

import android.graphics.Color
import android.graphics.Rect
import android.graphics.SurfaceTexture
import android.media.MediaCodecInfo.CodecProfileLevel
import android.media.MediaFormat
import android.net.Uri
import android.os.Looper
import android.view.Surface
import android.view.SurfaceView
import android.view.View
import android.view.inputmethod.InputMethodManager
import android.webkit.CookieManager
import android.webkit.Refused
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import androidx.media3.exoplayer.mediacodec.MediaCodecUtil
import androidx.webkit.JavaScriptExecutionException
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import androidx.webkit.WebViewOutcomeReceiver
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Implements
import org.robolectric.shadows.MediaCodecInfoBuilder
import org.robolectric.shadows.ShadowMediaCodec
import org.robolectric.shadows.ShadowMediaCodecList
import org.robolectric.shadows.ShadowSurfaceView
import org.robolectric.shadows.ShadowWebView
import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/** The app itself on a simulated Android. Its WebView only keeps what it was told, and the tests speak for the page. Its
    player is the real one, with decoders that give back silence and black. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], qualifiers = "w960dp-h540dp-television-xhdpi", instrumentedPackages = ["androidx.webkit"],
    shadows = [Features::class, Messages::class, Page::class, Screen::class])
class MainActivityTest {
    // Four seconds of black, 96 by 40, with a French voice and an English one, both silent.
    private val film = javaClass.getResource("/film.mp4")!!.readText(Charsets.ISO_8859_1)
    private val answers = ConcurrentHashMap(mapOf("/tv/ping" to "200 OK\n\nok", "/film" to "200 OK\n\n$film"))
    private lateinit var app: ActivityController<MainActivity>
    private val web get() = shadowOf(app.get().findViewById<WebView>(R.id.web)) as Page
    private val surface get() = app.get().findViewById<SurfaceView>(R.id.film)
    private val panel get() = app.get().findViewById<View>(R.id.panel).visibility == View.VISIBLE

    private fun start(server: Door) {
        RuntimeEnvironment.getApplication().getSharedPreferences("MainActivity", 0).edit().putString("server", server.origin).commit()
        app = Robolectric.buildActivity(MainActivity::class.java).setup()
    }

    private fun pass(times: Int, step: Long, done: () -> Boolean = { false }) = (1..times).any {
        shadowOf(Looper.getMainLooper()).idleFor(step, TimeUnit.MILLISECONDS)
        done().also { if (!it) Thread.sleep(25) }
    }

    /** Lets a minute go by on the clock of the app, and a little on ours for the answers of the server. */
    private fun minute() = pass(120, 500)

    /** Waits up to a minute on the clock of the app. A busy computer gets half a minute more, on both clocks. */
    private fun within(done: () -> Boolean) = pass(120, 500, done) || pass(1_200, 25, done)

    /** The page is there and has said its first word. */
    private fun open(server: Door) {
        start(server)
        assertTrue(within { web.lastLoadedUrl != null })
        web.say("""{"do":"hello"}""")
        assertTrue(within { web.heard("abilities") != null })
    }

    /** A decoder of the device, for pictures up to [width] by [height] or for sound. */
    private fun decoder(name: String, mime: String, profile: Int, level: Int, width: Int = 0, height: Int = 0) {
        val format = if (width > 0) MediaFormat.createVideoFormat(mime, width, height) else MediaFormat.createAudioFormat(mime, 48_000, 2)
        val able = MediaCodecInfoBuilder.CodecCapabilitiesBuilder.newBuilder().setMediaFormat(format)
            .setProfileLevels(arrayOf(CodecProfileLevel().also { it.profile = profile; it.level = level }))
        if (width > 0) able.setColorFormats(intArrayOf(1))
        ShadowMediaCodecList.addCodec(
            MediaCodecInfoBuilder.newBuilder().setName(name).setIsHardwareAccelerated(true).setCapabilities(able.build()).build())
        ShadowMediaCodec.addDecoder(name, ShadowMediaCodec.CodecConfig(8192, 8192) { _, out -> out.put(ByteArray(2048)) })
        MediaCodecUtil.clearDecoderInfoCache()
    }

    private fun decoders() {
        decoder("picture", "video/avc", CodecProfileLevel.AVCProfileHigh, CodecProfileLevel.AVCLevel51, 1920, 1080)
        decoder("sound", "audio/mp4a-latm", CodecProfileLevel.AACObjectLC, 0)
    }

    @Suppress("DEPRECATION") private fun back() = app.get().onBackPressed()

    private fun request(url: String, main: Boolean = false) = object : WebResourceRequest {
        override fun getUrl(): Uri = Uri.parse(url)
        override fun isForMainFrame() = main
        override fun isRedirect() = false
        override fun hasGesture() = false
        override fun getMethod() = "GET"
        override fun getRequestHeaders() = emptyMap<String, String>()
    }

    @Test fun `a server that comes back behind another app is opened on return only`() = Door(answers).use { server ->
        answers["/tv/ping"] = "503 Starting"
        start(server)
        assertTrue(within { panel })
        app.pause().stop()
        answers["/tv/ping"] = "200 OK\n\nok"
        minute()
        assertNull(web.lastLoadedUrl)
        app.restart().resume()
        assertTrue(within { web.lastLoadedUrl == "${server.origin}/tv/" && !panel })
    }

    @Test fun `a page whose memory Android took behind another app is loaded again on return only`() = Door(answers).use { server ->
        start(server)
        assertTrue(within { web.lastLoadedUrl != null })
        val before = app.get()
        app.pause().stop()
        web.webViewClient.onRenderProcessGone(before.findViewById(R.id.web), object : RenderProcessGoneDetail() {
            override fun didCrash() = false
            override fun rendererPriorityAtExit() = 0
        })
        minute()
        assertSame(before, app.get())
        app.restart().resume()
        assertTrue(within { app.get() !== before && web.lastLoadedUrl == "${server.origin}/tv/" })
    }

    @Test fun `the film, its pieces and its keys come from the server only`() = Door(emptyMap()).use { other ->
        answers["/away"] = "302 Found\r\nLocation: ${other.origin}/film"
        answers["/pieces.m3u8"] = "200 OK\n\n#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n${other.origin}/piece.ts\n#EXT-X-ENDLIST\n"
        answers["/key.m3u8"] = "200 OK\n\n#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-KEY:METHOD=AES-128,URI=\"${other.origin}/key\"\n" +
            "#EXTINF:4,\n/piece.ts\n#EXT-X-ENDLIST\n"
        Door(answers).use { server ->
            CookieManager.getInstance().setCookie(server.origin, "s=1")
            open(server)
            for ((n, path) in listOf("/away", "/pieces.m3u8", "/key.m3u8").withIndex()) {
                web.say("""{"do":"load","n":$n,"url":"${server.origin}$path","at":0}""")
                assertTrue(path, within { web.film?.run { getInt("n") == n && getInt("error") > 0 } == true })
                assertTrue(path, "$path [Cookie: s=1]" in server.heard)
                assertEquals(path, emptyList<String>(), other.heard)
            }
        }
    }

    @Test fun `another voice stays chosen`() = Door(answers).use { server ->
        decoders()
        open(server)
        web.say("""{"do":"load","n":1,"url":"${server.origin}/film","at":0,"track":0}""")
        assertTrue(within { web.film?.run { getBoolean("ready") && getInt("track") == 0 } == true })
        web.say("""{"do":"track","n":2,"track":1}""")
        assertTrue(within { web.film?.getInt("track") == 1 })
        minute()
        assertEquals(1, web.film?.getInt("track"))
        assertEquals(0, web.film?.getInt("error"))
    }

    @Test fun `the picture follows the resolution of the television`() = Door(answers).use { server ->
        decoders()
        open(server)
        web.say("""{"do":"load","n":1,"url":"${server.origin}/film","at":0}""")
        assertTrue(within { surface.width == 1920 && surface.height == 800 })
        app.get().window.setLayout(1280, 720)
        assertTrue(within { surface.width == 1280 && surface.height == 533 })
    }

    @Test fun `every decoder is asked what it can do`() = Door(answers).use { server ->
        decoder("small", "video/hevc", CodecProfileLevel.HEVCProfileMain, CodecProfileLevel.HEVCMainTierLevel41, 1920, 1080)
        decoder("large", "video/hevc", CodecProfileLevel.HEVCProfileMain10, CodecProfileLevel.HEVCMainTierLevel51, 3840, 2160)
        open(server)
        val video = web.heard("abilities")!!.getJSONObject("video")
        assertEquals(mapOf("hevc" to 3840, "hevc10" to 3840), video.keys().asSequence().associateWith(video::getInt))
    }

    @Test fun `nothing covers the film`() = Door(answers).use { server ->
        open(server)
        assertEquals(Color.TRANSPARENT, web.webChromeClient.defaultVideoPoster?.getPixel(0, 0))
    }

    @Test fun `the keyboard closes when the address is sent, and the button shows its focus`() = Door(answers).use { server ->
        open(server)
        web.say("""{"do":"server"}""")
        val address = app.get().findViewById<EditText>(R.id.address)
        val connect = app.get().findViewById<Button>(R.id.connect)
        val keyboard = app.get().getSystemService(InputMethodManager::class.java)
        keyboard.showSoftInput(address, 0)
        assertTrue(shadowOf(keyboard).isSoftInputVisible)
        connect.performClick()
        assertFalse(shadowOf(keyboard).isSoftInputVisible)
        val colors = connect.backgroundTintList
        assertNotEquals(colors?.defaultColor, colors?.getColorForState(intArrayOf(android.R.attr.state_focused), 0))
    }

    @Test fun `behind the address panel the page waits and has no say`() = Door(answers).use { server ->
        decoders()
        open(server)
        web.say("""{"do":"load","n":1,"url":"${server.origin}/film","at":0}""")
        assertTrue(within { web.film?.getBoolean("ready") == true })
        web.told.clear()
        web.say("""{"do":"server"}""")
        assertTrue(panel)
        assertFalse(web.runs)
        web.say("""{"do":"load","n":2,"url":"${server.origin}/film","at":0}""")
        web.say("""{"do":"exit"}""")
        app.pause().stop().restart().resume()
        minute()
        assertFalse(app.get().isFinishing)
        assertFalse(web.runs)
        assertEquals(View.GONE, surface.visibility)
        assertNull(web.film)
        back()
        assertFalse(panel)
        assertTrue(web.runs)
        assertNull("8 MB beside the film", app.get().findViewById<View>(R.id.panel).background)
    }

    @Test fun `an error in place of the page brings the address back, and Back leaves`() = Door(answers).use { server ->
        for ((what, error) in mapOf<String, WebViewClient.(WebView, WebResourceRequest) -> Unit>(
            "refused" to { view, asked -> onReceivedError(view, asked, Refused()) },
            "answered 502" to { view, asked -> onReceivedHttpError(view, asked, WebResourceResponse(null, null, null)) },
        )) {
            open(server)
            val view = app.get().findViewById<WebView>(R.id.web)
            web.webViewClient.error(view, request("${server.origin}/tv/missing.png"))
            assertFalse(what, panel)
            web.webViewClient.error(view, request("${server.origin}/tv/", main = true))
            assertTrue(what, panel)
            back()
            assertTrue(what, app.get().isFinishing)
            app.close()
        }
    }

    @Test fun `a message that is not text is ignored`() = Door(answers).use { server ->
        open(server)
        web.told.clear()
        web.say(WebMessageCompat(byteArrayOf(1)))
        web.say("""{"do":"hello"}""")
        assertTrue(within { web.heard("abilities") != null })
    }

    @Test fun `without encryption a frame of the page reaches the server only`() = Door(answers).use { server ->
        open(server)
        val view = app.get().findViewById<WebView>(R.id.web)
        fun refused(url: String) = web.webViewClient.shouldInterceptRequest(view, request(url)) != null
        assertTrue(refused("http://media.example.org/"))
        assertFalse(refused("${server.origin}/tv/film"))
        assertFalse(refused("https://media.example.org/"))
    }

    @Test fun `a closed app says nothing more to its page`() = Door(answers).use { server ->
        open(server)
        web.say("""{"do":"server"}""")
        ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { silent ->
            // The abilities wait behind this server, which does not answer before the app is closed.
            app.get().findViewById<EditText>(R.id.address).setText("127.0.0.1:${silent.localPort}")
            app.get().findViewById<Button>(R.id.connect).performClick()
            web.told.clear()
            web.say("""{"do":"hello"}""")
            app.pause().stop().destroy()
        }
        minute()
        assertEquals(emptyList<JSONObject>(), web.told)
    }
}

@Implements(WebViewFeature::class)
internal object Features {
    @JvmStatic @Implementation fun isFeatureSupported(name: String) = true
}

@Implements(WebViewCompat::class)
internal object Messages {
    @JvmStatic @Implementation
    fun addWebMessageListener(view: WebView, name: String, from: Set<String>, listener: WebViewCompat.WebMessageListener) {
        (shadowOf(view) as Page).listener = listener
    }
}

/** Speaks to the app like the page, keeps what the app told it, and knows whether it runs. */
@Implements(WebView::class)
internal class Page : ShadowWebView() {
    lateinit var listener: WebViewCompat.WebMessageListener
    val told = mutableListOf<JSONObject>()
    var runs = true
    val film get() = heard("film")
    private val app = object : JavaScriptReplyProxy() {
        override fun postMessage(message: String) { told += JSONObject(message) }
        override fun postMessage(message: ByteArray) = Unit
        override fun executeJavaScript(script: String, answer: WebViewOutcomeReceiver<String, JavaScriptExecutionException>?) = Unit
    }

    fun heard(what: String): JSONObject? = told.lastOrNull { it.has(what) }?.getJSONObject(what)
    fun say(message: String) = say(WebMessageCompat(message))
    fun say(message: WebMessageCompat) = listener.onPostMessage(realView as WebView, message, Uri.EMPTY, true, app)
    @Implementation override fun onPause() { runs = false }
    @Implementation override fun onResume() { runs = true }
}

/** The one of Robolectric has nothing to draw on, and without it the player never knows the size of the picture. */
@Implements(SurfaceView::class)
internal class Screen : ShadowSurfaceView() {
    private val holder = object : FakeSurfaceHolder() {
        private val canvas = Surface(SurfaceTexture(0))
        override fun getSurface() = canvas
        override fun getSurfaceFrame() = Rect()
    }
    @Implementation override fun getHolder() = holder
}
