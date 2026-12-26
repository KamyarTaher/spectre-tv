package android.webkit

/** The error of a server that is not reached. Only this package may make one. */
internal class Refused : WebResourceError() {
    override fun getErrorCode() = WebViewClient.ERROR_CONNECT
    override fun getDescription() = "net::ERR_CONNECTION_REFUSED"
}
