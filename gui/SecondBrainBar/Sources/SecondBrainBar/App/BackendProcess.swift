import Darwin
import Foundation

/// Connects to a development server, or owns one backend process for this app's lifetime.
/// An externally started backend is never stopped when the GUI quits.
@MainActor
final class BackendProcess {
    private let launcher: URL
    private var process: Process?
    private var output: FileHandle?

    init(launcher: URL = Bundle.main.bundleURL.appending(path: "Contents/MacOS/second-brain")) {
        self.launcher = launcher
    }

    func connectOrStart(config: AppConfig) async throws {
        let client = BackendClient(config: config)
        if (try? await client.send("/jobs", query: ["limit": "1"])) != nil { return }
        var isReady = false
        defer { if !isReady { stop() } }
        let child = Process()
        child.executableURL = launcher
        child.arguments = ["-m", "second_brain.django_config.server", "--no-reload"]
        child.currentDirectoryURL = launcher.deletingLastPathComponent()
        var env = ProcessInfo.processInfo.environment
        env["SECOND_BRAIN_VAULT"] = config.vaultRoot.path
        env["SECOND_BRAIN_PORT"] = String(config.port)
        env["PYTHON_DOTENV_DISABLED"] = "1"
        child.environment = env
        // Keep bootstrap diagnostics outside the vault until the backend creates it.
        let logs = FileManager.default.temporaryDirectory.appending(path: "second-brain-backend-\(UUID().uuidString).log")
        FileManager.default.createFile(atPath: logs.path, contents: nil, attributes: [.posixPermissions: 0o600])
        output = try FileHandle(forWritingTo: logs)
        child.standardOutput = output
        child.standardError = output
        do { try child.run() }
        catch {
            // Process.run can call non-executable files "missing". Check the target, following symlinks.
            if access(launcher.path, F_OK) == -1, errno == ENOENT {
                throw BackendError(message: "The backend is missing. Quit Second Brain and reinstall it.")
            }
            let reason = FileManager.default.isExecutableFile(atPath: launcher.path)
                ? error.localizedDescription : "The backend file isn't executable."
            throw BackendError(message: "Couldn't launch the backend: \(reason)")
        }
        process = child
        for _ in 0..<150 {
            if (try? await client.send("/jobs", query: ["limit": "1"])) != nil {
                isReady = true
                return
            }
            if !child.isRunning { break }
            try await Task.sleep(nanoseconds: 200_000_000)
        }
        // Nothing retries a failed launch, so the message has to say how to.
        throw BackendError(message: "Backend unavailable. Try quitting and reopening Second Brain. Log: \(logs.path)")
    }

    var isRunning: Bool { process?.isRunning == true }

    /// Check whether another app instance, CLI or MCP client is using this bundle.
    func canReplaceBundle() async throws -> Bool {
        let backendPID = isRunning ? process?.processIdentifier : nil
        guard let gui = Bundle.main.executableURL else { return false }
        let paths = [gui.path, launcher.path]
        return try await Task.detached {
            let check = Process(), output = Pipe()
            check.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
            check.arguments = ["-nP", "-t", "--"] + paths
            check.standardOutput = output
            try check.run()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            check.waitUntilExit()
            let pids = String(decoding: data, as: UTF8.self).split(separator: "\n").compactMap { pid_t($0) }
            // lsof returns 1 if either executable has no users, as when the backend has exited.
            guard (check.terminationStatus == 0 || (backendPID == nil && check.terminationStatus == 1)),
                  pids.contains(getpid()) else { return false }
            // The backend and its workers share a process group that we shut down together.
            return pids.allSatisfy { $0 == getpid() || getpgid($0) == backendPID }
        }.value
    }

    func stopForUpdate() async {
        let child = process
        stop()
        // Sparkle may relaunch immediately. Let the old workers release the vault first.
        if let child { await Task.detached { child.waitUntilExit() }.value }
    }

    func stop() {
        if process?.isRunning == true { process?.terminate() }
        process = nil
        try? output?.close()
        output = nil
    }
}
