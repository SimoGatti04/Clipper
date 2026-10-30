import SwiftUI

struct GamesGridView: View {
    @EnvironmentObject var vm: AppViewModel

    @State private var showSettings = false

    var body: some View {
        NavigationStack {
            Group {
                if vm.isLoading && vm.games.isEmpty {
                    ProgressView("Caricamento…")
                } else if vm.activeGames.isEmpty && vm.unassignedVideos.isEmpty {
                    ContentUnavailableView(
                        "Nessun gioco",
                        systemImage: "gamecontroller",
                        description: Text("I giochi appaiono qui dopo aver caricato le clip.")
                    )
                } else {
                    ScrollView {
                        LazyVStack(spacing: 16) {
                            // Unassigned videos card
                            if !vm.unassignedVideos.isEmpty {
                                NavigationLink(destination: UnassignedVideosView()) {
                                    UnassignedCard(count: vm.unassignedVideos.count)
                                }
                                .buttonStyle(.plain)
                            }

                            // Game cards
                            ForEach(vm.activeGames) { game in
                                NavigationLink(destination: GameVideosView(game: game)) {
                                    GameHeroCard(game: game, count: vm.videoCount(for: game.id))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 16)
                        .padding(.vertical, 12)
                    }
                    .refreshable { await vm.refresh() }
                }
            }
            .navigationTitle("Giochi")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showSettings = true } label: {
                        Image(systemName: "gearshape")
                    }
                }
            }
            .sheet(isPresented: $showSettings) {
                SettingsView()
            }
        }
    }
}

// MARK: - Game hero card

private struct GameHeroCard: View {
    let game: Game
    let count: Int
    private let api = FireshareAPI.shared

    /// Resolves both absolute URLs (CDN) and relative paths (Fireshare-hosted assets).
    private func imageURL(_ str: String?) -> URL? {
        guard let str, !str.isEmpty else { return nil }
        if let url = URL(string: str), url.scheme != nil { return url }
        return api.absoluteURL(for: str)
    }

    var body: some View {
        ZStack(alignment: .bottomLeading) {
            // Hero image — frame + clipped applied to the image itself to prevent overflow
            Color.clear
                .frame(maxWidth: .infinity)
                .aspectRatio(16 / 6, contentMode: .fit)
                .overlay {
                    if let url = imageURL(game.heroUrl) {
                        AsyncImage(url: url) { phase in
                            switch phase {
                            case .success(let img):
                                img.resizable()
                                    .scaledToFill()
                                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                            case .failure:
                                heroFallback
                            default:
                                Color(.systemGray5)
                                    .overlay(ProgressView().scaleEffect(0.8))
                            }
                        }
                    } else {
                        heroFallback
                    }
                }
                .clipped()

            // Gradient + text overlay
            LinearGradient(
                colors: [.clear, .black.opacity(0.75)],
                startPoint: .top,
                endPoint: .bottom
            )
            .frame(maxWidth: .infinity)
            .aspectRatio(16 / 6, contentMode: .fit)

            HStack(alignment: .bottom) {
                VStack(alignment: .leading, spacing: 4) {
                    if let url = imageURL(game.logoUrl) {
                        AsyncImage(url: url) { phase in
                            switch phase {
                            case .success(let img):
                                img.resizable().scaledToFit()
                                    .frame(maxWidth: 140, maxHeight: 48)
                            default:
                                // Loading or failure: show name as fallback
                                Text(game.name)
                                    .font(.title2.weight(.bold))
                                    .foregroundStyle(.white)
                                    .shadow(radius: 4)
                            }
                        }
                    } else {
                        Text(game.name)
                            .font(.title2.weight(.bold))
                            .foregroundStyle(.white)
                            .shadow(radius: 4)
                    }
                }

                Spacer()

                Text("\(count)")
                    .font(.caption.weight(.semibold).monospacedDigit())
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(.ultraThinMaterial)
                    .clipShape(Capsule())
            }
            .padding(12)
        }
        .clipShape(RoundedRectangle(cornerRadius: 14))
        .shadow(color: .black.opacity(0.15), radius: 6, x: 0, y: 3)
    }

    private var heroFallback: some View {
        ZStack {
            LinearGradient(
                colors: [Color(.systemGray4), Color(.systemGray6)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            if let url = imageURL(game.iconUrl) {
                AsyncImage(url: url) { phase in
                    if case .success(let img) = phase {
                        img.resizable().scaledToFit().opacity(0.5)
                    }
                }
                .frame(width: 64, height: 64)
            } else {
                Image(systemName: "gamecontroller.fill")
                    .font(.system(size: 48))
                    .foregroundStyle(.white.opacity(0.4))
            }
        }
    }
}

// MARK: - Unassigned card

private struct UnassignedCard: View {
    let count: Int

    var body: some View {
        ZStack(alignment: .bottomLeading) {
            LinearGradient(
                colors: [Color.orange.opacity(0.7), Color.red.opacity(0.5)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .frame(maxWidth: .infinity)
            .aspectRatio(16 / 6, contentMode: .fit)

            HStack(alignment: .bottom) {
                VStack(alignment: .leading, spacing: 4) {
                    Image(systemName: "questionmark.circle.fill")
                        .font(.title)
                        .foregroundStyle(.white.opacity(0.9))
                    Text("Senza gioco")
                        .font(.title2.weight(.bold))
                        .foregroundStyle(.white)
                }

                Spacer()

                Text("\(count)")
                    .font(.caption.weight(.semibold).monospacedDigit())
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(.ultraThinMaterial)
                    .clipShape(Capsule())
            }
            .padding(12)
        }
        .clipShape(RoundedRectangle(cornerRadius: 14))
        .shadow(color: .black.opacity(0.15), radius: 6, x: 0, y: 3)
    }
}
