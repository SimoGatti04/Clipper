import SwiftUI

struct SettingsView: View {
    @EnvironmentObject var vm: AppViewModel
    @Environment(\.dismiss) private var dismiss
    @State private var showLogoutConfirm = false

    var body: some View {
        NavigationStack {
            Form {
                Section("Server") {
                    if let url = KeychainService.serverURL {
                        LabeledContent("URL", value: url)
                    }
                    if let user = KeychainService.username {
                        LabeledContent("Utente", value: user)
                    }
                }

                Section("Libreria") {
                    LabeledContent("Video totali", value: "\(vm.videos.count)")
                    LabeledContent("Giochi", value: "\(vm.games.count)")
                }

                Section {
                    Button("Aggiorna libreria") {
                        Task { await vm.refresh() }
                        dismiss()
                    }

                    Button("Svuota cache giochi") {
                        vm.clearGameCache()
                    }
                }

                Section {
                    Button("Logout", role: .destructive) {
                        showLogoutConfirm = true
                    }
                }
            }
            .navigationTitle("Impostazioni")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Fine") { dismiss() }
                }
            }
            .confirmationDialog("Logout", isPresented: $showLogoutConfirm, titleVisibility: .visible) {
                Button("Esci", role: .destructive) {
                    dismiss()
                    vm.logout()
                }
            } message: {
                Text("Verrai disconnesso dal server Fireshare.")
            }
        }
    }
}
