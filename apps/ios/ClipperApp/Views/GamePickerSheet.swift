import SwiftUI

struct GamePickerSheet: View {
    let video: Video
    @EnvironmentObject var vm: AppViewModel
    @Environment(\.dismiss) private var dismiss

    @State private var searchText = ""
    @State private var steamResults: [SteamGridGame] = []
    @State private var isSearching = false
    @State private var isAssigning = false
    @State private var errorMessage: String?
    @State private var searchTask: Task<Void, Never>?

    private let api = FireshareAPI.shared

    /// Suggested query derived from the video filename slug.
    private var suggestion: String? {
        guard let slug = video.rawSlug else { return nil }
        return slug.replacingOccurrences(of: "_", with: " ")
    }

    /// Existing Fireshare games filtered by current search text.
    private var filteredFireshareGames: [Game] {
        let q = searchText.trimmingCharacters(in: .whitespaces).lowercased()
        guard !q.isEmpty else { return [] }
        return vm.games.filter { $0.name.lowercased().contains(q) }
    }

    var body: some View {
        NavigationStack {
            List {
                // Error banner
                if let msg = errorMessage {
                    Section {
                        Label(msg, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.red)
                            .font(.caption)
                    }
                }

                // Current assignment
                if let game = video.game {
                    Section("Gioco attuale") {
                        Label(game.name, systemImage: "checkmark.circle.fill")
                            .foregroundStyle(.green)
                    }
                }

                // Suggestion chip (shown when search is empty)
                if searchText.isEmpty, let sug = suggestion {
                    Section("Suggerimento dal nome file") {
                        Button {
                            searchText = sug
                        } label: {
                            HStack {
                                Image(systemName: "sparkle")
                                    .foregroundStyle(.orange)
                                Text(sug)
                                    .foregroundStyle(.primary)
                                Spacer()
                                Image(systemName: "magnifyingglass")
                                    .foregroundStyle(.secondary)
                                    .font(.caption)
                            }
                        }
                    }
                }

                // Fireshare games (quick assign — no extra API calls)
                if !filteredFireshareGames.isEmpty {
                    Section("In Fireshare") {
                        ForEach(filteredFireshareGames) { game in
                            Button { assign(existingGame: game) } label: {
                                GameRow(game: game, isCurrent: video.game?.id == game.id)
                            }
                            .disabled(isAssigning)
                        }
                    }
                }

                // SteamGridDB search results
                if isSearching {
                    Section {
                        HStack {
                            Spacer()
                            ProgressView("Ricerca…")
                                .font(.caption)
                            Spacer()
                        }
                    }
                } else if !steamResults.isEmpty {
                    Section("SteamGridDB") {
                        ForEach(steamResults) { result in
                            Button { assign(steamGridGame: result) } label: {
                                HStack {
                                    Text(result.name)
                                        .foregroundStyle(.primary)
                                    Spacer()
                                }
                            }
                            .disabled(isAssigning)
                        }
                    }
                } else if !searchText.isEmpty && !isSearching && filteredFireshareGames.isEmpty {
                    Section {
                        ContentUnavailableView.search(text: searchText)
                    }
                }
            }
            .navigationTitle("Imposta gioco")
            .navigationBarTitleDisplayMode(.inline)
            .searchable(
                text: $searchText,
                placement: .navigationBarDrawer(displayMode: .always),
                prompt: "Cerca gioco…"
            )
            .onChange(of: searchText) { _, _ in scheduleSearch() }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("Annulla") { dismiss() }
                        .disabled(isAssigning)
                }
                ToolbarItem(placement: .topBarTrailing) {
                    if isAssigning { ProgressView() }
                }
            }
        }
    }

    // MARK: - Search

    private func scheduleSearch() {
        searchTask?.cancel()
        steamResults = []
        let query = searchText.trimmingCharacters(in: .whitespaces)
        guard query.count >= 2 else { return }

        searchTask = Task {
            try? await Task.sleep(nanoseconds: 400_000_000) // 400 ms debounce
            guard !Task.isCancelled else { return }
            isSearching = true
            if let results = try? await api.searchSteamGrid(query: query) {
                steamResults = results
            }
            isSearching = false
        }
    }

    // MARK: - Assignment

    private func assign(existingGame: Game) {
        Task {
            isAssigning = true
            errorMessage = nil
            do {
                try await api.linkGame(videoId: video.videoId, gameId: existingGame.id)
                vm.updateVideoGame(videoId: video.videoId, game: existingGame)
                dismiss()
            } catch {
                errorMessage = error.localizedDescription
                isAssigning = false
            }
        }
    }

    private func assign(steamGridGame: SteamGridGame) {
        Task {
            isAssigning = true
            errorMessage = nil
            do {
                let assets = try await api.fetchSteamGridAssets(steamgriddbId: steamGridGame.id)
                let gameId = try await api.createGame(
                    steamgriddbId: steamGridGame.id,
                    name: steamGridGame.name,
                    assets: assets
                )
                try await api.linkGame(videoId: video.videoId, gameId: gameId)

                // Build the Game object: reuse existing if already in Fireshare
                let game = vm.games.first { $0.steamgriddbId == steamGridGame.id }
                    ?? Game(
                        id: gameId,
                        name: steamGridGame.name,
                        steamgriddbId: steamGridGame.id,
                        releaseDate: nil,
                        heroUrl: assets.heroUrl,
                        iconUrl: assets.iconUrl,
                        logoUrl: assets.logoUrl
                    )
                vm.updateVideoGame(videoId: video.videoId, game: game)
                dismiss()
            } catch {
                errorMessage = error.localizedDescription
                isAssigning = false
            }
        }
    }
}

// MARK: - Game row

private struct GameRow: View {
    let game: Game
    let isCurrent: Bool
    private let api = FireshareAPI.shared

    private func imageURL(_ str: String?) -> URL? {
        guard let str, !str.isEmpty else { return nil }
        if let url = URL(string: str), url.scheme != nil { return url }
        return api.absoluteURL(for: str)
    }

    var body: some View {
        HStack(spacing: 10) {
            if let url = imageURL(game.iconUrl) {
                AsyncImage(url: url) { phase in
                    if case .success(let img) = phase {
                        img.resizable().scaledToFit()
                    } else {
                        Color.clear
                    }
                }
                .frame(width: 24, height: 24)
                .clipShape(RoundedRectangle(cornerRadius: 4))
            }
            Text(game.name)
                .foregroundStyle(.primary)
            Spacer()
            if isCurrent {
                Image(systemName: "checkmark")
                    .foregroundStyle(.green)
            }
        }
    }
}
