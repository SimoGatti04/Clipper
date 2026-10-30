import SwiftUI

struct GameFilterBar: View {
    let games: [Game]
    @Binding var selectedGameId: Int?
    let api = FireshareAPI.shared

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ChipButton(label: "Tutti", isSelected: selectedGameId == nil) {
                    selectedGameId = nil
                }

                ForEach(games) { game in
                    ChipButton(
                        label: game.name,
                        iconURL: game.iconUrl.flatMap { api.absoluteURL(for: $0) },
                        isSelected: selectedGameId == game.id
                    ) {
                        selectedGameId = selectedGameId == game.id ? nil : game.id
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
        }
    }
}

private struct ChipButton: View {
    let label: String
    var iconURL: URL? = nil
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                if let url = iconURL {
                    AsyncImage(url: url) { img in
                        img.resizable().scaledToFit()
                    } placeholder: {
                        Color.clear
                    }
                    .frame(width: 18, height: 18)
                    .clipShape(RoundedRectangle(cornerRadius: 4))
                }
                Text(label)
                    .font(.subheadline.weight(isSelected ? .semibold : .regular))
                    .lineLimit(1)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(isSelected ? Color.blue : Color(.secondarySystemBackground))
            .foregroundStyle(isSelected ? .white : .primary)
            .clipShape(Capsule())
        }
        .buttonStyle(.plain)
        .animation(.easeInOut(duration: 0.15), value: isSelected)
    }
}
