import Darwin
import XCTest
@testable import SecondBrainBar

final class PipelineStoreTests: XCTestCase {
    /// A vault no backend has started for: any request fails before reaching the network.
    private var unstartedVault: AppConfig {
        AppConfig(vaultRoot: FileManager.default.temporaryDirectory.appending(path: UUID().uuidString))
    }

    @MainActor
    func testUpdateHoldsOffNewWorkUntilShutdownAndReleasesOnFailure() async throws {
        var ready = false
        let harness = try APITestHarness { request in
            XCTAssertEqual(request.url?.path, "/v1/update-readiness")
            return (200, ["ready": ready, "reason": ready ? "" : "Import in progress."])
        }
        let locks = harness.config.vaultRoot.appending(path: ".backend/locks")
        try FileManager.default.createDirectory(at: locks, withIntermediateDirectories: true)
        let worker = open(locks.appending(path: "update.lock").path, O_RDWR | O_CREAT, 0o600)
        XCTAssertGreaterThanOrEqual(worker, 0)
        defer { close(worker) }
        let store = PipelineStore(config: harness.config, api: harness.client)
        do {
            try await store.withIdlePipeline { XCTFail("Must not shut down during an import") }
        } catch {
            XCTAssertEqual(error.localizedDescription, "Import in progress.")
        }
        XCTAssertEqual(flock(worker, LOCK_SH | LOCK_NB), 0)
        ready = true
        do {
            try await store.withIdlePipeline { XCTFail("Worker is starting work") }
        } catch is BackendError {}
        XCTAssertEqual(flock(worker, LOCK_UN), 0)
        var stopped = false
        try await store.withIdlePipeline {
            XCTAssertEqual(flock(worker, LOCK_SH | LOCK_NB), -1)
            XCTAssertEqual(errno, EWOULDBLOCK)
            stopped = true
        }
        XCTAssertTrue(stopped)
        XCTAssertEqual(flock(worker, LOCK_SH | LOCK_NB), 0)
    }

    @MainActor
    func testPanelLoadsQuietlyWhileItsBackendStartsThenReportsAFailedLoad() async throws {
        let (startupFinished, finishStartup) = AsyncStream<Void>.makeStream()
        let startup = Task<Void, Error> { for await _ in startupFinished { return } }
        let store = PipelineStore(config: unstartedVault, backendStartup: startup)
        var starting = true
        let earlyFailure = expectation(description: "No failure while the backend starts")
        earlyFailure.isInverted = true
        let failed = expectation(description: "A failed load after startup is reported")
        let observation = store.$connectionError.compactMap { $0 }.first().sink { _ in
            (starting ? earlyFailure : failed).fulfill()
        }
        defer { observation.cancel() }

        store.setWindowVisible(true)
        defer { store.setWindowVisible(false) }
        await fulfillment(of: [earlyFailure], timeout: 0.3)
        XCTAssertTrue(store.awaitingFirstSnapshot)
        XCTAssertNil(store.connectionNotice)

        starting = false
        finishStartup.yield()
        await fulfillment(of: [failed], timeout: 2)
        XCTAssertFalse(store.awaitingFirstSnapshot)
        XCTAssertEqual(store.connectionNotice, "The local backend hasn't started for this vault yet.")
    }

    @MainActor
    func testFailedBackendLaunchEndsLoadingWithItsReason() async throws {
        let reason = "Backend unavailable. Try quitting and reopening Second Brain. Log: backend.log"
        let startup = Task<Void, Error> { throw BackendError(message: reason) }
        let store = PipelineStore(config: unstartedVault, backendStartup: startup)
        XCTAssertTrue(store.awaitingFirstSnapshot)
        let failed = expectation(description: "Launch failure reported")
        let observation = store.$connectionError.compactMap { $0 }.first().sink { _ in failed.fulfill() }
        defer { observation.cancel() }

        store.setWindowVisible(true)
        defer { store.setWindowVisible(false) }
        await fulfillment(of: [failed], timeout: 2)
        XCTAssertFalse(store.awaitingFirstSnapshot)
        XCTAssertFalse(store.hasState)
        XCTAssertEqual(store.connectionNotice, reason)
    }

