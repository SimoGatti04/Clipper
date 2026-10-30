import SwiftUI
import Combine

enum SortOrder: String, CaseIterable, Identifiable {
    case newest = "Più recenti"
    case oldest = "Più vecchi"
    case title = "Titolo A–Z"
    case mostViewed = "Più visti"
    var id: String { rawValue }
}

@MainActor
final class AppViewModel: ObservableObject {

    // MARK: - Auth state
    @Published var isAuthenticated = false
    @Published var authError: String?

    // MARK: - Data
    @Published private(set) var videos: [Video] = []
    @Published private(set) var games: [Game] = []

    // MARK: - Loading
    @Published private(set) var isLoading = false
    @Published private(set) var loadError: String?
    @Published private(set) var gamesLoadProgress: Double = 0   // 0.0–1.0, -1 = done
    var isLoadingGames: Bool { gamesLoadProgress > 0 && gamesLoadProgress < 1 }

    // MARK: - Filters
    @Published var searchText: String = ""
    @Published var sortOrder: SortOrder = .newest

    // MARK: - Filtered results (computed, fast since all in-memory)

    /// All videos, filtered by search + sort (no game filter — handled by GameVideosView).
    var filteredVideos: [Video] {
        sorted(filter(videos))
    }

    /// Videos for a specific game.
    func videos(for gameId: Int) -> [Video] {
        sorted(filter(videos.filter { $0.game?.id == gameId }))
    }

    /// Videos with no game associated.
    var unassignedVideos: [Video] {
        videos.filter { $0.game == nil }
    }

    /// Video count for a game (used in game cards).
    func videoCount(for gameId: Int) -> Int {
        videos.filter { $0.game?.id == gameId }.count
    }

    /// Games that actually have at least one video.
    var activeGames: [Game] {
        let usedIds = Set(videos.compactMap { $0.game?.id })
        return games.filter { usedIds.contains($0.id) }.sorted { $0.name < $1.name }
    }

    private func filter(_ list: [Video]) -> [Video] {
        let q = searchText.trimmingCharacters(in: .whitespaces).lowercased()
        guard !q.isEmpty else { return list }
        return list.filter {
            $0.displayTitle.lowercased().contains(q) ||
            ($0.game?.name.lowercased().contains(q) ?? false)
        }
    }

    private func sorted(_ list: [Video]) -> [Video] {
        switch sortOrder {
        case .newest:  return list.sorted { ($0.recordedDate ?? .distantPast) > ($1.recordedDate ?? .distantPast) }
        case .oldest:  return list.sorted { ($0.recordedDate ?? .distantPast) < ($1.recordedDate ?? .distantPast) }
        case .title:   return list.sorted { $0.displayTitle.localizedCompare($1.displayTitle) == .orderedAscending }
        case .mostViewed: return list.sorted { $0.viewCount > $1.viewCount }
        }
    }

    private let api = FireshareAPI.shared
    private let gameCache = GameCache()
    private var loadTask: Task<Void, Never>?

    // MARK: - Auth

    func login(serverURL: String, username: String, password: String) async {
        authError = nil
        guard let url = URL(string: serverURL.trimmingCharacters(in: .whitespaces)) else {
            authError = "URL non valido"
            return
        }
        api.configure(baseURL: url)

        do {
            try await api.login(username: username, password: password)
            KeychainService.serverURL = serverURL
            KeychainService.username = username
            KeychainService.password = password
            isAuthenticated = true
            await refresh()
        } catch {
            authError = error.localizedDescription
        }
    }

    func tryAutoLogin() async {
        guard let urlStr = KeychainService.serverURL,
              let url = URL(string: urlStr),
              let username = KeychainService.username,
              let password = KeychainService.password else { return }

        api.configure(baseURL: url)
        do {
            try await api.login(username: username, password: password)
            isAuthenticated = true
            await refresh()
        } catch {
            // Silently fail — will show login screen
        }
    }

    func clearGameCache() {
        gameCache.clear()
    }

