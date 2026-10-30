import Foundation

enum APIError: LocalizedError {
    case invalidURL, unauthorized, serverError(Int), decodingError(Error), networkError(Error)

    var errorDescription: String? {
        switch self {
        case .invalidURL: return "URL server non valido"
        case .unauthorized: return "Credenziali non valide o sessione scaduta"
        case .serverError(let c): return "Errore server (\(c))"
        case .decodingError(let e): return "Errore parsing risposta: \(e.localizedDescription)"
        case .networkError(let e): return "Errore di rete: \(e.localizedDescription)"
        }
    }
}

final class FireshareAPI {
    static let shared = FireshareAPI()

    private(set) var baseURL: URL = URL(string: "https://example.invalid")!

    /// Shared URLSession with large thumbnail cache and persistent cookie storage
    let session: URLSession = {
        let config = URLSessionConfiguration.default
        config.httpCookieStorage = HTTPCookieStorage.shared
        config.httpShouldSetCookies = true
        config.httpCookieAcceptPolicy = .always
        config.urlCache = URLCache(
            memoryCapacity: 30 * 1024 * 1024,   // 30 MB RAM
            diskCapacity: 300 * 1024 * 1024,     // 300 MB disk
            directory: nil
        )
        config.requestCachePolicy = .returnCacheDataElseLoad
        return URLSession(configuration: config)
    }()

    func configure(baseURL: URL) {
        self.baseURL = baseURL
    }

    // MARK: - Auth

    func login(username: String, password: String) async throws {
        let url = baseURL.appendingPathComponent("api/login")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONEncoder().encode(["username": username, "password": password])
        req.cachePolicy = .reloadIgnoringLocalCacheData

        let (_, resp) = try await session.data(for: req)
        let http = resp as! HTTPURLResponse
        if http.statusCode == 401 || http.statusCode == 403 { throw APIError.unauthorized }
        if http.statusCode >= 400 { throw APIError.serverError(http.statusCode) }
    }

    func logout() {
        HTTPCookieStorage.shared.cookies?.forEach {
            HTTPCookieStorage.shared.deleteCookie($0)
        }
    }

    // MARK: - Videos

    func fetchVideos() async throws -> [Video] {
        var comps = URLComponents(url: baseURL.appendingPathComponent("api/videos"), resolvingAgainstBaseURL: false)!
        comps.queryItems = [URLQueryItem(name: "sort", value: "updated_at desc")]

        var req = URLRequest(url: comps.url!)
        req.cachePolicy = .reloadIgnoringLocalCacheData

        let (data, resp) = try await session.data(for: req)
        try checkResponse(resp)

        do {
            return try JSONDecoder().decode(VideosResponse.self, from: data).videos
        } catch {
            throw APIError.decodingError(error)
        }
    }

    // MARK: - Games

    func fetchGames() async throws -> [Game] {
        let req = URLRequest(url: baseURL.appendingPathComponent("api/games"))
        let (data, resp) = try await session.data(for: req)
        try checkResponse(resp)

        do {
            return try JSONDecoder().decode([Game].self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    func fetchVideoGame(_ videoId: String) async throws -> Game? {
        let url = baseURL.appendingPathComponent("api/videos/\(videoId)/game")
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        let (data, resp) = try await session.data(for: req)
        let http = resp as! HTTPURLResponse
        guard http.statusCode == 200 else { return nil }
        return try? JSONDecoder().decode(Game.self, from: data)
    }

    // MARK: - Game assignment

    func searchSteamGrid(query: String) async throws -> [SteamGridGame] {
        var comps = URLComponents(url: baseURL.appendingPathComponent("api/steamgrid/search"), resolvingAgainstBaseURL: false)!
        comps.queryItems = [URLQueryItem(name: "query", value: query)]
        let (data, resp) = try await session.data(for: URLRequest(url: comps.url!))
        try checkResponse(resp)
        return (try? JSONDecoder().decode([SteamGridGame].self, from: data)) ?? []
    }

    func fetchSteamGridAssets(steamgriddbId: Int) async throws -> SteamGridAssets {
        let url = baseURL.appendingPathComponent("api/steamgrid/game/\(steamgriddbId)/assets")
        let (data, resp) = try await session.data(for: URLRequest(url: url))
        try checkResponse(resp)
        return (try? JSONDecoder().decode(SteamGridAssets.self, from: data)) ?? SteamGridAssets(heroUrl: nil, logoUrl: nil, iconUrl: nil)
    }

    /// Creates or finds the game in Fireshare, returns the internal game id.
    func createGame(steamgriddbId: Int, name: String, assets: SteamGridAssets) async throws -> Int {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/games"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = ["steamgriddb_id": steamgriddbId, "name": name]
        if let h = assets.heroUrl { body["hero_url"] = h }
        if let l = assets.logoUrl { body["logo_url"] = l }
        if let i = assets.iconUrl { body["icon_url"] = i }
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, resp) = try await session.data(for: req)
        try checkResponse(resp)
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let id = json["id"] as? Int else { throw APIError.decodingError(NSError(domain: "GameID", code: 0)) }
        return id
    }

    func linkGame(videoId: String, gameId: Int) async throws {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/videos/\(videoId)/game"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: ["game_id": gameId])
        let (_, resp) = try await session.data(for: req)
        try checkResponse(resp)
    }

    func deleteGameSuggestion(videoId: String) async throws {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/videos/\(videoId)/game/suggestion"))
        req.httpMethod = "DELETE"
        _ = try? await session.data(for: req)
    }

    // MARK: - URL builders (used in views for AsyncImage / AVPlayer)

    func thumbnailURL(for videoId: String) -> URL {
        baseURL.appendingPathComponent("_content/derived/\(videoId)/poster.jpg")
    }

    func videoURL(for video: Video) -> URL {
        let ext = video.fileExtension.hasPrefix(".") ? String(video.fileExtension.dropFirst()) : video.fileExtension
        return baseURL.appendingPathComponent("_content/video/\(video.videoId).\(ext)")
    }

    func absoluteURL(for relativePath: String) -> URL? {
        guard !relativePath.isEmpty else { return nil }
        let path = relativePath.hasPrefix("/") ? String(relativePath.dropFirst()) : relativePath
        return baseURL.appendingPathComponent(path)
    }

    // MARK: - Helpers

    private func checkResponse(_ resp: URLResponse) throws {
        let http = resp as! HTTPURLResponse
        if http.statusCode == 401 || http.statusCode == 403 { throw APIError.unauthorized }
        if http.statusCode >= 400 { throw APIError.serverError(http.statusCode) }
    }
}
