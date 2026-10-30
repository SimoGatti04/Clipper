import SwiftUI

/// Shows videos with no game associated and lets the user assign one to each.
struct UnassignedVideosView: View {
    @EnvironmentObject var vm: AppViewModel

    @State private var gamePickerVideo: Video?
    @State private var selectedVideo: Video?

    private let api = FireshareAPI.shared
    private let columns = [
        GridItem(.adaptive(minimum: 160, maximum: 220), spacing: 12)
    ]

    var body: some View {
        Group {
            if vm.unassignedVideos.isEmpty {
                ContentUnavailableView(
                    "Tutte assegnate!",
                    systemImage: "checkmark.circle.fill",
                    description: Text("Ogni clip ha il suo gioco.")
                )
            } else {
                ScrollView {
                    LazyVGrid(columns: columns, spacing: 12) {
                        ForEach(vm.unassignedVideos) { video in
                            ZStack(alignment: .topTrailing) {
                                VideoCardView(
                                    video: video,
                                    thumbnailURL: api.thumbnailURL(for: video.videoId)
                                )
                                .onTapGesture { selectedVideo = video }

                                // Quick assign button
                                Button {
                                    gamePickerVideo = video
                                } label: {
                                    Image(systemName: "gamecontroller.fill")
                                        .font(.caption.weight(.semibold))
                                        .padding(6)
                                        .background(.orange)
                                        .foregroundStyle(.white)
                                        .clipShape(Circle())
                                        .shadow(radius: 2)
                                }
                                .padding(6)
                            }
                        }
                    }
                    .padding(12)
                }
            }
        }
        .navigationTitle("Senza gioco")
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