    /// Called after a successful game assignment to update local state immediately.
    func updateVideoGame(videoId: String, game: Game) {
        guard let idx = videos.firstIndex(where: { $0.videoId == videoId }) else { return }
        videos[idx].game = game
        gameCache.set(gameId: game.id, for: videoId)  // sovrascrive eventuale markNoGame
        gameCache.persist()
        if !games.contains(where: { $0.id == game.id }) {
            games.append(game)
        }
    }

    func logout() {
        loadTask?.cancel()
        api.logout()
        KeychainService.clearAll()
        videos = []
        games = []
        searchText = ""
        gamesLoadProgress = 0
        isAuthenticated = false
    }

    // MARK: - Data loading

    func refresh() async {
        loadTask?.cancel()
        loadTask = Task { await load() }
        await loadTask?.value
    }

    private func load() async {
        isLoading = true
        loadError = nil

        do {
            async let videosTask = api.fetchVideos()
            async let gamesTask = api.fetchGames()
            var (fetchedVideos, fetchedGames) = try await (videosTask, gamesTask)

            if Task.isCancelled { return }

            // Join cached game associations (O(n), instant)
            let gameById = Dictionary(uniqueKeysWithValues: fetchedGames.map { ($0.id, $0) })
            for i in fetchedVideos.indices {
                let vid = fetchedVideos[i].videoId
                if gameCache.isConfirmedNoGame(for: vid) {
                    // Already confirmed server-side: no game, skip API call
                    continue
                } else if let cachedId = gameCache.gameId(for: vid),
                          let game = gameById[cachedId] {
                    fetchedVideos[i].game = game
                } else {
                    // Heuristic: try slug matching (covers most cases without API calls)
                    fetchedVideos[i].game = fetchedVideos[i].matchGame(from: fetchedGames)
                    if let g = fetchedVideos[i].game {
                        gameCache.set(gameId: g.id, for: vid)
                    }
                }
            }

            self.games = fetchedGames
            self.videos = fetchedVideos
            isLoading = false

            // Background: fetch authoritative game info for unmatched videos
            let unmatched = fetchedVideos.filter { $0.game == nil }
            if !unmatched.isEmpty {
                await loadMissingGames(unmatched, gameById: gameById)
            } else {
                gamesLoadProgress = 1
                gameCache.persist()
            }

        } catch APIError.unauthorized {
            isAuthenticated = false
            isLoading = false
        } catch {
            if !Task.isCancelled {
                loadError = error.localizedDescription
                isLoading = false
            }
        }
    }

    /// Fetches game info for videos that couldn't be matched by slug, with bounded concurrency.
    private func loadMissingGames(_ unmatched: [Video], gameById: [Int: Game]) async {
        let total = Double(unmatched.count)
        var completed = 0
        gamesLoadProgress = 0.01
        print("[GameIndex] Fetch game info for \(unmatched.count) unmatched videos")

        // Build index for O(1) video lookup
        var indexById = [String: Int]()
        for (idx, v) in videos.enumerated() { indexById[v.videoId] = idx }

        var newAssociations = [String: Int]()

        await withTaskGroup(of: (String, Game?).self) { group in
            var iterator = unmatched.makeIterator()
            let maxConcurrent = 15

            func addNext() -> Bool {
                guard let video = iterator.next() else { return false }
                group.addTask {
                    let game = try? await FireshareAPI.shared.fetchVideoGame(video.videoId)
                    return (video.videoId, game)
                }
                return true
            }

            // Fill initial batch — stops when iterator is exhausted or limit reached
            var seeded = 0
            while seeded < maxConcurrent && addNext() { seeded += 1 }

            while let (videoId, game) = await group.next() {
                completed += 1
                gamesLoadProgress = Double(completed) / total

                if let game {
                    newAssociations[videoId] = game.id
                    if let idx = indexById[videoId] {
                        videos[idx].game = game
                    }
                } else {
                    // Confirmed no game server-side — cache to skip future API calls
                    gameCache.markNoGame(for: videoId)
                }
                _ = addNext()
            }
        }

        // Batch-persist cache
        for (videoId, gameId) in newAssociations {
            gameCache.set(gameId: gameId, for: videoId)
        }
        gameCache.persist()
        gamesLoadProgress = 1
        print("[GameIndex] Done. \(newAssociations.count) games found, \(unmatched.count - newAssociations.count) confirmed no-game")
    }
}
