import Foundation

struct SteamGridGame: Identifiable, Codable {
    let id: Int
    let name: String
}

struct SteamGridAssets: Codable {
    let heroUrl: String?
    let logoUrl: String?
    let iconUrl: String?

    enum CodingKeys: String, CodingKey {
        case heroUrl = "hero_url"
        case logoUrl = "logo_url"
        case iconUrl = "icon_url"
    }
}
