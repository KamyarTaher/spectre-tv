package dev.spectretv.android

import android.net.Uri
import android.webkit.CookieManager
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSourceException
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.HttpDataSource.HttpDataSourceException
import androidx.media3.datasource.HttpDataSource.InvalidResponseCodeException
import androidx.media3.datasource.HttpUtil
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection

/** The film, its playlist, its pieces and its keys all come through here, from the chosen server only. The one of Media3
    follows a redirect or a playlist to any other server, and takes the cookie along. */
@OptIn(UnstableApi::class)
internal class Source(private val origin: () -> String?) : BaseDataSource(true) {
    private var connection: HttpURLConnection? = null
    private var body: InputStream? = null
    private var left = 0L
    private var counted = false

    override fun open(spec: DataSpec): Long {
        transferInitializing(spec)
        try {
            val headers = HashMap(spec.httpRequestHeaders)
            headers["Accept-Encoding"] = "identity"
            HttpUtil.buildRangeRequestHeader(spec.position, spec.length)?.let { headers["Range"] = it }
            val answer = Server.open(origin(), spec.uri.toString(), headers, CookieManager.getInstance()::getCookie)
            connection = answer
            val range = answer.getHeaderField("Content-Range")
            // Asked from the very end: nothing is left to read.
            val over = answer.responseCode == 416
            if (over && spec.position == HttpUtil.getDocumentSize(range)) {
                left = 0
            } else {
                if (answer.responseCode !in 200..299) throw InvalidResponseCodeException(
                    answer.responseCode, answer.responseMessage,
                    if (over) DataSourceException(PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE) else null,
                    answer.headerFields, spec, ByteArray(0))
                body = answer.inputStream
                // A server without ranges sends the file from its start.
                val skip = if (answer.responseCode == 200) spec.position else 0
                skip(skip)
                val size = HttpUtil.getContentLength(answer.getHeaderField("Content-Length"), range)
                left = if (spec.length != C.LENGTH_UNSET.toLong()) spec.length
                    else if (size != C.LENGTH_UNSET.toLong()) size - skip else size
            }
        } catch (e: HttpDataSourceException) {
            throw e
        } catch (e: IOException) {
            throw HttpDataSourceException.createForIOException(e, spec, HttpDataSourceException.TYPE_OPEN)
        }
        counted = true
        transferStarted(spec)
        return left
    }

    private fun skip(bytes: Long) {
        val bin = ByteArray(8192)
        var rest = bytes
        while (rest > 0) {
            val n = body!!.read(bin, 0, minOf(rest, bin.size.toLong()).toInt())
            if (n < 0) throw DataSourceException(PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE)
            rest -= n
        }
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (left == 0L) return C.RESULT_END_OF_INPUT
        val n = body!!.read(buffer, offset, if (left < 0) length else minOf(left, length.toLong()).toInt())
        if (n < 0) return C.RESULT_END_OF_INPUT
        if (left > 0) left -= n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = connection?.let { Uri.parse(it.url.toString()) }

    override fun getResponseHeaders(): Map<String, List<String>> = connection?.headerFields.orEmpty()

    override fun close() {
        try {
            body?.close()
        } finally {
            connection?.disconnect()
            body = null
            connection = null
            if (counted) transferEnded()
            counted = false
        }
    }
}
