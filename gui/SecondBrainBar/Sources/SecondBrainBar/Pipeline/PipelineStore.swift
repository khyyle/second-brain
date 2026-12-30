import Foundation
import Combine
import Darwin

/// Tracks parse, triage, and build progress independently in each desktop snapshot.
@MainActor
final class PipelineStore: ObservableObject {
    @Published private(set) var state: AppState?
    @Published private(set) var triageStatus: TriageStatus? {
        didSet { if triageStatus?.error != oldValue?.error { dismissedTriageError = nil } }
    }
    @Published private(set) var buildStatus: PipelineStatus?
    @Published private(set) var imports: [ImportFile] = []
    @Published private(set) var triage: [TriageRow] = []
    @Published private(set) var lastBuild: BuildRun?
    @Published private(set) var groupingPlan: ClusterPlan?
    @Published private(set) var buildActions: [BuildLogEntry] = []
    @Published private(set) var compilationProvider = ""
    @Published private(set) var compilationModel = ""
    @Published private(set) var buildModels = BuildModels.loading
    @Published var inferenceStatus: InferenceStatusResponse?
    @Published private(set) var connected = false
    @Published private(set) var connectionError: String? {
        didSet { if oldValue != connectionError { connectionErrorDismissed = false } }
    }
    @Published private var connectionErrorDismissed = false
    @Published var actionError: String?
    @Published private var removingSources: Set<String> = []
    @Published private var dismissedBuild: String?
    @Published private var dismissedTriageError: String?
    let api: BackendClient
    private let backendStartup: Task<Void, Error>?
    private var updates: Task<Void, Never>?
    private var refreshing = false
    private var startingBuild = false
    private var buildModelsProvider = "" // The provider `buildModels` was read for.
    private static let dismissedKey = "dismissedJobOutcomes"

    /// - Parameter backendStartup: The app's launch of its own backend, when it makes one.
    ///   The panel can open before that settles.
    init(config: AppConfig, api: BackendClient? = nil, backendStartup: Task<Void, Error>? = nil) {
        self.api = api ?? BackendClient(config: config)
        self.backendStartup = backendStartup
        dismissedBuild = UserDefaults.standard.dictionary(forKey: Self.dismissedKey)?["compile"] as? String
    }

    deinit { updates?.cancel() }

    func setWindowVisible(_ visible: Bool) {
        if !visible { updates?.cancel(); updates = nil; return }
        guard updates == nil else { return }
        let api = self.api
        let backendStartup = self.backendStartup
        updates = Task { [weak self] in
            // Asking before the backend listens would report a refused connection as a failure.
            do { _ = try await backendStartup?.value }
            catch {
                // Preserve the startup failure rather than replacing it with a snapshot-request error.
                self?.connectionFailed(error)
                return
            }
            var retrySeconds: UInt64 = 1
            while !Task.isCancelled {
                do {
                    try await api.receiveSnapshots { [weak self] snapshot in
                        self?.apply(snapshot)
                        retrySeconds = 1
                    }
                } catch {
                    guard !Task.isCancelled else { return }
                    self?.connectionFailed(error)
                }
                do { try await Task.sleep(nanoseconds: retrySeconds * 1_000_000_000) }
                catch { return }
                retrySeconds = min(retrySeconds * 2, 15)
            }
        }
    }

