import SwiftUI

struct VideoGridView: View {
    @EnvironmentObject var vm: AppViewModel
    @State private var selectedVideo: Video?
    @State private var gamePickerVideo: Video?
    @State private var showSettings = false

    private let api = FireshareAPI.shared
    private let columns = [
        GridItem(.adaptive(minimum: 160, maximum: 220), spacing: 12)
    ]

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // Sort + stats bar
                HStack {
                    Text("\(vm.filteredVideos.count) clip")
                        .font(.footnote)
                        .foregroundStyle(.secondary)

                    Spacer()

                    // Games loading progress
                    if vm.isLoadingGames {
                        HStack(spacing: 6) {
                            ProgressView(value: vm.gamesLoadProgress)
                                .frame(width: 60)
                                .tint(.blue)
                            Text("Carico giochi…")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                    }

                    Spacer()

                    Menu {
                        ForEach(SortOrder.allCases) { order in
                            Button {
                                vm.sortOrder = order
                            } label: {
                                if vm.sortOrder == order {
                                    Label(order.rawValue, systemImage: "checkmark")
                                } else {
                                    Text(order.rawValue)
                                }
                            }
                        }
                    } label: {
                        Label("Ordina", systemImage: "arrow.up.arrow.down")
                            .font(.footnote)
                            .labelStyle(.iconOnly)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 8)

                // Main grid
                if vm.isLoading && vm.videos.isEmpty {
                    Spacer()
                    ProgressView("Caricamento…")
                    Spacer()
                } else if let err = vm.loadError {
                    Spacer()
                    ContentUnavailableView {
                        Label("Errore", systemImage: "exclamationmark.triangle")
                    } description: {
                        Text(err)
                    } actions: {
                        Button("Riprova") { Task { await vm.refresh() } }
                    }
                    Spacer()
                } else if vm.filteredVideos.isEmpty {
                    Spacer()
                    ContentUnavailableView.search(text: vm.searchText.isEmpty ? "nessuna clip" : vm.searchText)
                    Spacer()
                } else {
                    ScrollView {
                        LazyVGrid(columns: columns, spacing: 12) {
                            ForEach(vm.filteredVideos) { video in
                                VideoCardView(
                                    video: video,
                                    thumbnailURL: api.thumbnailURL(for: video.videoId)
                                )
                                .onTapGesture { selectedVideo = video }
                                .contextMenu {
                                    Button {
                                        gamePickerVideo = video
                                    } label: {
                                        Label(
                                            video.game == nil ? "Imposta gioco" : "Cambia gioco",
                                            systemImage: "gamecontroller"
                                        )
                                    }
                                }
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.bottom, 16)
                    }
                    .refreshable { await vm.refresh() }
                }
            }
            .navigationTitle("Fireshare")
            .navigationBarTitleDisplayMode(.inline)
            .searchable(text: $vm.searchText, prompt: "Cerca clip…")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showSettings = true } label: {
                        Image(systemName: "gearshape")
                    }
                }
            }
            .fullScreenCover(item: $selectedVideo) { video in
                VideoPlayerView(video: video)
            }
            .sheet(item: $gamePickerVideo) { video in
                GamePickerSheet(video: video)
                    .environmentObject(vm)
            }
            .sheet(isPresented: $showSettings) {
                SettingsView()
            }
        }
    }
}
