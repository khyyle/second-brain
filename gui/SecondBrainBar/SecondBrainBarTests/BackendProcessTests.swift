import Darwin
import Foundation
import XCTest
@testable import SecondBrainBar

@MainActor
final class BackendProcessTests: XCTestCase {
    func testUpdateWaitsForAnotherClientUsingTheBundledExecutable() async throws {
        let launcher = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try Data().write(to: launcher)
        defer { try? FileManager.default.removeItem(at: launcher) }
        let backend = BackendProcess(launcher: launcher)
        let client = Process()
        client.executableURL = URL(fileURLWithPath: "/bin/sleep")
        client.arguments = ["20"]
        let handle = try FileHandle(forReadingFrom: launcher)
        client.standardInput = handle // Keep the file open in a separate process.
        try client.run()
        defer { if client.isRunning { client.terminate() } }
        try handle.close()
        let busy = try await backend.canReplaceBundle()
        XCTAssertFalse(busy)
        XCTAssertTrue(client.isRunning)
        client.terminate()
        client.waitUntilExit()
        let idle = try await backend.canReplaceBundle()
        XCTAssertTrue(idle)
    }

    func testMissingBackendSaysHowToReinstallIt() async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let missing = directory.appending(path: "Contents/MacOS/second-brain")
        let link = directory.appending(path: "backend-link")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: missing)
        for launcher in [missing, link] {
            let backend = BackendProcess(launcher: launcher)
            do {
                try await backend.connectOrStart(config: AppConfig(vaultRoot: directory))
                XCTFail("A missing backend must not report ready.")
            } catch let error as BackendError {
                XCTAssertEqual(error.message, "The backend is missing. Quit Second Brain and reinstall it.")
            }
        }
    }

    func testNonExecutableBackendDoesNotPrescribeReinstallation() async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let launcher = directory.appending(path: "backend.sh")
        try "#!/bin/sh\nexit 0\n".write(to: launcher, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: launcher.path)
        let backend = BackendProcess(launcher: launcher)
        do {
            try await backend.connectOrStart(config: AppConfig(vaultRoot: directory))
            XCTFail("A non-executable backend must not report ready.")
        } catch let error as BackendError {
            XCTAssertEqual(error.message, "Couldn't launch the backend: The backend file isn't executable.")
        }
    }

    func testBackendExitReportsUnavailableWithRecoveryAndLog() async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        let backend = BackendProcess(launcher: URL(fileURLWithPath: "/usr/bin/false"))
        do {
            try await backend.connectOrStart(config: AppConfig(vaultRoot: directory))
            XCTFail("An exited backend must not report ready.")
        } catch let error as BackendError {
            let prefix = "Backend unavailable. Try quitting and reopening Second Brain. Log: "
            XCTAssertTrue(error.message.hasPrefix(prefix), error.message)
            if error.message.hasPrefix(prefix) {
                let logPath = String(error.message.dropFirst(prefix.count))
                XCTAssertTrue(FileManager.default.fileExists(atPath: logPath))
                try FileManager.default.removeItem(atPath: logPath)
            }
        }
    }

    func testCancelledStartupStopsItsChild() async throws {
        let directory = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let script = directory.appending(path: "backend.sh")
        try "#!/bin/sh\necho $$ > \"$SECOND_BRAIN_VAULT/child.pid\"\nexec /bin/sleep 30\n"
            .write(to: script, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: script.path)
        let backend = BackendProcess(launcher: script)
        defer { backend.stop() }
        let task = Task {
            try await backend.connectOrStart(config: AppConfig(vaultRoot: directory))
        }
        defer { task.cancel() }

        let pidFile = directory.appending(path: "child.pid")
        let deadline = Date().addingTimeInterval(5)
        while !FileManager.default.fileExists(atPath: pidFile.path), Date() < deadline {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        let pid = try XCTUnwrap(Int32(try String(contentsOf: pidFile, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)))
        XCTAssertEqual(kill(pid, 0), 0)

        task.cancel()
        do {
            try await task.value
            XCTFail("Cancelled startup must not report a ready backend.")
        } catch is CancellationError {
        }
        let stopDeadline = Date().addingTimeInterval(5)
        while kill(pid, 0) == 0, Date() < stopDeadline {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(kill(pid, 0), -1, "Startup cancellation left its child running.")
        XCTAssertEqual(errno, ESRCH)
    }
}