    private var triagePaths: Set<String> {
        var paths = Set(state?.pendingTriage ?? [])
        if let current = triageStatus?.current_source { paths.insert(current) }
        return paths
    }
    var ingestQueueCount: Int {
        imports.lazy.filter { $0.status == "pending" || $0.status == "processing" }.count + triagePaths.count
    }
    var triageQueue: [QueueItem] {
        let current = triageStatus?.current_source
        let started = backendDate(triageStatus?.started_at)
        return triagePaths.sorted().map { path in
            QueueItem(id: path, displayName: (path as NSString).lastPathComponent,
                      state: path == current ? .triaging : .waiting, since: path == current ? started : nil)
        }
    }
    var isCompiling: Bool { buildStatus?.phase == "compile" }
    var isGrouping: Bool { buildStatus?.phase == "cluster" }
    var locked: Bool { buildStatus != nil }
    var stagedForBuild: [StagedSource] { (state?.staged ?? []).filter { $0.deferReason == nil && !isRemoving($0.id) } }
    var setAside: [StagedSource] { (state?.staged ?? []).filter { $0.deferReason != nil && !isRemoving($0.id) } }
    var builtCount: Int { state?.builtCount ?? 0 }
    var skippedCount: Int { state?.skippedCount ?? 0 }
    var stateStamp: String { state?.generatedAt ?? "" }
    var stale: Bool { state?.stale ?? false }
    var hasState: Bool { state != nil }
    /// No snapshot has arrived and nothing has failed. Every tab lists what a snapshot
    /// holds, so an empty list shown now would claim something not yet known.
    var awaitingFirstSnapshot: Bool { state == nil && connectionError == nil }
    var buildingSources: Set<String> { Set(buildProgress?.currentSources ?? []) }
    var buildProgress: PipelineStatus? { isCompiling ? buildStatus : nil }
    var estimatedCostUSD: Double? { state?.estimatedCostUSD }
    /// Retries of the same failure stay silent until the error changes or the connection recovers.
    var connectionNotice: String? { connectionErrorDismissed ? nil : connectionError }
    func dismissConnectionError() { connectionErrorDismissed = true }
    /// A saved model the connected provider still offers. Assumed usable until the first read lands.
    var hasBuildModel: Bool {
        switch buildModels {
        case .loading: return !compilationModel.isEmpty
        case .available(let models): return models.contains { $0.id == compilationModel }
        case .disconnected, .failed: return false
        }
    }
    var triageNotice: String? {
        guard let error = triageStatus?.error, !error.isEmpty, error != dismissedTriageError else { return nil }
        return error
    }
    func dismissTriageError() { dismissedTriageError = triageStatus?.error }
    func isRemoving(_ path: String) -> Bool { removingSources.contains(path) }

