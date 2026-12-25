package dev.spectretv.android

import org.json.JSONException
import org.json.JSONObject

/** What the page asks for. [n] is the number of an order about the film, see [Film]. */
internal data class Order(val what: String, val n: Int = 0, val url: String = "", val at: Long = 0, val track: Int = -1) {
    companion object {
        /** Null for anything else: the page comes from a server, and a server can say anything. */
        fun of(text: String?): Order? = try {
            val said = JSONObject(text.orEmpty())
            fun n() = said.getInt("n")
            fun at() = (said.getDouble("at") * 1000).toLong().coerceIn(0, 7 * 86_400_000)
            when (val what = said.getString("do")) {
                "hello", "exit", "server" -> Order(what)
                "play", "pause", "stop" -> Order(what, n())
                "seek" -> Order(what, n(), at = at())
                "track" -> Order(what, n(), track = said.getInt("track"))
                "load" -> Order(what, n(), said.getString("url"), at(), said.optInt("track", -1))
                else -> null
            }
        } catch (_: JSONException) {
            null
        }
    }
}
