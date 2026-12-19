import Foundation

/// Stores each list's row limit for the session.
final class ListExpansion: ObservableObject {
    @Published private var pageLimits: [String: Int] = [:]

    /// Return the total row limit for this list, or zero for the initial limit.
    func pageLimit(for key: String) -> Int { pageLimits[key] ?? 0 }

    func setPageLimit(_ limit: Int, for key: String) { pageLimits[key] = limit }
}
