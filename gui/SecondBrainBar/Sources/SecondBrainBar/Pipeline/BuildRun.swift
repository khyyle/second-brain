/// The last build or preview outcome. Show the backend's reason as written.
struct BuildRun: Equatable {
    enum Outcome: String {
        case ok, partial, capped, failed, stopped
    }

    let outcome: Outcome
    let reason: String
    let finishedAt: String

    var needsAttention: Bool {
        switch outcome {
        case .partial, .capped, .failed: return true
        case .ok, .stopped: return false
        }
    }
}
