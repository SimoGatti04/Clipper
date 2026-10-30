import Foundation

struct VideoInfo: Codable, Equatable {
    let title: String?
    let description: String?
    let duration: Int?
    let framerate: Double?
    let height: Int?
    let width: Int?
    let isPrivate: Bool?
    let has1080p: Bool?
    let has720p: Bool?
    let has480p: Bool?

    enum CodingKeys: String, CodingKey {
        case title, description, duration, framerate, height, width
        case isPrivate = "private"
        case has1080p = "has_1080p"
        case has720p = "has_720p"
        case has480p = "has_480p"
    }
}

struct Video: Identifiable, Codable, Equatable {
    let videoId: String
    let path: String
    let fileExtension: String
    let available: Bool
    let recordedAt: String?
    let viewCount: Int
    let info: VideoInfo
    var game: Game?

    var id: String { videoId }

    enum CodingKeys: String, CodingKey {
        case videoId = "video_id"
        case path
        case fileExtension = "extension"
        case available
        case recordedAt = "recorded_at"
        case viewCount = "view_count"
        case info
    }

    var filename: String {
        path.components(separatedBy: "/").last ?? path
    }

    var recordedDate: Date? {
        // Try ISO8601 with and without fractional seconds
        if let str = recordedAt {
            let iso = ISO8601DateFormatter()
            iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            if let d = iso.date(from: str) { return d }
            iso.formatOptions = [.withInternetDateTime]
            if let d = iso.date(from: str) { return d }
        }
        // Fallback: extract YYYY-MM-DD prefix from title (e.g. "2025-07-22_Rocket_League-...")
        guard let title = info.title,
              let range = title.range(of: #"^\d{4}-\d{2}-\d{2}"#, options: .regularExpression) else {
            return nil
        }
        return DateFormatter.yyyyMMdd.date(from: String(title[range]))
    }

    // Extracts everything after the date prefix from info.title (no suffix)
    // "2025-07-22_Rocket_League_Doppia_Parata-s2zfpq" → "Rocket_League_Doppia_Parata"
    var rawSlug: String? {
        guard let raw = info.title, !raw.isEmpty else { return nil }
        var s = raw
        if let r = s.range(of: #"-[A-Za-z0-9]{4,8}$"#, options: .regularExpression) {
            s = String(s[..<r.lowerBound])
        }
        if let r = s.range(of: #"^\d{4}-\d{2}-\d{2}_"#, options: .regularExpression) {
            s = String(s[r.upperBound...])
        }
        return s.isEmpty ? nil : s
    }

    // Human-readable title: strips date + game prefix, replaces underscores
    var displayTitle: String {
        guard var s = rawSlug else { return "Video" }
        if let g = game {
            let gameSlug = g.name.replacingOccurrences(of: " ", with: "_")
            if s.lowercased().hasPrefix(gameSlug.lowercased() + "_") {
                s = String(s.dropFirst(gameSlug.count + 1))
            } else if s.lowercased() == gameSlug.lowercased() {
                s = ""
            }
        }
        let title = s.replacingOccurrences(of: "_", with: " ").trimmingCharacters(in: .whitespaces)
        return title.isEmpty ? (game?.name ?? "Video") : title
    }

    // Try to match this video to a game using slug heuristics
    // Tries progressively shorter prefixes: "Rocket League Doppia Parata" → "Rocket League" ✓
    func matchGame(from games: [Game]) -> Game? {
        guard let slug = rawSlug else { return nil }
        let words = slug.components(separatedBy: "_")

        for length in stride(from: words.count, through: 1, by: -1) {
            let prefix = words.prefix(length).joined(separator: " ").lowercased()
            if let match = games.first(where: {
                let gn = $0.name.lowercased()
                return gn == prefix || gn.hasSuffix(" " + prefix) || gn.hasSuffix(prefix)
            }) {
                return match
            }
        }
        return nil
    }

    var durationText: String? {
        guard let d = info.duration, d > 0 else { return nil }
        if d >= 60 {
            return "\(d / 60):\(String(format: "%02d", d % 60))"
        }
        return "\(d)s"
    }

    var resolutionText: String? {
        guard let h = info.height else { return nil }
        return "\(h)p"
    }
}

struct VideosResponse: Codable {
    let videos: [Video]
}

private extension DateFormatter {
    static let yyyyMMdd: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f
    }()
}
