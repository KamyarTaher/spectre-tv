package dev.spectretv.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketException
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

/** A server on loopback that answers each path with a header and perhaps, after an empty line, a body. It keeps what it
    was asked. */
internal class Door(private val answers: Map<String, String>) : AutoCloseable {
    val heard = CopyOnWriteArrayList<String>()
    private val door = ServerSocket(0, 5, InetAddress.getLoopbackAddress())
    val origin = "http://127.0.0.1:${door.localPort}"
    private val server = thread {
        try {
            while (true) door.accept().use {
                val lines = it.getInputStream().bufferedReader()
                val said = generateSequence { lines.readLine().orEmpty().ifEmpty { null } }.toList()
                val path = said.first().split(" ")[1]
                heard += path + " " + said.filter { line -> line.startsWith("Cookie:") }
                val (head, body) = answers[path].orEmpty().split("\n\n", limit = 2) + ""
                it.getOutputStream().write("HTTP/1.1 $head\r\nContent-Length: ${body.length}\r\nConnection: close\r\n\r\n$body".toByteArray(Charsets.ISO_8859_1))
            }
        } catch (_: SocketException) {
        }
    }
    override fun close() { door.close(); server.join() }
}

class ServerTest {
    @Test fun `an address is read like in the other launchers`() {
        for ((typed, origin) in mapOf(
            "media:8092" to "http://media:8092", " 192.168.1.20:8092/tv/ " to "http://192.168.1.20:8092",
            "HTTPS://Films.Example.org/" to "https://films.example.org", "http://media:80/tv" to "http://media",
            "my_nas:8092" to "http://my_nas:8092", "http://[fd00::1]:8092" to "http://[fd00::1]:8092",
            "http://media:65535" to "http://media:65535", "Médias.local" to "http://xn--mdias-bsa.local",
            // The page writes its own address the short way, and the film has to come from the same one.
            "http://[FD00:0:0:0:0:0:0:1]:8092" to "http://[fd00::1]:8092", "[2001:db8:0:0:1:0:0:1]" to "http://[2001:db8::1:0:0:1]",
            "[fd12:0:3:4:5:6:7:8]" to "http://[fd12:0:3:4:5:6:7:8]", "[::1]:8092" to "http://[::1]:8092",
        )) assertEquals(typed, origin, Server.origin(typed))
        for (typed in listOf("", "   ", "file:///tmp/", "https://user@example.org/", "https://example.org/other",
            "http://example.org/?x", "http://example.org/#x", "http://example.org:99999", "two words:8092",
            // The page of this address may give orders to the app: a pattern would let in others.
            "http://media:0", "http://*:8092", "https://*.example.org", "http://a,b:8092", "http://%2a:8092", "http://-:8092", "192.168.1.020:8092", "192.168.1:8092", "192.168.1.256",
            "[fd00::1::2]", "[media]")) {
            assertNull(typed, Server.origin(typed))
        }
    }

    @Test fun `without encryption the server has to be at home`() {
        for (home in listOf("192.168.1.20", "10.0.2.2", "172.31.0.9", "127.0.0.1", "169.254.3.4", "100.100.1.2",
            "::1", "fe80::1", "fd12:3456::1")) assertEquals(home, true, Server.atHome(InetAddress.getByName(home)))
        for (away in listOf("8.8.8.8", "172.32.0.1", "100.128.0.1", "2001:4860:4860::8888")) {
            assertEquals(away, false, Server.atHome(InetAddress.getByName(away)))
        }
        assertEquals(Server.Answer.EXPOSED, Server.ask("http://8.8.8.8"))
    }

    @Test fun `only a Spectre TV server is accepted`() {
        fun answer(status: String, vararg parts: String) = ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { door ->
            val server = thread {
                door.accept().use {
                    val lines = it.getInputStream().bufferedReader()
                    while (lines.readLine().orEmpty().isNotEmpty()) Unit
                    val out = it.getOutputStream()
                    out.write("HTTP/1.1 $status\r\nContent-Length: ${parts.sumOf(String::length)}\r\nConnection: close\r\n\r\n".toByteArray())
                    for (part in parts) {
                        out.write(part.toByteArray())
                        out.flush()
                        Thread.sleep(100)
                    }
                }
            }
            Server.ask("http://127.0.0.1:${door.localPort}").also { server.join() }
        }
        assertEquals(Server.Answer.READY, answer("200 OK", "ok"))
        assertEquals(Server.Answer.READY, answer("200 OK", "o", "k"))
        assertEquals(Server.Answer.SILENT, answer("200 OK", "<html>a router</html>"))
        assertEquals(Server.Answer.SILENT, answer("200 OK", "ok".padEnd(16) + "<html>a router</html>"))
        assertEquals(Server.Answer.SILENT, answer("200 OK"))
        assertEquals(Server.Answer.SILENT, answer("403 Forbidden", "ok"))
        assertEquals(Server.Answer.SILENT, answer("302 Found", "ok"))
        assertEquals(Server.Answer.SILENT, Server.ask("http://127.0.0.1:1"))
    }

    @Test fun `a film never leaves its server, and neither does the cookie`() {
        Door(mapOf("/key" to "200 OK")).use { other ->
            Door(mapOf("/film" to "206 Partial Content", "/moved" to "302 Found\r\nLocation: /film",
                "/away" to "302 Found\r\nLocation: ${other.origin}/key", "/round" to "307 Found\r\nLocation: /round")).use { mine ->
                fun ask(url: String) = Server.open(mine.origin, url, mapOf("Range" to "bytes=0-")) { "s=1" }.responseCode
                assertEquals(206, ask("${mine.origin}/film"))
                assertEquals(206, ask("${mine.origin}/moved"))
                for (url in listOf("${mine.origin}/away", "${mine.origin}/round", "${other.origin}/key", mine.origin + ".example.org/film",
                    mine.origin.replace("http:", "https:") + "/film", "file:///etc/hosts")) {
                    assertThrows(url, IOException::class.java) { ask(url) }
                }
                assertEquals(listOf("/film [Cookie: s=1]", "/moved [Cookie: s=1]", "/film [Cookie: s=1]", "/away [Cookie: s=1]") +
                    List(5) { "/round [Cookie: s=1]" }, mine.heard)
            }
            assertEquals(emptyList<String>(), other.heard)
        }
    }
}
