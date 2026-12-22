import Foundation

final class ServerSettings {
    static let shared = ServerSettings()
    static let local = "http://127.0.0.1:8092"
    private let key = "spectre.server.url"
    private var override = ProcessInfo.processInfo.environment["SPECTRE_SERVER_URL"]

    var origin: String? {
        get { Self.normalizeOrigin(override ?? UserDefaults.standard.string(forKey: key) ?? "") }
        set {
            override = nil
            UserDefaults.standard.set(newValue, forKey: key)
        }
    }

    static func normalizeOrigin(_ raw: String) -> String? {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard var parts = URLComponents(string: value.contains("://") ? value : "http://\(value)"),
              let scheme = parts.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil,
              (1...65535).contains(parts.port ?? 80),
              ["", "/", "/tv", "/tv/"].contains(parts.path),
              parts.query == nil, parts.fragment == nil else { return nil }
        parts.scheme = scheme
        parts.path = ""
        return parts.url?.absoluteString
    }
}

private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

final class ServerResolver {
    private let session = URLSession(configuration: .ephemeral, delegate: NoRedirectDelegate(), delegateQueue: .main)
    private var task: URLSessionDataTask?
    private var generation = 0

    func cancel() {
        generation &+= 1
        task?.cancel()
        task = nil
    }

    /// Whether the server behind a page still answers. Tried twice: a Mac that wakes up needs a second.
    func answers(_ page: URL, attempts: Int = 2, completion: @escaping (Bool) -> Void) {
        guard let ping = URL(string: "/tv/ping", relativeTo: page)?.absoluteURL else { return completion(false) }
        session.dataTask(with: URLRequest(url: ping, cachePolicy: .reloadIgnoringLocalAndRemoteCacheData, timeoutInterval: 3.2)) { [weak self] _, response, _ in
            let alive = (response as? HTTPURLResponse)?.statusCode == 200
            if !alive && attempts > 1 {
                DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) { self?.answers(page, attempts: attempts - 1, completion: completion) }
            } else {
                DispatchQueue.main.async { completion(alive) }
            }
        }.resume()
    }

    func resolve(completion: @escaping (Result<URL, Error>) -> Void) {
        cancel()
        guard let origin = ServerSettings.shared.origin,
              let ping = URL(string: origin + "/tv/ping"), let target = URL(string: origin + "/tv/") else {
            completion(.failure(URLError(.badURL)))
            return
        }
        let current = generation
        let request = URLRequest(url: ping, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 4)
        task = session.dataTask(with: request) { [weak self] data, response, error in
            guard self?.generation == current else { return }
            guard error == nil, (response as? HTTPURLResponse)?.statusCode == 200,
                  let data, String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines) == "ok"
            else {
                completion(.failure(error ?? URLError(.cannotConnectToHost)))
                return
            }
            completion(.success(target))
        }
        task?.resume()
    }
}
