import Foundation

struct Game: Identifiable, Codable, Equatable {
    let id: Int
    let name: String
    let steamgriddbId: Int
    let releaseDate: String?
    let heroUrl: String?
    let iconUrl: String?
    let logoUrl: String?

    enum CodingKeys: String, CodingKey {
        case id, name
        case steamgriddbId = "steamgriddb_id"
        case releaseDate = "release_date"
        case heroUrl = "hero_url"
        case iconUrl = "icon_url"
        case logoUrl = "logo_url"
    }
}
