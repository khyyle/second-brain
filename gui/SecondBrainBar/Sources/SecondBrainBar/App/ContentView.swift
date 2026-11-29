import SwiftUI

/// The popover's tabs, left to right: the daily pipeline actions (ingest,
/// build) lead, and the two wiki-state views (domains, overview) close it out.
private enum Tab: String, CaseIterable, Identifiable {
    case ingest = "Ingest"
    case build = "Build"
    case domains = "Domains"
    case overview = "Overview"
    var id: String { rawValue }

    /// The pipeline stage whose run outcome this tab owns.
    var stage: PipelineStage? {
        switch self {
        case .ingest: return .ingest
        case .build: return .compile
        case .domains, .overview: return nil
        }
    }
}

/// Root popover view.
///
/// Layout (top to bottom): the tab bar, the drop zone (Ingest tab only), one
/// scroll area that switches with the selected tab, and a footer with vault
/// stats and actions. The window has a fixed height, so tabs without the drop
/// zone give its space to their list rather than resizing the window. Files
/// can be dropped on any tab; adding them brings the Ingest tab forward.
struct ContentView: View {
    let config: AppConfig
    @State private var tab: Tab = .ingest
    @State private var showingSettings = false
    @EnvironmentObject private var store: PipelineStore
    @EnvironmentObject private var intake: DropIntake
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Namespace private var tabNamespace

