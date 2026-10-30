import AVFoundation
import Foundation

/// Proxies AVFoundation video loading through URLSession to work around TLS
/// incompatibilities between AVFoundation's lower-level network stack and the server.
final class VideoResourceLoader: NSObject, AVAssetResourceLoaderDelegate, @unchecked Sendable {
    /// URL scheme used to intercept AVFoundation requests (must not be "https").
    static let scheme = "clipper-https"

    private let session: URLSession

    init(session: URLSession) {
        self.session = session
    }

    /// Rewrites an https:// URL to use the custom scheme so AVFoundation
    /// routes it through this loader.
    static func assetURL(from url: URL) -> URL {
        var comps = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        comps.scheme = scheme
        return comps.url!
    }

    // MARK: - AVAssetResourceLoaderDelegate

    nonisolated func resourceLoader(_ resourceLoader: AVAssetResourceLoader,
                                    shouldWaitForLoadingOfRequestedResource loadingRequest: AVAssetResourceLoadingRequest) -> Bool {
        guard let intercepted = loadingRequest.request.url,
              var comps = URLComponents(url: intercepted, resolvingAgainstBaseURL: false) else {
            print("[ResourceLoader] No URL in request")
            return false
        }
        comps.scheme = "https"
        guard let realURL = comps.url else { return false }

        print("[ResourceLoader] Intercepted: \(realURL)")
        Task { await self.fulfil(loadingRequest, url: realURL) }
        return true
    }

    // MARK: - Private

    private func fulfil(_ loadingRequest: AVAssetResourceLoadingRequest, url: URL) async {
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData

        // Explicitly attach cookies — automatic cookie matching may miss /uploads/ path.
        let cookies = HTTPCookieStorage.shared.cookies ?? []
        let cookieHeaders = HTTPCookie.requestHeaderFields(with: cookies)
        cookieHeaders.forEach { request.setValue($1, forHTTPHeaderField: $0) }

        // Forward the byte-range request from AVFoundation.
        if let dr = loadingRequest.dataRequest {
            let start = dr.requestedOffset
            if dr.requestsAllDataToEndOfResource {
                request.setValue("bytes=\(start)-", forHTTPHeaderField: "Range")
            } else {
                let end = start + Int64(dr.requestedLength) - 1
                request.setValue("bytes=\(start)-\(end)", forHTTPHeaderField: "Range")
            }
        }

        print("[ResourceLoader] Fetching: \(url) range=\(request.value(forHTTPHeaderField: "Range") ?? "none")")
        do {
            let (data, response) = try await session.data(for: request)
            guard !loadingRequest.isCancelled else { return }

            let http = response as! HTTPURLResponse
            print("[ResourceLoader] Response HTTP \(http.statusCode), \(data.count) bytes")

            if let info = loadingRequest.contentInformationRequest {
                info.contentType = http.value(forHTTPHeaderField: "Content-Type")
                info.isByteRangeAccessSupported = true
                if let rangeHeader = http.value(forHTTPHeaderField: "Content-Range"),
                   let total = rangeHeader.split(separator: "/").last.flatMap({ Int64($0) }) {
                    info.contentLength = total
                } else if let cl = http.value(forHTTPHeaderField: "Content-Length").flatMap(Int64.init) {
                    info.contentLength = cl
                }
                print("[ResourceLoader] ContentInfo: type=\(info.contentType ?? "nil") length=\(info.contentLength)")
            }

            loadingRequest.dataRequest?.respond(with: data)
            loadingRequest.finishLoading()
        } catch {
            print("[ResourceLoader] URLSession error: \(error)")
            if !loadingRequest.isCancelled {
                loadingRequest.finishLoading(with: error)
            }
        }
    }
}
