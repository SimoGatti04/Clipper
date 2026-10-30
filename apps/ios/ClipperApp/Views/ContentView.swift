import SwiftUI

struct ContentView: View {
    @EnvironmentObject var vm: AppViewModel
    @State private var didAttemptAutoLogin = false

    var body: some View {
        Group {
            if vm.isAuthenticated {
                TabView {
                    VideoGridView()
                        .tabItem { Label("Clip", systemImage: "film") }
                    GamesGridView()
                        .tabItem { Label("Giochi", systemImage: "gamecontroller") }
                }
            } else {
                LoginView()
            }
        }
        .task {
            guard !didAttemptAutoLogin else { return }
            didAttemptAutoLogin = true
            await vm.tryAutoLogin()
        }
    }
}
