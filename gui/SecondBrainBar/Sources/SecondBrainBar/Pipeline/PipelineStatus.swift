import Foundation

/// Presentation of one durable job's progress
struct PipelineStatus: Identifiable {
    let id: String
    let queued: Bool
    let stopRequested: Bool
    let kind: String
    let phase: String
    let current: Int
    let total: Int
    let startedAt: Date
    /// Nil when a build has reported progress but what it has spent is unknown.
    let costUSD: Double?
    let currentSources: [String]
    let currentStartedAt: Date?
    let currentCostUSD: Double?
    let currentActivity: String

    init(_ detail: JobDetail) {
        let job = detail.job, p = detail.progress
        id = job.id
        queued = job.status == "queued"
        stopRequested = job.cancel_requested
        kind = job.kind
        phase = (p.phase == "grouping" ? "cluster" : p.phase) ?? (job.kind == "preview" ? "cluster" : "compile")
        current = p.current ?? 0
        total = p.total ?? 0
        startedAt = backendDate(job.started_at ?? job.created_at) ?? Date()
        // Only a compile reports costs, and it always does: a missing one there is unknown.
        let reportsCost = p.phase == "compile"
        costUSD = p.cost_usd ?? (reportsCost ? nil : 0)
        currentSources = p.current_sources ?? []
        currentStartedAt = backendDate(p.current_started_at)
        currentCostUSD = p.current_cost_usd ?? (reportsCost ? nil : 0)
        currentActivity = job.status == "queued" ? "Queued" : p.current_activity ?? ""
    }

    /// Local display time derives from the server start timestamp, so reconnects
    /// and sleep do not reset it. No heartbeat or HTTP request advances the clock.
    func footerDetail(at now: Date) -> String {
        if queued { return kind == "preview" ? "Grouping queued" : "Build queued" }
        let verb = phase == "cluster" ? "Grouping" : "Building"
        var parts = [total > 0 ? "\(verb) \(min(current + 1, total))/\(total)" : verb]
        parts.append(formatElapsed(max(0, now.timeIntervalSince(startedAt))))
        if let costUSD {
            if costUSD > 0 { parts.append(String(format: "$%.2f", costUSD)) }
        } else {
            parts.append("cost unknown")
        }
        return parts.joined(separator: " · ")
    }
}
