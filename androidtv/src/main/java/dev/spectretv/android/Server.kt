package dev.spectretv.android

import java.io.IOException
import java.net.HttpURLConnection
import java.net.IDN
import java.net.InetAddress
import java.net.MalformedURLException
import java.net.URL

/** The address of the server, under the same rules as the webOS and Mac launchers. */
internal object Server {
    enum class Answer { READY, SILENT, EXPOSED }

    /** A name or an address, never a pattern: the page of this one server may give orders to the app. */
    private val NAME = Regex("""[a-z0-9_][a-z0-9_.-]*""")
    private val NUMBER = Regex("""(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}""")
    private val IPV6 = Regex("""\[[0-9a-f:]+]""")

    /** "media:8092/tv/" gives "http://media:8092". Null for anything that is not the address of a server. */
    fun origin(typed: String): String? {
        val text = typed.trim()
        val url = try {
            URL(if ("://" in text) text else "http://$text")
        } catch (_: MalformedURLException) {
            return null
        }
        val host = host(url.host) ?: return null
        if (url.protocol !in setOf("http", "https") || url.userInfo != null || url.query != null || url.ref != null ||
            url.path !in setOf("", "/", "/tv", "/tv/") || url.port != -1 && url.port !in 1..65535
        ) return null
        val port = if (url.port == -1 || url.port == url.defaultPort) "" else ":${url.port}"
        return "${url.protocol}://$host$port"
    }

    /** As the page writes it: the film has to come from the very same address. */
    private fun host(typed: String): String? = try {
        val name = IDN.toASCII(typed).lowercase()
        when {
            IPV6.matches(name) -> "[" + short(InetAddress.getByName(name).address) + "]"
            name.substringAfterLast('.').all(Char::isDigit) -> name.takeIf(NUMBER::matches)
            else -> name.takeIf(NAME::matches)
        }
    } catch (_: IllegalArgumentException) {
        null
    } catch (_: IOException) {
        null
    }

    /** The longest row of zeros in an IPv6 address becomes "::". */
    private fun short(bytes: ByteArray): String {
        val groups = bytes.toList().chunked(2) { (a, b) -> (a.toInt() and 255 shl 8 or (b.toInt() and 255)).toString(16) }
        val zeros = groups.indices.map { i -> groups.drop(i).takeWhile { it == "0" }.size }
        val most = zeros.max()
        if (most < 2) return groups.joinToString(":")
        val at = zeros.indexOf(most)
        return groups.take(at).joinToString(":") + "::" + groups.drop(at + most).joinToString(":")
    }

    fun inside(origin: String?, url: String) = origin != null && url.startsWith("$origin/")

    /** Opens an address of the server. A redirect is followed inside the server only: the cookie is for nobody else. */
    fun open(origin: String?, address: String, headers: Map<String, String>, cookie: (String) -> String?): HttpURLConnection {
        var url = address
        repeat(5) {
            if (!inside(origin, url)) throw IOException("This address is outside the server")
            val connection = URL(url).openConnection() as HttpURLConnection
            try {
                connection.connectTimeout = 8_000
                connection.readTimeout = 30_000
                connection.instanceFollowRedirects = false
                headers.forEach(connection::setRequestProperty)
                cookie(url)?.let { connection.setRequestProperty("Cookie", it) }
                val moved = connection.responseCode in 300..399
                val next = connection.getHeaderField("Location")
                if (!moved || next == null) return connection
                url = URL(URL(url), next).toString()
            } catch (e: IOException) {
                connection.disconnect()
                throw e
            }
            connection.disconnect()
        }
        throw IOException("Too many redirects")
    }

    /** Home networks, and the 100.64 range that private networks between houses use. */
    fun atHome(address: InetAddress): Boolean {
        val bytes = address.address.map { it.toInt() and 255 }
        return address.isLoopbackAddress || address.isSiteLocalAddress || address.isLinkLocalAddress ||
            if (bytes.size == 4) bytes[0] == 100 && bytes[1] in 64..127 else bytes[0] in 0xfc..0xfd
    }

    /** Called off the main thread. Without encryption the server has to be at home. One address at home is enough: with
        IPv6 a server at home often has a public one beside it. */
    fun ask(origin: String): Answer = try {
        val url = URL("$origin/tv/ping")
        if (url.protocol == "http" && InetAddress.getAllByName(url.host).none(::atHome)) Answer.EXPOSED
        else with(url.openConnection() as HttpURLConnection) {
            connectTimeout = 4000
            readTimeout = 4000
            instanceFollowRedirects = false
            useCaches = false
            try {
                val said = ByteArray(17)
                var size = 0
                if (responseCode == 200) inputStream.use {
                    while (size < said.size) size += it.read(said, size, said.size - size).also { n -> if (n < 0) break }
                }
                if (size < said.size && String(said, 0, size).trim() == "ok") Answer.READY else Answer.SILENT
            } finally {
                disconnect()
            }
        }
    } catch (_: IOException) {
        Answer.SILENT
    }
}
