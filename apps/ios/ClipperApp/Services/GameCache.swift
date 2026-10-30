import SwiftData
import Foundation

// MARK: - Model

@Model
final class GameAssociation {
    @Attribute(.unique) var videoId: String
    var gameId: Int

    init(videoId: String, gameId: Int) {
        self.videoId = videoId
        self.gameId = gameId
    }
}

// MARK: - Cache

/// Persists videoId → gameId mappings via SwiftData with a custom store path,
/// ensuring isolation from other apps running in the same LiveContainer sandbox.
final class GameCache {

    private let context: ModelContext

    init() {
        // Custom SQLite path — avoids conflicts with default SwiftData stores
        // from other apps sharing the same LiveContainer sandbox.
        let storeURL: URL = {
            let dir = URL.applicationSupportDirectory
                .appendingPathComponent("org.example.clipper.cache", isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            return dir.appendingPathComponent("game_cache.sqlite")
        }()

        let config = ModelConfiguration("ClipperGameCache", url: storeURL)
        let container = (try? ModelContainer(for: GameAssociation.self, configurations: config))
            ?? (try! ModelContainer(                 // fallback: in-memory if store fails
                for: GameAssociation.self,
                configurations: ModelConfiguration(isStoredInMemoryOnly: true)
            ))
        context = ModelContext(container)
        context.autosaveEnabled = false
    }

    // MARK: - Read

    func gameId(for videoId: String) -> Int? {
        fetch(videoId)?.gameId
    }

    func isConfirmedNoGame(for videoId: String) -> Bool {
        fetch(videoId)?.gameId == 0
    }

    // MARK: - Write

    func set(gameId: Int, for videoId: String) {
        if let existing = fetch(videoId) {
            existing.gameId = gameId
        } else {
            context.insert(GameAssociation(videoId: videoId, gameId: gameId))
        }
    }

    /// Marks this video as confirmed to have no game (avoids repeated API calls).
    func markNoGame(for videoId: String) {
        set(gameId: 0, for: videoId)
    }

    /// Flush pending changes to disk.
    func persist() {
        try? context.save()
    }

    func clear() {
        try? context.delete(model: GameAssociation.self)
        try? context.save()
    }

    // MARK: - Private

    private func fetch(_ videoId: String) -> GameAssociation? {
        var descriptor = FetchDescriptor<GameAssociation>(
            predicate: #Predicate { $0.videoId == videoId }
        )
        descriptor.fetchLimit = 1
        return (try? context.fetch(descriptor))?.first
    }
}