    /// Hold the vault's update lock from the idle check through backend shutdown.
    func withIdlePipeline(_ shutdown: () async throws -> Void) async throws {
        // Workers take a shared lock when starting work. The exclusive lock closes the
        // gap where a watched file could arrive after the backend reports it's idle.
        let path = api.config.vaultRoot.appending(path: ".backend/locks/update.lock").path
        let fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { throw BackendError(message: "Couldn’t open the vault’s update lock.") }
        defer { close(fd) }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            throw BackendError(message: "The vault is busy. Wait for the current operation to finish.")
        }
        struct Readiness: Decodable { let ready: Bool; let reason: String }
        let status: Readiness = try await api.request("/update-readiness", timeout: 5)
        guard status.ready else { throw BackendError(message: status.reason) }
        guard !startingBuild, removingSources.isEmpty else {
            throw BackendError(message: "Wait for the current library change to finish.")
        }
        try await shutdown()
    }

    func refreshNow() async {
        guard !refreshing else { return }
        refreshing = true
        defer { refreshing = false }
        do { apply(try await api.request("/desktop-state")) }
        catch { connectionFailed(error) }
    }

    /// The last snapshot stays on screen; only what it can no longer vouch for is cleared.
    private func connectionFailed(_ error: Error) {
        connected = false
        inferenceStatus = nil
        connectionError = error.localizedDescription
    }

    private func apply(_ snapshot: DesktopSnapshot) {
        let builds = snapshot.jobs.filter { $0.job.kind == "build" || $0.job.kind == "preview" }
        let active = builds.filter { $0.job.isActive }
        buildStatus = (active.first { $0.job.status == "running" } ?? active.last).map(PipelineStatus.init)
        lastBuild = builds.first { !$0.job.isActive }?.job.buildRun
        imports = snapshot.imports
        triage = snapshot.triage.filter(\.available).compactMap(\.row)
        triageStatus = snapshot.triage_status
        groupingPlan = snapshot.grouping_plan
        buildActions = snapshot.build_actions.compactMap(\.entry)
        compilationProvider = snapshot.compilation_provider
        // With no provider chosen there are no models to read, only Settings to open.
        if compilationProvider.isEmpty { buildModels = .disconnected }
        compilationModel = snapshot.compilation_model
        inferenceStatus = snapshot.inference
        state = snapshot.state
        connected = true
        connectionError = nil
    }

    func perform(_ operation: @escaping () async throws -> Void) {
        actionError = nil
        Task {
            do { try await operation(); await refreshNow() }
            catch { actionError = error.localizedDescription }
        }
    }

    func requestBuild() {
        guard !startingBuild else { return }
        startingBuild = true
        actionError = nil
        Task {
            defer { startingBuild = false }
            do { try await api.send("/builds", method: "POST", body: [:]); await refreshNow() }
            catch { actionError = error.localizedDescription }
        }
    }
    /// Reset the model list to `.loading` without starting a request.
    func forgetBuildModels() { buildModels = .loading }

    /// Fetch models for the selected provider. Keep the current list during a
    /// refresh of the same provider and discard replies for a different provider.
    func refreshBuildModels() async {
        let provider = compilationProvider
        guard !provider.isEmpty else {
            // Before the first snapshot there is nothing to say. After it, no provider is chosen.
            if hasState { buildModels = .disconnected }
            return
        }
        if provider != buildModelsProvider {
            buildModelsProvider = provider
            buildModels = .loading
        }
        struct Connection: Decodable { let connected: Bool }
        let read: BuildModels
        do {
            let models: [ModelChoiceResponse] = try await api.request("/providers/\(provider)/models")
            // A missing login and a connected account without models both list nothing.
            let connection: Connection? = models.isEmpty ? try await api.request("/providers/\(provider)/connection") : nil
            read = connection?.connected == false ? .disconnected : .available(models)
        } catch {
            guard !Task.isCancelled else { return }
            read = .failed(error.localizedDescription)
        }
        if provider == compilationProvider { buildModels = read }
    }

    func selectBuildModel(_ id: String) {
        let previous = compilationModel
        guard id != previous else { return }
        compilationModel = id // Show the choice at once; the next snapshot confirms it.
        actionError = nil
        Task {
            do {
                try await api.send("/settings", method: "PATCH", body: ["compilation": ["model": id]])
                await refreshNow()
            } catch {
                compilationModel = previous
                actionError = error.localizedDescription
            }
        }
    }

    func previewGrouping() { perform { try await self.api.send("/grouping-plan/preview", method: "POST") } }
    func requestStop(jobID: String) {
        perform { try await self.api.send("/jobs/\(jobID)/cancel", method: "POST") }
    }
    func retryIngestion(_ path: String) {
        perform { try await self.api.send("/imports/retry", method: "POST", body: ["file_path": path]) }
    }
    func setTriage(_ path: String, decision: String) {
        perform { try await self.api.send("/triage", method: "PATCH", body: ["raw_paths": [path], "decision": decision]) }
    }
    func recompile(_ path: String) {
        perform { try await self.api.send("/sources/recompile", method: "POST", body: ["raw_paths": [path]]) }
    }
    func removeStagedSource(_ path: String) { remove(path, endpoint: "/sources", parameter: "raw_path") }
    func removeDroppedSource(_ path: String) { remove(path, endpoint: "/imports", parameter: "file_path") }
    private func remove(_ path: String, endpoint: String, parameter: String) {
        guard !isRemoving(path) else { return }
        removingSources.insert(path)
        actionError = nil
        Task {
            defer { removingSources.remove(path) }
            do { try await api.send(endpoint, method: "DELETE", query: [parameter: path]); await refreshNow() }
            catch { actionError = error.localizedDescription }
        }
    }
    var buildNotice: BuildRun? {
        guard buildStatus == nil, let lastBuild, lastBuild.needsAttention,
              lastBuild.finishedAt != dismissedBuild else { return nil }
        return lastBuild
    }
    func dismiss(_ notice: BuildRun) {
        dismissedBuild = notice.finishedAt
        UserDefaults.standard.set(["compile": notice.finishedAt], forKey: Self.dismissedKey)
    }
}