    var body: some View {
        Group {
            if showingSettings {
                SettingsView {
                    withAnimation(.easeInOut(duration: 0.2)) { showingSettings = false }
                }
                .transition(.opacity)
            } else {
                main
            }
        }
        .frame(width: Theme.Metric.popoverWidth, alignment: .topLeading)
        .frame(maxHeight: .infinity, alignment: .top)
        .background(Theme.backgroundGradient)
        .preferredColorScheme(.dark)
        .onChange(of: intake.submissionCount) { _ in
            withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) { tab = .ingest }
        }
        .onChange(of: showingSettings) { showing in
            // Settings would hide a drop's result, and leaving it to show the
            // result would discard unsaved edits.
            intake.acceptsFiles = !showing
            if !showing { store.forgetBuildModels() }
        }
    }

    /// The run notice for the selected tab's own stage, if it has one.
    private var currentNotice: RunNotice? {
        tab.stage.flatMap { store.notice(for: $0) }
    }

    private var main: some View {
        VStack(alignment: .leading, spacing: 10) {
            tabBar
            VStack(spacing: 10) {
                if tab == .ingest {
                    BinDropZone(bin: .inbox)
                        .transition(.opacity)
                }
                listArea
            }
            .overlay(alignment: .top) { panelNotice.padding(6) }
            footer
        }
        .padding(14)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.2), value: currentNotice?.id)
    }

    private func select(_ target: Tab) {
        withAnimation(.spring(response: 0.28, dampingFraction: 0.82)) { tab = target }
    }

    /// Custom themed segmented control
    private var tabBar: some View {
        HStack(spacing: 2) {
            ForEach(Tab.allCases) { t in
                tabSegment(t)
            }
        }
        .padding(3)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(Theme.Colors.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(Theme.Colors.stroke, lineWidth: 1)
        )
    }

    private func tabSegment(_ t: Tab) -> some View {
        let selected = tab == t
        let badge = badgeCount(for: t)
        let notice = t.stage.flatMap { store.notice(for: $0) }
        return HStack(spacing: 4) {
            Text(t.rawValue)
                .font(Theme.Font.body(11.5, weight: selected ? .semibold : .regular))
                .foregroundStyle(selected ? Theme.Colors.textPrimary : Theme.Colors.textSecondary)
            if let notice {
                Image(systemName: notice.symbolName)
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(notice.tint)
            }
            if let count = badge {
                Text("\(count)")
                    .font(Theme.Font.meta(9).weight(.semibold))
                    .foregroundStyle(Theme.Colors.accentAmber)
                    .padding(.horizontal, 5).padding(.vertical, 1)
                    .background(Capsule().fill(Theme.Colors.accentAmber.opacity(0.16)))
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 5)
        .background(
            ZStack {
                if selected {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(Theme.Colors.surfaceHover)
                        .matchedGeometryEffect(id: "tabSelection", in: tabNamespace)
                }
            }
        )
        .contentShape(Rectangle())
        .onTapGesture { select(t) }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(tabAccessibilityLabel(t, badge: badge, notice: notice))
    }

    private func tabAccessibilityLabel(_ t: Tab, badge: Int?, notice: RunNotice?) -> String {
        var parts = [t.rawValue]
        if let notice { parts.append(notice.headline) }
        if let badge { parts.append("\(badge) chats need review") }
        return parts.joined(separator: ", ")
    }

    private func badgeCount(for tab: Tab) -> Int? {
        switch tab {
        case .ingest:
            let count = store.needsReviewCount
            return count > 0 ? count : nil
        case .build, .domains, .overview:
            return nil
        }
    }

    @ViewBuilder
    private var listArea: some View {
        ScrollView {
            VStack(spacing: 1) {
                // Tabs need the first snapshot. Until it arrives there is only progress to
                // show; if it can't, the list stays empty under the notice that says why.
                if store.hasState {
                    switch tab {
                    case .ingest:  IngestTab(config: config)
                    case .build:   BuildTab(
                        config: config,
                        onBuild: attemptBuild,
                        canBuild: store.connected && !store.locked,
                        onOpenSettings: openSettings
                    )
                    case .domains: DomainsTab(config: config)
                    case .overview: OverviewTab(config: config)
                    }
                } else if store.awaitingFirstSnapshot {
                    EmptyListMessage(text: nil)
                }
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .padding(6)
        }
        .frame(maxHeight: .infinity)
        .background(
            RoundedRectangle(cornerRadius: Theme.Metric.corner, style: .continuous)
                .fill(Theme.Colors.surface.opacity(0.5))
        )
        .overlay(
            RoundedRectangle(cornerRadius: Theme.Metric.corner, style: .continuous)
                .strokeBorder(Theme.Colors.stroke, lineWidth: 1)
        )
        .overlay { windowDropTarget }
    }

    /// Show one notice without moving the list or covering the tabs and footer.
    /// A failed action takes priority over background connection or run updates.
    @ViewBuilder
    private var panelNotice: some View {
        if let error = store.actionError {
            NoticeBanner(headline: "Couldn't complete the action", reason: error) {
                store.actionError = nil
            }
        } else if let error = store.connectionNotice {
            // With nothing on screen there is no earlier state for "latest" to compare against.
            NoticeBanner(headline: store.hasState ? "Couldn't load the latest state" : "Couldn't load the library",
                         reason: error, onDismiss: store.dismissConnectionError)
        } else if let notice = currentNotice {
            RunOutcomeBanner(notice: notice, onDismiss: { store.dismiss(notice) })
        }
    }

    /// On tabs without the drop card, a drag over the window needs a visible
    /// target of its own; it looks like the card so the two read as one.
    @ViewBuilder
    private var windowDropTarget: some View {
        if tab != .ingest && intake.drag != .none {
            DropCardFace(
                state: intake.drag == .rejecting ? .rejecting : .accepting,
                idleTitle: "Drop to add to Second Brain",
                hint: Bin.inbox.hint
            )
            .transition(.opacity.animation(.easeOut(duration: 0.12)))
        }
    }

    private var footer: some View {
        HStack(spacing: 9) {
            FooterStatus()
                .layoutPriority(1)
            Spacer(minLength: 6)
            TextAction(title: "Reveal", help: "Show the Second Brain folder in Finder") {
                NSWorkspace.shared.activateFileViewerSelecting([config.vaultRoot])
            }
            IconAction(systemName: "gearshape", help: "Settings", action: openSettings)
        }
    }

    private func openSettings() {
        withAnimation(.easeInOut(duration: 0.2)) { showingSettings = true }
    }

    private func attemptBuild() { store.requestBuild() }
}
