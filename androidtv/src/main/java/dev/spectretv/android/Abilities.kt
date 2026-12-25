package dev.spectretv.android

import android.media.MediaCodecInfo.CodecProfileLevel
import android.view.Display
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.audio.AudioCapabilities
import androidx.media3.exoplayer.mediacodec.MediaCodecInfo
import androidx.media3.exoplayer.mediacodec.MediaCodecUtil
import org.json.JSONArray
import org.json.JSONObject

internal val SOUND: AudioAttributes =
    AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build()

/** What this device plays by itself, under the codec names of FFprobe. The server converts only the rest. */
@OptIn(UnstableApi::class)
internal object Abilities {
    private val sizes = listOf(3840 to 2160, 1920 to 1080, 1280 to 720)
    private val sounds = mapOf(
        "aac" to MimeTypes.AUDIO_AAC, "ac3" to MimeTypes.AUDIO_AC3, "eac3" to MimeTypes.AUDIO_E_AC3,
        "dts" to MimeTypes.AUDIO_DTS, "truehd" to MimeTypes.AUDIO_TRUEHD, "flac" to MimeTypes.AUDIO_FLAC,
        "opus" to MimeTypes.AUDIO_OPUS, "vorbis" to MimeTypes.AUDIO_VORBIS, "mp3" to MimeTypes.AUDIO_MPEG,
    )

    fun of(display: Display?, output: AudioCapabilities): JSONObject {
        val video = JSONObject()
        fun add(name: String, mime: String, profile: Int? = null) {
            widest(mime, profile)?.let { video.put(name, it) }
        }
        add("h264", MimeTypes.VIDEO_H264)
        add("hevc", MimeTypes.VIDEO_H265)
        add("hevc10", MimeTypes.VIDEO_H265, CodecProfileLevel.HEVCProfileMain10)
        add("av1", MimeTypes.VIDEO_AV1)
        add("vp9", MimeTypes.VIDEO_VP9)
        add("vp9_10", MimeTypes.VIDEO_VP9, CodecProfileLevel.VP9Profile2)
        val audio = sounds.filterValues { mime ->
            decoders(mime).isNotEmpty() || output.isPassthroughPlaybackSupported(
                Format.Builder().setSampleMimeType(mime).setSampleRate(48_000).setChannelCount(6).build(), SOUND)
        }.keys
        return JSONObject().put("video", video).put("audio", JSONArray(audio)).put("dolby", JSONArray(dolby(display)))
    }

    private fun decoders(mime: String): List<MediaCodecInfo> = try {
        MediaCodecUtil.getDecoderInfos(mime, false, false)
    } catch (_: MediaCodecUtil.DecoderQueryException) {
        emptyList()
    }

    /** The widest picture any decoder shows: ExoPlayer takes the one that knows the profile, not always the first. A
        decoder in software keeps up with 1080p, not with 4K. */
    private fun widest(mime: String, profile: Int?): Int? = decoders(mime)
        .filter { decoder -> profile == null || decoder.profileLevels.any { it.profile == profile } }
        .mapNotNull { decoder ->
            sizes.firstOrNull { (width, height) ->
                (decoder.hardwareAccelerated || width <= 1920) && decoder.isVideoSizeAndRateSupported(width, height, 24.0)
            }?.first
        }.maxOrNull()

    @Suppress("DEPRECATION")
    private fun dolby(display: Display?): List<Int> {
        val shown = display?.hdrCapabilities?.supportedHdrTypes ?: return emptyList()
        if (Display.HdrCapabilities.HDR_TYPE_DOLBY_VISION !in shown) return emptyList()
        val known = decoders(MimeTypes.VIDEO_DOLBY_VISION).flatMap { it.profileLevels.asList() }
        return mapOf(5 to CodecProfileLevel.DolbyVisionProfileDvheStn, 7 to CodecProfileLevel.DolbyVisionProfileDvheDtb)
            .filterValues { profile -> known.any { it.profile == profile } }.keys.toList()
    }
}
