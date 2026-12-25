package dev.spectretv.android

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.SurfaceView
import android.view.View
import android.widget.FrameLayout
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.Tracks
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

internal fun sounds(tracks: Tracks) = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }

/** ExoPlayer plays on without the picture or the voice it cannot decode. The server can convert them instead. */
@OptIn(UnstableApi::class)
internal fun lacking(tracks: Tracks, wanted: Int): Boolean {
    val sounds = sounds(tracks)
    val voice = sounds.getOrNull(wanted)
    return !tracks.isTypeSelected(C.TRACK_TYPE_VIDEO) ||
        if (voice != null) !voice.isSupported else sounds.isNotEmpty() && !tracks.isTypeSelected(C.TRACK_TYPE_AUDIO)
}

/** The size of the picture inside the screen, or null while one of them is unknown. */
@OptIn(UnstableApi::class)
internal fun fit(size: VideoSize, width: Int, height: Int): Pair<Int, Int>? {
    if (size.width <= 0 || size.height <= 0 || size.pixelWidthHeightRatio <= 0 || width <= 0 || height <= 0) return null
    val shape = size.width * size.pixelWidthHeightRatio / size.height
    return if (shape * height > width) width to (width / shape).roundToInt() else (height * shape).roundToInt() to height
}

/** Plays what the page asks for, under the page. Every order carries a number, and every report names the last one
    obeyed: web/tv/android.js ignores the reports that left before its latest order. */
@OptIn(UnstableApi::class)
internal class Film(
    context: Context, private val surface: SurfaceView, private val origin: () -> String?, private val tell: (JSONObject) -> Unit,
) : Player.Listener {
    private val player = ExoPlayer.Builder(context)
        .setMediaSourceFactory(DefaultMediaSourceFactory(DataSource.Factory { Source(origin) }))
        // The defaults keep 50 seconds and up to 144 MB, too much beside a web page on a small box.
        .setLoadControl(DefaultLoadControl.Builder()
            .setBufferDurationsMs(15_000, 30_000, 1_000, 2_000).setTargetBufferBytes(64 shl 20).build())
        .setAudioAttributes(SOUND, true)
        .setHandleAudioBecomingNoisy(true)
        .build()
    private val clock = Handler(Looper.getMainLooper())
    private var order = 0
    private var wanted = -1
    private var ready = false
    private var pictured = false
    private var failure = 0

    init {
        player.trackSelectionParameters =
            player.trackSelectionParameters.buildUpon().setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true).build()
        player.addListener(this)
        player.setVideoSurfaceView(surface)
        // The television may change its resolution during a film.
        (surface.parent as View).addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> surface.post(::fit) }
    }

    fun obey(said: Order) {
        order = said.n
        when (said.what) {
            "load" -> load(said)
            "play" -> player.play()
            "pause" -> player.pause()
            "seek" -> player.seekTo(said.at)
            "track" -> { wanted = said.track; choose(wanted) }
            "stop" -> stop()
        }
        report()
    }

    private fun load(said: Order) {
        wanted = said.track
        ready = false
        pictured = false
        failure = 0
        if (!Server.inside(origin(), said.url)) return fail()
        player.trackSelectionParameters =
            player.trackSelectionParameters.buildUpon().clearOverridesOfType(C.TRACK_TYPE_AUDIO).build()
        surface.visibility = View.VISIBLE
        player.playWhenReady = false
        player.setMediaItem(MediaItem.fromUri(said.url), said.at)
        player.prepare()
    }

    fun stop() {
        player.stop()
        player.clearMediaItems()
        surface.visibility = View.GONE
        ready = false
    }

    fun pause() = player.pause()

    fun release() {
        clock.removeCallbacksAndMessages(null)
        player.release()
    }

    private fun choose(track: Int) {
        val group = sounds(player.currentTracks).getOrNull(track) ?: return
        player.trackSelectionParameters = player.trackSelectionParameters.buildUpon()
            .setOverrideForType(TrackSelectionOverride(group.mediaTrackGroup, 0)).build()
    }

    override fun onTracksChanged(tracks: Tracks) {
        if (tracks.isEmpty) return
        if (lacking(tracks, wanted)) fail()
        else if (sounds(tracks).getOrNull(wanted)?.isSelected == false) choose(wanted)
    }

    override fun onPlaybackStateChanged(state: Int) {
        if (state != Player.STATE_READY) return
        // A Matroska file without an index: every jump would start the film again.
        if (!player.isCurrentMediaItemSeekable) return fail()
        ready = true
    }

    override fun onRenderedFirstFrame() { pictured = true }

    override fun onPlayerError(error: PlaybackException) {
        failure = if (error.errorCode in 2000..2999) 2 else 4       // MediaError: network, not supported.
    }

    override fun onIsPlayingChanged(playing: Boolean) { surface.keepScreenOn = playing }

    override fun onVideoSizeChanged(size: VideoSize) = fit()

    private fun fit() {
        val screen = surface.parent as View
        val (width, height) = fit(player.videoSize, screen.width, screen.height) ?: return
        val now = surface.layoutParams
        if (now.width != width || now.height != height) surface.layoutParams = FrameLayout.LayoutParams(width, height, Gravity.CENTER)
    }

    override fun onEvents(player: Player, events: Player.Events) = report()

    private fun fail() {
        failure = 4
        player.stop()
    }

    private fun report() {
        clock.removeCallbacksAndMessages(null)
        val sounds = sounds(player.currentTracks)
        tell(JSONObject().put("n", order).put("ready", ready).put("play", player.playWhenReady)
            .put("playing", player.isPlaying && pictured)
            .put("waiting", player.playbackState == Player.STATE_BUFFERING)
            .put("ended", player.playbackState == Player.STATE_ENDED)
            .put("at", player.currentPosition / 1000.0).put("until", player.bufferedPosition / 1000.0)
            .put("width", player.videoSize.width).put("height", player.videoSize.height)
            .put("tracks", JSONArray(sounds.map { it.isSupported })).put("track", sounds.indexOfFirst { it.isSelected })
            .put("error", failure))
        if (player.isPlaying) clock.postDelayed(::report, 250)
    }
}
