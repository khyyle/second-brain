import SwiftUI
import AppKit

/// API-backed preferences and integrations. Sign-in takes effect at once; the rest waits for Save.
struct SettingsView: View {
    let onClose: () -> Void
    @EnvironmentObject private var store: PipelineStore
    @EnvironmentObject private var updates: UpdateController
    // Sparkle treats a saved preference as an answer to its consent prompt.
    // Leave each value nil until the user changes that switch.
    @State private var checkAutomatically: Bool?
    @State private var installAutomatically: Bool?
    @State private var confirmingRestart = false

    @State private var catalog: ApplicationCatalog?
    @State private var provider = ""
    @State private var triageEnabled = true
    @State private var triageProfile = ""
    @State private var costCap = ""
    @State private var watched: [WatchedFolder] = []
    @State private var connectStatus: [String: ConnectStatus] = [:]
    @State private var connectError: String?
    @State private var checkingInference = false
    @State private var original: (PreferencesResponse, [WatchedFolder])?
    private var loaded: Bool { original != nil }
    @State private var saving = false
    @State private var errorMessage: String?
    private var api: BackendClient { store.api }

    private var hasUnsavedChanges: Bool {
        guard let (preferences, folders) = original else { return false }
        let cap = preferences.compilation.max_cost_per_build_usd
        return checkAutomatically != nil || installAutomatically != nil || watched != folders
            || provider != preferences.compilation.provider || costCap != (cap > 0 ? String(cap) : "")
            || triageEnabled != preferences.triage.enabled || triageProfile != preferences.triage.profile
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if !loaded {
                unavailable
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) { groups }
                        .padding(.bottom, 2)
                }
                .frame(maxHeight: 384)
            }
            footer
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .contentShape(Rectangle())
        .onTapGesture { NSApp.keyWindow?.makeFirstResponder(nil) }
        .onAppear(perform: load)
        .disabled(saving)
        .alert("Couldn't update settings", isPresented: Binding(
            get: { errorMessage != nil }, set: { if !$0 { errorMessage = nil } }
        )) { Button("OK", role: .cancel) {} } message: { Text(errorMessage ?? "") }
    }

    private var header: some View {
        HStack(spacing: 7) {
            Image(systemName: "gearshape.fill")
                .font(.system(size: 11))
                .foregroundStyle(Theme.Colors.textSecondary)
            Text("Settings")
                .font(Theme.Font.body(13, weight: .semibold))
                .foregroundStyle(Theme.Colors.textPrimary)
        }
    }

    private var unavailable: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("Loading settings…")
                .font(Theme.Font.body(12, weight: .semibold))
                .foregroundStyle(Theme.Colors.textPrimary)
            Text("Settings are loaded from the local backend.")
                .font(Theme.Font.body(11.5))
                .foregroundStyle(Theme.Colors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.vertical, 8)
    }

    @ViewBuilder
    private var groups: some View {
        SettingsGroup(
            title: "Build",
            help: "The provider account that writes your wiki pages. "
                + "Choose which of its models to use on the Build tab."
        ) {
            PiProviderSettings(api: api, selection: $provider)
            SettingsRow("Spend cap per build",
                help: "When a build's estimated cost surpasses this limit, "
                    + "wiki compilation will be stopped, rolling back any partially "
                    + "completed pages."
            ) {
                HStack(spacing: 3) {
                    Text("$")
                        .font(Theme.Font.meta(11))
                        .foregroundStyle(Theme.Colors.textSecondary)
                    TextField("none", text: $costCap)
                        .textFieldStyle(.plain)
                        .font(Theme.Font.meta(11))
                        .foregroundStyle(Theme.Colors.textPrimary)
                        .multilineTextAlignment(.trailing)
                        .frame(width: 52)
                        .padding(.horizontal, 6).padding(.vertical, 4)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(Theme.Colors.background)
                        )
                }
            }
        }

        SettingsGroup(
            title: "Local models",
            help: "Second Brain downloads and starts these models automatically. "
                + "Triage uses the generation model; semantic search and grouping "
                + "use the embedding model."
        ) {
            InferenceStatusRow(title: "Generation", status: store.inferenceStatus?.worker_statuses["generation"] ?? nil,
                               checking: checkingInference, receivedStatus: store.inferenceStatus != nil)
            InferenceStatusRow(title: "Embedding", status: store.inferenceStatus?.worker_statuses["embedding"] ?? nil,
                               checking: checkingInference, receivedStatus: store.inferenceStatus != nil)
            TextAction(title: "Re-check", icon: "arrow.clockwise", restTint: Theme.Colors.accent, action: probeInference)
                .disabled(checkingInference)
        }

        SettingsGroup(
            title: "Triage",
            help: "Filters imported ChatGPT conversations before building. Other "
                + "sources are not triaged."
        ) {
            SettingsRow("Filter ChatGPT imports") {
                Toggle("", isOn: $triageEnabled)
                    .labelsHidden().toggleStyle(.switch).tint(Theme.Colors.accent)
            }
            SettingsRow("Style",
                help: "How triage determines chats worth keeping. "
                    + "Technical favors conceptual knowledge; project-heavy "
                    + "favors things you're building; skip-heavy keeps only "
                    + "the strongest chats; lenient keeps almost everything.") {
                Picker("", selection: $triageProfile) {
                    ForEach(catalog?.triage_profiles ?? [], id: \.self) { p in
                        Text(p.replacingOccurrences(of: "_", with: " ").capitalized).tag(p)
                    }
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .font(Theme.Font.body(11.5))
                .tint(Theme.Colors.textSecondary)
                .disabled(!triageEnabled)
                .opacity(triageEnabled ? 1 : 0.4)
            }
        }

        SettingsGroup(
            title: "MCP",
            help: "Install the second-brain MCP, enabling "
                + "agents to search and read your wiki."
        ) {
            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 8) {
                    ConnectButton(title: "Claude Desktop",
                                  status: connectStatus["claude-desktop"] ?? .idle) {
                        connect("claude-desktop")
                    }
                    ConnectButton(title: "ChatGPT",
                                  status: connectStatus["chatgpt-desktop"] ?? .idle) {
                        connect("chatgpt-desktop")
                    }
                    ConnectButton(title: "Cursor",
                                  status: connectStatus["cursor"] ?? .idle) {
                        connect("cursor")
                    }
                    Spacer(minLength: 0)
                }
                if let connectError {
                    Text(connectError)
                        .font(Theme.Font.meta(10))
                        .foregroundStyle(Theme.Colors.danger)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }

        SettingsGroup(title: "Automation") {
            watchedFolders
        }

        if let controller = updates.sparkle {
            let updater = controller.updater
            let checking = checkAutomatically ?? updater.automaticallyChecksForUpdates
            SettingsGroup(title: "Updates") {
                SettingsRow("Check automatically") {
                    Toggle("Check automatically", isOn: Binding(
                        get: { checking }, set: { checkAutomatically = $0 }
                    ))
                        .labelsHidden().toggleStyle(.switch).tint(Theme.Colors.accent)
                }
                if checking {
                    SettingsRow("Download and install on quit") {
                        Toggle("Download and install on quit", isOn: Binding(
                            get: { installAutomatically ?? updater.automaticallyDownloadsUpdates },
                            set: { installAutomatically = $0 }
                        ))
                            .labelsHidden().toggleStyle(.switch).tint(Theme.Colors.accent)
                    }
                }
                if !updates.showsRestart {
                    TextAction(title: "Check for Updates…", icon: "arrow.clockwise",
                               restTint: Theme.Colors.accent, enabled: updates.canCheckForUpdates) {
                        controller.checkForUpdates(nil)
                    }
                } else {
                    let restarting = updates.phase == .restarting
                    TextAction(title: restarting ? "Restarting…" : UpdateAction.title,
                               icon: UpdateAction.icon, restTint: Theme.Colors.success, enabled: !restarting) {
                        if hasUnsavedChanges { confirmingRestart = true }
                        else { updates.restart() }
                    }
                    .confirmationDialog("Discard unsaved settings and restart?",
                                        isPresented: $confirmingRestart, titleVisibility: .visible) {
                        Button("Discard and Restart", action: updates.restart)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var watchedFolders: some View {
        subhead("Watched folders",
                help: "New or changed files in these folders will be  "
                    + "ingested in the background while the app is running. ")
        if watched.isEmpty {
            Text("No watched folders.")
                .font(Theme.Font.body(11))
                .foregroundStyle(Theme.Colors.textTertiary)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            ForEach($watched) { $folder in
                WatchedFolderRow(folder: $folder) {
                    watched.removeAll { $0.id == folder.id }
                }
            }
        }
        TextAction(title: "Add folder", icon: "plus", restTint: Theme.Colors.accent, action: pickFolder)
    }

    @ViewBuilder
    private func subhead(_ title: String, help: String? = nil) -> some View {
        HStack(spacing: 5) {
            Text(title)
                .font(Theme.Font.meta(10).weight(.semibold))
                .foregroundStyle(Theme.Colors.textTertiary)
            if let help { HelpButton(text: help) }
            Spacer()
        }
        .padding(.top, 2)
    }

    private var footer: some View {
        HStack(spacing: 12) {
            Spacer()
            Button(action: onClose) {
                Text("Cancel").font(Theme.Font.body(11.5))
                    .foregroundStyle(Theme.Colors.textSecondary)
            }
            .buttonStyle(.plain)

            Button(action: saveAndClose) {
                Text("Save")
                    .font(Theme.Font.body(11.5, weight: .semibold))
                    .foregroundStyle(Theme.Colors.textPrimary)
                    .padding(.horizontal, 14).padding(.vertical, 5)
                    .background(
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(Theme.Colors.accent)
                    )
            }
            .buttonStyle(.plain)
            .disabled(!loaded || saving)
            .opacity(!loaded ? 0.4 : 1)
        }
    }

    private func load() {
        Task {
            do {
                async let fetchedCatalog: ApplicationCatalog = api.request("/catalog")
                async let preferences: PreferencesResponse = api.request("/settings")
                async let folders: [WatchedFolder] = api.request("/watched-folders")
                let (c, p, f) = try await (fetchedCatalog, preferences, folders)
                catalog = c
                provider = p.compilation.provider
                costCap = p.compilation.max_cost_per_build_usd > 0 ? String(p.compilation.max_cost_per_build_usd) : ""
                triageEnabled = p.triage.enabled
                triageProfile = p.triage.profile
                watched = f
                original = (p, f)
                for target in ["claude-desktop", "chatgpt-desktop", "cursor"] {
                    let status: IntegrationStatus = try await api.request("/integrations/mcp/\(target)")
                    connectStatus[target] = status.configured ? .done : .idle
                }
                probeInference()
            } catch { errorMessage = error.localizedDescription }
        }
    }

    private func probeInference() {
        guard !checkingInference else { return }
        checkingInference = true
        Task {
            defer { checkingInference = false }
            do { store.inferenceStatus = try await api.request("/inference/status") }
            catch {
                store.inferenceStatus = nil
                errorMessage = error.localizedDescription
            }
        }
    }

    private func saveAndClose() {
        let text = costCap.trimmingCharacters(in: .whitespaces)
        guard text.isEmpty || (Double(text).map { $0.isFinite && $0 >= 0 } ?? false) else {
            errorMessage = "Enter a nonnegative spend cap, or leave it blank for no cap."
            return
        }
        saving = true
        Task {
            defer { saving = false }
            do {
                let sources = Dictionary(uniqueKeysWithValues: watched.map { folder -> (String, [String: Any]) in
                    var value: [String: Any] = ["path": folder.path, "enabled": folder.enabled, "file_types": folder.file_types]
                    if let lane = folder.force_parse_lane { value["force_parse_lane"] = lane }
                    return (folder.name, value)
                })
                // One validated settings write preserves unrelated preferences and saves folders atomically.
                try await api.send("/settings", method: "PATCH", body: [
                    "compilation": ["provider": provider, "max_cost_per_build_usd": Double(text) ?? 0],
                    "triage": ["enabled": triageEnabled, "profile": triageProfile], "sources": sources
                ])
                if let updater = updates.sparkle?.updater {
                    if let checkAutomatically { updater.automaticallyChecksForUpdates = checkAutomatically }
                    if let installAutomatically, updater.automaticallyChecksForUpdates {
                        updater.automaticallyDownloadsUpdates = installAutomatically
                    }
                }
                await store.refreshNow() // The Build tab reads the provider from the snapshot.
                onClose()
            } catch { errorMessage = error.localizedDescription }
        }
    }

    private func connect(_ target: String) {
        connectStatus[target] = .working
        connectError = nil
        Task {
            do {
                let status: IntegrationStatus = try await api.request("/integrations/mcp/\(target)", method: "PUT")
                connectStatus[target] = status.configured ? .done : .failed
                if !status.configured { connectError = status.message }
            } catch {
                connectStatus[target] = .failed
                connectError = error.localizedDescription
            }
        }
    }

    private func pickFolder() {
        NSApp.activate(ignoringOtherApps: true)
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        panel.level = .modalPanel
        panel.prompt = "Watch"
        guard panel.runModal() == .OK, let folderURL = panel.url else { return }
        let name = WatchedFolderNames.uniqueName(for: folderURL, existing: watched)
        watched.append(
            WatchedFolder(name: name, path: folderURL.path, enabled: true,
                          file_types: (catalog?.file_types ?? []).filter { $0 != "json" })
        )
    }
}
