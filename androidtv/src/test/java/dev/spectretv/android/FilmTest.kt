package dev.spectretv.android

import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.TrackGroup
import androidx.media3.common.Tracks
import androidx.media3.common.VideoSize
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class FilmTest {
    @Test fun `an order of the page is read, and a broken one ignored`() {
        assertEquals(Order("load", 1, "http://media:8092/film.mkv", 62_500, 2),
            Order.of("""{"do":"load","n":1,"url":"http://media:8092/film.mkv","at":62.5,"track":2}"""))
        assertEquals(-1, Order.of("""{"do":"load","n":1,"url":"x","at":0,"track":null}""")?.track)
        assertEquals(Order("hello"), Order.of("""{"do":"hello"}"""))
        assertEquals(0L, Order.of("""{"do":"seek","n":3,"at":-5}""")?.at)
        for (broken in listOf(null, "", "{", "[]", "7", """{"n":1}""", """{"do":"play"}""", """{"do":"dance","n":1}""",
            """{"do":"seek","n":1}""", """{"do":"load","n":2,"at":0}""", """{"do":"track","n":2,"track":"x"}""")) {
            assertNull(broken, Order.of(broken))
        }
    }

    private fun group(mime: String, plays: Boolean, chosen: Boolean = plays) = Tracks.Group(
        TrackGroup(Format.Builder().setSampleMimeType(mime).build()), false,
        intArrayOf(if (plays) C.FORMAT_HANDLED else C.FORMAT_UNSUPPORTED_SUBTYPE), booleanArrayOf(chosen))

    @Test fun `a film without its picture or its sound is asked for another way`() {
        val picture = group(MimeTypes.VIDEO_H264, true)
        fun lacks(wanted: Int, vararg groups: Tracks.Group) = lacking(Tracks(groups.toList()), wanted)
        assertEquals(false, lacks(-1, picture))
        assertEquals(false, lacks(-1, picture, group(MimeTypes.AUDIO_AAC, true)))
        assertEquals("no picture", true, lacks(-1, group(MimeTypes.VIDEO_H265, false), group(MimeTypes.AUDIO_AAC, true)))
        assertEquals("HLS with a sound the device does not know", true, lacks(-1, picture, group(MimeTypes.AUDIO_AC3, false)))
        assertEquals("the voice asked for", true,
            lacks(1, picture, group(MimeTypes.AUDIO_AAC, true), group(MimeTypes.AUDIO_DTS, false)))
        assertEquals("only another voice plays so far", false,
            lacks(1, picture, group(MimeTypes.AUDIO_AAC, true), group(MimeTypes.AUDIO_AAC, true, chosen = false)))
    }

    @Test fun `the picture keeps its shape on any screen`() {
        assertEquals(1920 to 804, fit(VideoSize(1920, 804), 1920, 1080))
        assertEquals(3840 to 1608, fit(VideoSize(1920, 804), 3840, 2160))
        assertEquals(1440 to 1080, fit(VideoSize(720, 540), 1920, 1080))
        assertEquals("DVD, wide", 1920 to 1080, fit(VideoSize(720, 576, 64f / 45), 1920, 1080))
        for ((size, height) in listOf(VideoSize(1920, 804) to 0, VideoSize(0, 0) to 1080, VideoSize(1920, 804, 0f) to 1080)) {
            assertNull(fit(size, 1920, height))
        }
    }
}
