import SwiftUI

struct LoginView: View {
    @EnvironmentObject var vm: AppViewModel

    @State private var serverURL = KeychainService.serverURL ?? "https://your-server.example"
    @State private var username = KeychainService.username ?? "admin"
    @State private var password = KeychainService.password ?? ""
    @State private var isLoading = false
    @FocusState private var focus: Field?

    enum Field { case server, user, pass }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Spacer()

                // Logo / Header
                VStack(spacing: 12) {
                    Image(systemName: "play.rectangle.fill")
                        .font(.system(size: 64))
                        .foregroundStyle(.blue)
                    Text("Fireshare")
                        .font(.largeTitle.bold())
                    Text("Accedi al tuo server")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
                .padding(.bottom, 40)

                // Form
                VStack(spacing: 16) {
                    LabeledField(label: "Server URL", placeholder: "https://your-server.example",
                                 text: $serverURL, field: .server, focus: $focus)
                        .textContentType(.URL)
                        .keyboardType(.URL)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)

                    LabeledField(label: "Username", placeholder: "admin",
                                 text: $username, field: .user, focus: $focus)
                        .textContentType(.username)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)

                    LabeledField(label: "Password", placeholder: "••••••",
                                 text: $password, field: .pass, focus: $focus, secure: true)
                        .textContentType(.password)
                }
                .padding(.horizontal, 24)

                if let err = vm.authError {
                    Label(err, systemImage: "exclamationmark.circle.fill")
                        .foregroundStyle(.red)
                        .font(.footnote)
                        .padding(.top, 12)
                        .padding(.horizontal, 24)
                }

                Button(action: login) {
                    Group {
                        if isLoading {
                            ProgressView().tint(.white)
                        } else {
                            Text("Accedi")
                                .fontWeight(.semibold)
                        }
                    }
                    .frame(maxWidth: .infinity)
                    .frame(height: 50)
                    .background(.blue)
                    .foregroundStyle(.white)
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                }
                .padding(.horizontal, 24)
                .padding(.top, 24)
                .disabled(isLoading || serverURL.isEmpty || username.isEmpty || password.isEmpty)

                Spacer()
                Spacer()
            }
            .navigationBarHidden(true)
        }
    }

    private func login() {
        focus = nil
        isLoading = true
        Task {
            await vm.login(serverURL: serverURL, username: username, password: password)
            isLoading = false
        }
    }
}

private struct LabeledField: View {
    let label: String
    let placeholder: String
    @Binding var text: String
    let field: LoginView.Field
    @FocusState.Binding var focus: LoginView.Field?
    var secure = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label)
                .font(.caption.weight(.medium))
                .foregroundStyle(.secondary)

            Group {
                if secure {
                    SecureField(placeholder, text: $text)
                } else {
                    TextField(placeholder, text: $text)
                }
            }
            .focused($focus, equals: field)
            .padding(12)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 10))
        }
    }
}
