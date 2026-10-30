import SwiftUI
import AVKit

struct VideoPlayerView: View {
    let video: Video
    let api = FireshareAPI.shared

    @Environment(\.dismiss) private var dismiss
    @State private var player: AVPlayer?
    @State private var playerError: String?
    @State private var observation: NSKeyValueObservation?
    @State private var resourceLoader: VideoResourceLoader?

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.black.ignoresSafeArea()

            if let err = playerError {
                VStack(spacing: 12) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.largeTitle)
                        .foregroundStyle(.yellow)
                    Text("Errore riproduzione")
                        .font(.headline)
                        .foregroundStyle(.white)
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.7))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 32)
                    Text(api.videoURL(for: video).absoluteString)
                        .font(.caption2)
                        .foregroundStyle(.white.opacity(0.5))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 32)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let player {
                VideoPlayer(player: player)
                    .ignoresSafeArea()
            } else {
                ProgressView()
                    .tint(.white)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }

            Button {
                player?.pause()
                dismiss()
            } label: {
                Image(systemName: "xmark.circle.fill")
                    .font(.title)
                    .symbolRenderingMode(.palette)
                    .foregroundStyle(.white, .black.opacity(0.5))
            }
            .padding(.top, 60)
            .padding(.leading, 20)
        }
        .onAppear { setupPlayer() }
        .onDisappear { teardownPlayer() }
        .statusBarHidden()
    }

    private func setupPlayer() {
        let httpsURL = api.videoURL(for: video)
        print("[VideoPlayer] URL: \(httpsURL)")

        // Route through URLSession via resource loader to bypass AVFoundation TLS issues.
        let loader = VideoResourceLoader(session: api.session)
        resourceLoader = loader

        let assetURL = VideoResourceLoader.assetURL(from: httpsURL)
        print("[VideoPlayer] Asset URL: \(assetURL)")
        let asset = AVURLAsset(url: assetURL)
        asset.resourceLoader.setDelegate(loader, queue: .global(qos: .userInitiated))

        let item = AVPlayerItem(asset: asset)
        observation = item.observe(\.status, options: [.new]) { item, _ in
            if item.status == .failed {
                let msg = item.error?.localizedDescription ?? "Errore sconosciuto"
                print("[VideoPlayer] Failed: \(item.error as Any)")
                DispatchQueue.main.async { self.playerError = msg }
            }
        }
        let p = AVPlayer(playerItem: item)
        p.play()
        player = p
    }

    private func teardownPlayer() {
        observation?.invalidate()
        observation = nil
        player?.pause()
        player?.replaceCurrentItem(with: nil)
        player = nil
        resourceLoader = nil
    }
}
