package dev.spectretv.android

import android.os.Looper
import android.view.View
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebView
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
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
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/** The app itself on a simulated Android. Its WebView only keeps what it was told, and has no messages of its own. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34], shadows = [Features::class, Messages::class], instrumentedPackages = ["androidx.webkit"])
class MainActivityTest {
    private val answers = ConcurrentHashMap(mapOf("/tv/ping" to "200 OK\n\nok"))
    private lateinit var app: ActivityController<MainActivity>
    private val web get() = shadowOf(app.get().findViewById<WebView>(R.id.web))
    private val panel get() = app.get().findViewById<View>(R.id.panel).visibility == View.VISIBLE

    private fun start(server: Door) {
        RuntimeEnvironment.getApplication().getSharedPreferences("MainActivity", 0).edit().putString("server", server.origin).commit()
        app = Robolectric.buildActivity(MainActivity::class.java).setup()
    }

    /** Lets up to a minute go by on the clock of the app, and a little on ours for the answers of the server. */
    private fun within(done: () -> Boolean) = (1..120).any {
        shadowOf(Looper.getMainLooper()).idleFor(500, TimeUnit.MILLISECONDS)
        done().also { if (!it) Thread.sleep(25) }
    }

    @Test fun `a server that comes back behind another app is opened on return only`() = Door(answers).use { server ->
        answers["/tv/ping"] = "503 Starting"
        start(server)
        assertTrue(within { panel })
        app.pause().stop()
        answers["/tv/ping"] = "200 OK\n\nok"
        within { false }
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
        within { false }
        assertSame(before, app.get())
        app.restart().resume()
        assertTrue(within { app.get() !== before && web.lastLoadedUrl == "${server.origin}/tv/" })
    }
}

@Implements(WebViewFeature::class)
internal object Features {
    @JvmStatic @Implementation fun isFeatureSupported(name: String) = true
}

@Implements(WebViewCompat::class)
internal object Messages {
    @JvmStatic @Implementation
    fun addWebMessageListener(view: WebView, name: String, from: Set<String>, listener: WebViewCompat.WebMessageListener) = Unit
}
