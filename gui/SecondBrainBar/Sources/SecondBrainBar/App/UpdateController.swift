import AppKit
import Sparkle

/// Starts Sparkle and coordinates backend shutdown when an update is ready to install.
@MainActor
final class UpdateController: NSObject, ObservableObject, SPUUpdaterDelegate {
    @Published private(set) var sparkle: SPUStandardUpdaterController?
    private var extracting = false
    private var staged = false

    // Sparkle's installer runs separately. Once extraction starts, a normal Quit can
    // trigger installation even if the user dismissed the restart prompt.
    var requiresSafeQuit: Bool { extracting || staged }

    func start() {
        guard Bundle.main.object(forInfoDictionaryKey: "SUFeedURL") != nil,
              let key = Bundle.main.object(forInfoDictionaryKey: "SUPublicEDKey") as? String,
              Data(base64Encoded: key)?.count == 32 else { return }
        sparkle = SPUStandardUpdaterController(startingUpdater: true, updaterDelegate: self, userDriverDelegate: nil)
    }

    func prepareForInstallation(backend: BackendProcess, store: PipelineStore?, intake: DropIntake) async throws {
        guard try await backend.canReplaceBundle() else {
            throw BackendError(message: "Close other copies of Second Brain and stop CLI and MCP clients, then quit again.")
        }
        guard backend.isRunning else { return }
        guard let store else { throw BackendError(message: "Wait for Second Brain to finish starting.") }
        try await store.withIdlePipeline {
            guard !intake.isAdding, ProviderLoginSession.active == nil else {
                throw BackendError(message: "Finish adding files or signing in, then try again.")
            }
            store.setWindowVisible(false)
            try await backend.stopForUpdate()
        }
    }

    func updater(_ updater: SPUUpdater, willExtractUpdate item: SUAppcastItem) {
        extracting = true
    }

    func updater(_ updater: SPUUpdater, willInstallUpdateOnQuit item: SUAppcastItem,
                 immediateInstallationBlock install: @escaping () -> Void) -> Bool {
        staged = true
        return false // Let Sparkle keep scheduling checks while it waits for the app to quit.
    }

    func updater(_ updater: SPUUpdater, willInstallUpdate item: SUAppcastItem) {
        staged = true
    }

    func updater(_ updater: SPUUpdater, userDidMake choice: SPUUserUpdateChoice,
                 forUpdate item: SUAppcastItem, state: SPUUserUpdateState) {
        if choice == .skip {
            extracting = false
            staged = false
        }
    }

    func updater(_ updater: SPUUpdater, didAbortWithError error: Error) {
        // A previous update can still be waiting for Quit when a later check fails.
        extracting = false
    }
}