    @MainActor
    func testInferenceProgressAndFailuresFollowSnapshotsAndClearOnDisconnect() async throws {
        var phase = "downloading"
        var online = true
        let reason = "Model download failed."
        let harness = try APITestHarness { _ in
            if !online { return (503, ["detail": "Backend unavailable."]) }
            return (200, APIFixtures.desktop(workers: [
                "generation": NSNull(),
                "embedding": ["model": "nomic-embed-text", "phase": phase,
                              "completed": 3_000_000_000, "total": 6_000_000_000,
                              "error": phase == "error" ? reason as Any : NSNull()],
            ]))
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        let downloading = try XCTUnwrap(store.inferenceStatus?.worker_statuses["embedding"] ?? nil)
        XCTAssertEqual(downloading.phase, "downloading")
        XCTAssertEqual(downloading.completed, 3_000_000_000)
        XCTAssertEqual(downloading.total, 6_000_000_000)
        XCTAssertNil(store.inferenceStatus?.worker_statuses["generation"] ?? nil)

        phase = "ready"
        await store.refreshNow()
        XCTAssertEqual((store.inferenceStatus?.worker_statuses["embedding"] ?? nil)?.phase, "ready")
        phase = "error"
        await store.refreshNow()
        XCTAssertEqual((store.inferenceStatus?.worker_statuses["embedding"] ?? nil)?.error, reason)
        XCTAssertTrue(store.connected)
        XCTAssertNil(store.actionError)

        online = false
        await store.refreshNow()
        XCTAssertFalse(store.connected)
        XCTAssertNil(store.inferenceStatus)
        XCTAssertEqual(store.connectionError, "Backend unavailable.")
    }

    @MainActor
    func testDismissingConnectionErrorHidesOnlyConsecutiveRetries() async throws {
        let offline = "Backend unavailable."
        var failure: String? = offline
        let harness = try APITestHarness { _ -> (Int, Any) in
            if let failure { return (503, ["detail": failure]) }
            return (200, APIFixtures.desktop())
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        XCTAssertEqual(store.connectionNotice, offline)
        store.dismissConnectionError()
        await store.refreshNow()
        XCTAssertNil(store.connectionNotice)
        XCTAssertFalse(store.connected)

        failure = "Invalid response."
        await store.refreshNow()
        XCTAssertEqual(store.connectionNotice, failure)
        failure = offline
        await store.refreshNow()
        XCTAssertEqual(store.connectionNotice, offline)

        store.dismissConnectionError()
        failure = nil
        await store.refreshNow()
        XCTAssertTrue(store.connected)
        failure = offline
        await store.refreshNow()
        XCTAssertEqual(store.connectionNotice, offline)
    }

    @MainActor
    func testBuildRejectionShowsRequestReasonWithoutInventingAFailedJobAndClearsOnRetry() async throws {
        var reject = true
        let reason = "No anthropic credential is available in Keychain. Add it in Settings, then build again."
        let harness = try APITestHarness { request -> (Int, Any) in
            if request.url?.path == "/v1/builds" {
                if reject { return (409, ["detail": reason]) }
                return (202, APIFixtures.job(status: "queued"))
            }
            return (200, APIFixtures.desktop())
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        let rejected = expectation(description: "Build request rejected")
        let errorObservation = store.$actionError.compactMap { $0 }.sink { _ in rejected.fulfill() }
        store.requestBuild()
        await fulfillment(of: [rejected], timeout: 2)
        errorObservation.cancel()
        XCTAssertEqual(store.actionError, reason)
        XCTAssertNil(store.lastBuild)
        XCTAssertNil(store.buildStatus)

        reject = false
        let refreshed = expectation(description: "Accepted build refreshes state")
        let stateObservation = store.$connected.filter { $0 }.sink { _ in refreshed.fulfill() }
        defer { stateObservation.cancel() }
        store.requestBuild()
        XCTAssertNil(store.actionError)
        await fulfillment(of: [refreshed], timeout: 2)
        XCTAssertNil(store.actionError)
    }

    @MainActor
    func testTerminalSnapshotRemovesTheLiveTimerAndRetainsTheFailure() async throws {
        var running = true
        let harness = try APITestHarness { _ in
            (200, APIFixtures.desktop(jobs: [[
                "job": APIFixtures.job(status: running ? "running" : "failed", error: running ? "" : "Provider unavailable"),
                "progress": ["phase": "compile"],
            ]]))
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        XCTAssertTrue(store.isCompiling)
        running = false
        await store.refreshNow()
        XCTAssertNil(store.buildStatus)
        XCTAssertEqual(store.buildNotice?.reason, "Provider unavailable")
    }

    @MainActor
    func testConcurrentParseTriageAndBuildUseTheirOwnSources() async throws {
        var snapshot = APIFixtures.desktop(staged: ["documents/b.md"], jobs: [
            ["job": APIFixtures.job(), "progress": ["phase": "compile", "current_sources": ["documents/b.md"]]],
        ])
        var state = try XCTUnwrap(snapshot["state"] as? [String: Any])
        state["pending_triage"] = ["chatgpt/a.md", "chatgpt/next.md"]
        snapshot["state"] = state
        snapshot["imports"] = [APIFixtures.importFile(path: "/vault/drops/documents/c.pdf", status: "processing"),
                               APIFixtures.importFile(), APIFixtures.importFile(path: "/vault/drops/documents/b.md", status: "complete")]
        snapshot["triage_status"] = ["current_source": "chatgpt/a.md", "started_at": APIFixtures.timestamp, "error": NSNull()]
        let harness = try APITestHarness { _ in (200, snapshot) }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        XCTAssertTrue(store.connected)
        XCTAssertEqual(IngestQueue.queue(imports: store.imports).map(\.state), [.processing, .waiting])
        XCTAssertEqual(store.triageQueue.map(\.state), [.triaging, .waiting])
        XCTAssertEqual(store.ingestQueueCount, 4) // Two imports and two chats, including the active chat only once.
        XCTAssertEqual(store.triageQueue.first?.since, backendDate(APIFixtures.timestamp))
        XCTAssertEqual(store.buildingSources, ["documents/b.md"])

        snapshot["imports"] = [APIFixtures.importFile()]
        snapshot["triage_status"] = NSNull()
        snapshot["jobs"] = [["job": APIFixtures.job(kind: "index"), "progress": ["phase": "index"]]]
        await store.refreshNow()
        XCTAssertEqual(IngestQueue.queue(imports: store.imports).map(\.state), [.waiting])
        XCTAssertEqual(store.triageQueue.map(\.state), [.waiting, .waiting])
        XCTAssertEqual(store.ingestQueueCount, 3)
        XCTAssertFalse(store.locked)
        XCTAssertNil(store.buildStatus)

        state["pending_triage"] = []
        state["needs_review"] = 2
        snapshot["state"] = state
        snapshot["imports"] = ["complete", "duplicate", "failed"].map { APIFixtures.importFile(status: $0) }
        await store.refreshNow()
        XCTAssertEqual(store.ingestQueueCount, 0)
    }

    @MainActor
    func testTriageErrorSurvivesRefreshUntilDismissedAndCanRecurAfterRecovery() async throws {
        var error: String? = "Local model unavailable."
        let harness = try APITestHarness { _ in
            var snapshot = APIFixtures.desktop()
            snapshot["triage_status"] = ["current_source": NSNull(), "started_at": NSNull(), "error": error as Any]
            return (200, snapshot)
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        XCTAssertEqual(store.triageNotice, error)
        XCTAssertTrue(store.triageQueue.isEmpty)
        store.dismissTriageError()
        await store.refreshNow()
        XCTAssertNil(store.triageNotice)
        error = nil
        await store.refreshNow()
        error = "Local model unavailable."
        await store.refreshNow()
        XCTAssertEqual(store.triageNotice, error)
    }

    @MainActor
    func testStopCannotRetargetABuildThatStartedAfterTheClick() async throws {
        let cancelled = expectation(description: "Cancel sent for the original build")
        var runningID = "first-build"
        let harness = try APITestHarness { request -> (Int, Any) in
            if request.httpMethod == "POST" {
                XCTAssertEqual(request.url?.path, "/v1/jobs/first-build/cancel")
                cancelled.fulfill()
                return (204, NSNull())
            }
            return (200, APIFixtures.desktop(jobs: [
                ["job": APIFixtures.job(id: runningID), "progress": ["phase": "compile"]],
            ]))
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        let clicked = try XCTUnwrap(store.buildStatus)
        runningID = "next-build"
        await store.refreshNow()
        XCTAssertEqual(store.buildStatus?.id, "next-build")
        store.requestStop(jobID: clicked.id)
        await fulfillment(of: [cancelled], timeout: 2)
    }

    @MainActor
    func testRetrySendsTheFailedFilePathAndRefreshesItsState() async throws {
        let path = "/vault/drops/documents/needs repair.pdf"
        var status = "failed"
        let harness = try APITestHarness { request -> (Int, Any) in
            if request.httpMethod == "POST" {
                XCTAssertEqual(request.url?.path, "/v1/imports/retry")
                let json: Any
                if let data = request.httpBody { json = try JSONSerialization.jsonObject(with: data) }
                else {
                    let stream = try XCTUnwrap(request.httpBodyStream)
                    stream.open(); defer { stream.close() }
                    json = try JSONSerialization.jsonObject(with: stream)
                }
                XCTAssertEqual(json as? [String: String], ["file_path": path])
                status = "pending"
                return (202, APIFixtures.importFile(path: path, status: status))
            }
            XCTAssertEqual(request.url?.path, "/v1/desktop-state")
            var snapshot = APIFixtures.desktop()
            snapshot["imports"] = [APIFixtures.importFile(path: path, status: status,
                                                        error: status == "failed" ? "Invalid PDF." : nil)]
            return (200, snapshot)
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        XCTAssertEqual(store.imports.first?.status, "failed")
        let requeued = expectation(description: "File is waiting again")
        let observation = store.$imports.filter { $0.first?.status == "pending" }.first().sink { _ in requeued.fulfill() }
        defer { observation.cancel() }
        store.retryIngestion(path)
        await fulfillment(of: [requeued], timeout: 2)
    }

    @MainActor
    func testFailedRemovalRestoresSourceAndShowsBackendReason() async throws {
        let harness = try APITestHarness { request in
            if request.httpMethod == "DELETE" { return (409, ["detail": "A build is using this source."]) }
            XCTAssertEqual(request.url!.path, "/v1/desktop-state")
            return (200, APIFixtures.desktop(staged: ["documents/a.md"]))
        }
        let store = PipelineStore(config: harness.config, api: harness.client)
        await store.refreshNow()
        let failed = expectation(description: "API error surfaced")
        let observation = store.$actionError.compactMap { $0 }.sink { _ in failed.fulfill() }
        defer { observation.cancel() }
        store.removeStagedSource("documents/a.md")
        XCTAssertTrue(store.stagedForBuild.isEmpty)
        await fulfillment(of: [failed], timeout: 2)
        XCTAssertEqual(store.stagedForBuild.count, 1)
        XCTAssertEqual(store.actionError, "A build is using this source.")
    }
}
