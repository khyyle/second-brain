import AppKit
import Combine
import Sparkle

/// Starts Sparkle and coordinates backend shutdown when an update is ready to install.
@MainActor
final class UpdateController: NSObject, ObservableObject, SPUUpdaterDelegate {
    enum Phase { case idle, preparing, installOnQuit, ready, restarting }

    @Published private(set) var sparkle: SPUStandardUpdaterController?
    @Published private(set) var canCheckForUpdates = false
    @Published private(set) var phase = Phase.idle
    private var install: (() -> Void)?
    private var preferences: AnyCancellable?

    // Sparkle's installer runs separately. Once extraction starts, a normal Quit can
    // trigger installation even if the user dismissed the restart prompt.
    var requiresSafeQuit: Bool { phase != .idle }
    var showsRestart: Bool { phase == .ready || phase == .restarting }

    func start() {
        guard Bundle.main.object(forInfoDictionaryKey: "SUFeedURL") != nil,
              let key = Bundle.main.object(forInfoDictionaryKey: "SUPublicEDKey") as? String,
              Data(base64Encoded: key)?.count == 32 else { return }
        let controller = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: self, userDriverDelegate: nil)
        sparkle = controller
        let updater = controller.updater
        updater.publisher(for: \.canCheckForUpdates).assign(to: &$canCheckForUpdates)
        preferences = updater.publisher(for: \.automaticallyChecksForUpdates)
            .merge(with: updater.publisher(for: \.automaticallyDownloadsUpdates))
            .sink { [weak self] _ in self?.objectWillChange.send() }
    }

    func prepareForInstallation(backend: BackendProcess, store: PipelineStore?, intake: DropIntake) async throws {
        let busy = BackendError(message: "Close other copies of Second Brain and disconnect CLI or MCP clients, then try again.")
        guard try await backend.canReplaceBundle() else { throw busy }
        guard backend.isRunning else { return }
        guard let store else { throw BackendError(message: "Wait for Second Brain to finish starting.") }
        try await store.withIdlePipeline {
            guard !intake.isAdding, ProviderLoginSession.active?.isBusy != true else {
                throw BackendError(message: "Finish adding files or signing in, then try again.")
            }
            store.setWindowVisible(false)
            try await backend.stopForUpdate()
        }
        // A client can open the bundled executable while the workers shut down.
        guard try await backend.canReplaceBundle() else { throw busy }
    }

    func stage(_ install: @escaping () -> Void) {
        self.install = install
        phase = .ready
    }

    func restart() {
        guard phase == .ready, let install else { return }
        phase = .restarting
        install()
    }

    func installationDeferred() {
        // Sparkle lets us retry the same handler after AppKit cancels termination.
        if phase == .restarting, install != nil { phase = .ready }
    }

    func updater(_ updater: SPUUpdater, willExtractUpdate item: SUAppcastItem) {
        if phase == .idle { phase = .preparing }
    }

    func updater(_ updater: SPUUpdater, willInstallUpdateOnQuit item: SUAppcastItem,
                 immediateInstallationBlock install: @escaping () -> Void) -> Bool {
        stage(install)
        return true // Keep the restart handler alive. Sparkle still installs on normal quit.
    }

    func updater(_ updater: SPUUpdater, willInstallUpdate item: SUAppcastItem) {
        if install == nil { phase = .installOnQuit }
    }

    func updater(_ updater: SPUUpdater, userDidMake choice: SPUUserUpdateChoice,
                 forUpdate item: SUAppcastItem, state: SPUUserUpdateState) {
        if choice == .skip {
            install = nil
            phase = .idle
        } else if choice == .dismiss, state.stage == .installing {
            phase = .installOnQuit
        }
    }

    func updater(_ updater: SPUUpdater, didFinishUpdateCycleFor updateCheck: SPUUpdateCheck, error: Error?) {
        finishCycle(failed: error != nil)
    }

    func finishCycle(failed: Bool) {
        // Dismissing Sparkle's manual restart dialog leaves the installer waiting for Quit.
        install = nil
        if phase == .preparing && failed { phase = .idle }
        if phase != .idle { phase = .installOnQuit }
    }
}
