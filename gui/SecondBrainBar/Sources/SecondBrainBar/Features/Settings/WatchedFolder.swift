import Foundation

/// Watched folder configuration returned by the backend.
struct WatchedFolder: Identifiable, Codable, Equatable {
    var name: String
    var path: String
    var enabled: Bool
    var file_types: [String]
    var force_parse_lane: String? = nil

    var id: String { name }
}

/// Source names for watched folders.
enum WatchedFolderNames {
    static let reservedNames: Set<String> = ["chatgpt", "documents"]

    /// Derive a source name from the folder URL, adding a numeric suffix
    /// if the name is reserved or appears in `existing`.
    static func uniqueName(for folderURL: URL, existing: [WatchedFolder]) -> String {
        let base = folderURL.lastPathComponent
            .lowercased()
            .replacingOccurrences(of: " ", with: "-")
            .filter { $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }
        let stem = base.isEmpty ? "folder" : base

        let taken = reservedNames.union(existing.map(\.name))
        if !taken.contains(stem) { return stem }
        var n = 2
        while taken.contains("\(stem)-\(n)") { n += 1 }
        return "\(stem)-\(n)"
    }
}
