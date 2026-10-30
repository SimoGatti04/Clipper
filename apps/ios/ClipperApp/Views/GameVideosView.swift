import SwiftUI

/// Shows all videos for a specific game, with the hero image as a header.
struct GameVideosView: View {
    let game: Game
    @EnvironmentObject var vm: AppViewModel

    @State private var selectedVideo: Video?
    @State private var gamePickerVideo: Video?

    private let api = FireshareAPI.shared
    private let columns = [
        GridItem(.adaptive(minimum: 160, maximum: 220), spacing: 12)
    ]

    private var videos: [Video] { vm.videos(for: game.id) }

    var body: some View {
        ScrollView {
            LazyVStack(spacing: 0, pinnedViews: []) {
                // Hero header
                if let heroStr = game.heroUrl, let url = URL(string: heroStr) {
                    AsyncImage(url: url) { phase in
                        if case .success(let img) = phase {
                            img.resizable().scaledToFill()
                        } else {
                            Color(.systemGray5)
                        }
                    }
                    .frame(maxWidth: .infinity)
                    .aspectRatio(16 / 5, contentMode: .fit)
                    .clipped()
                }

                // Videos grid
                LazyVGrid(columns: columns, spacing: 12) {
                    ForEach(videos) { video in
                        VideoCardView(
                            video: video,
                            thumbnailURL: api.thumbnailURL(for: video.videoId)
                        )
                        .onTapGesture { selectedVideo = video }
                        .contextMenu {
                            Button {
                                gamePickerVideo = video
                            } label: {
                                Label("Cambia gioco", systemImage: "gamecontroller")
                            }
                        }
                    }
                }
                .padding(12)
            }
        }
        .navigationTitle(game.name)
        .navigationBarTitleDisplayMode(.large)
        .fullScreenCover(item: $selectedVideo) { video in
            VideoPlayerView(video: video)
        }
        .sheet(item: $gamePickerVideo) { video in
            GamePickerSheet(video: video)
                .environmentObject(vm)
        }
    }
}
