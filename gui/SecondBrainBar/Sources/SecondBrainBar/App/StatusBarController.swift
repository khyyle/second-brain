import SwiftUI
import AppKit

/// Owns the menu-bar window and routes selected or dropped files into intake.
@MainActor
final class StatusBarController: NSObject, NSApplicationDelegate, NSMenuItemValidation, NSWindowDelegate {
    private let config = AppConfig.default
    private let appName = Bundle.main.object(forInfoDictionaryKey: "CFBundleName") as? String ?? "Second Brain"
    private var statusItem: NSStatusItem!
    private var panel: NSPanel?
    private var store: PipelineStore?
    private lazy var intake = DropIntake(config: config)
    private let backend = BackendProcess()
    private let updates = UpdateController()
    private var preparingUpdate = false
    private var backendStartup: Task<Void, Error>?
    private var quitDeadline: DispatchWorkItem?

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(
            withLength: NSStatusItem.variableLength
        )
        if let button = statusItem.button {
            button.image = Self.statusBarIcon()
            button.toolTip = appName
            button.action = #selector(statusItemClicked(_:))
            button.target = self
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }

        installMainMenu()

        // The panel opens before this settles. Its store waits here, then loads or reports why not.
        backendStartup = Task {
            try await backend.connectOrStart(config: config)
            if backend.isRunning { updates.start() }
        }

        // Opening the app surfaces the window straight away; the status item
        // is the way back to it after that. Deferred briefly so the status
        // item is laid out and the first placement lands under its icon.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            self?.showPanel()
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !preparingUpdate else { return .terminateCancel }
        guard quitDeadline == nil else { return .terminateLater }
        guard updates.requiresSafeQuit else {
            return prepareToQuit { self.finishQuit(sender) }
        }
        finishQuit(sender)
        return .terminateLater
    }

    private func finishQuit(_ sender: NSApplication) {
        // Sparkle may have staged an update while Quit waited for sign-in cleanup.
        guard updates.requiresSafeQuit else {
            sender.reply(toApplicationShouldTerminate: true)
            return
        }
        preparingUpdate = true
        Task {
            do {
                try await updates.prepareForInstallation(backend: backend, store: store, intake: intake)
                sender.reply(toApplicationShouldTerminate: true)
            } catch {
                sender.reply(toApplicationShouldTerminate: false)
                // A client discovered by the final check may have arrived after shutdown.
                if !backend.isRunning {
                    do { try await backend.connectOrStart(config: config) }
                    catch { store?.actionError = error.localizedDescription }
                }
                if panel?.isVisible == true { store?.setWindowVisible(true) }
                updates.installationDeferred()
                preparingUpdate = false
                let alert = NSAlert()
                alert.messageText = "Second Brain can’t update yet"
                alert.informativeText = error.localizedDescription
                alert.addButton(withTitle: "Keep Using Second Brain")
                alert.runModal()
            }
        }
    }

    func prepareToQuit(timeout: TimeInterval = 20, reply: @escaping () -> Void) -> NSApplication.TerminateReply {
        guard quitDeadline == nil else { return .terminateLater }
        guard let cleanup = ProviderLoginSession.active?.abandon() else { return .terminateNow }

        // Bound the whole wait (start plus DELETE), even if a backend stops responding.
        let deadline = DispatchWorkItem {
            self.quitDeadline = nil
            reply()
        }
        quitDeadline = deadline
        DispatchQueue.main.asyncAfter(deadline: .now() + timeout, execute: deadline)
        Task {
            await cleanup.value
            guard quitDeadline === deadline else { return } // Deadline already replied.
            deadline.cancel()
            quitDeadline = nil
            reply()
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        store?.setWindowVisible(false)
        backend.stop()
    }

    func windowWillClose(_ notification: Notification) { panelDidHide() }

    private func panelDidHide() {
        store?.setWindowVisible(false)
        NotificationCenter.default.post(name: .panelDidHide, object: nil)
    }

    /// Closing the panel only hides it; the status item brings it back. Quit
    /// is an explicit choice in the status item's menu, never a side effect of
    /// the close button.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    /// Re-opening the app (from Finder or Spotlight while it's already
    /// running) surfaces the panel again instead of doing nothing.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        showPanel()
        return true
    }

    @objc private func statusItemClicked(_ sender: AnyObject?) {
        if NSApp.currentEvent?.type == .rightMouseUp {
            showStatusMenu()
        } else {
            togglePanel()
        }
    }

    private func togglePanel() {
        if let panel, panel.isVisible {
            panelDidHide()
            panel.orderOut(nil)
        } else {
            showPanel()
        }
    }

    /// Bring the panel up, creating it on first use. Only the first
    /// appearance is anchored under the status item, later shows keep
    /// wherever the user last dragged it.
    private func showPanel() {
        if let panel {
            NSApp.activate(ignoringOtherApps: true)
            panel.makeKeyAndOrderFront(nil)
        } else {
            let panel = makePanel()
            positionUnderStatusItem(panel)
            NSApp.activate(ignoringOtherApps: true)
            panel.makeKeyAndOrderFront(nil)
        }
        // The panel is reused across opens, so SwiftUI's .onAppear fires only
        // the first time. Broadcast each show so API-backed views reload
        // (e.g. the build log written by a background run while we were hidden).
        store?.setWindowVisible(true)
        NotificationCenter.default.post(name: .panelDidShow, object: nil)
    }

    /// The status item's menu is the only menu people see: the app runs without
    /// a menu bar, so commands worth discovering are listed here.
    private func showStatusMenu() {
        let menu = NSMenu()
        menu.addItem(addFilesItem())
        if let controller = updates.sparkle {
            menu.addItem(withTitle: "Check for Updates…", action: #selector(controller.checkForUpdates(_:)),
                         keyEquivalent: "").target = controller
        }
        menu.addItem(.separator())
        menu.addItem(
            withTitle: "Quit \(appName)",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )

        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    private func installMainMenu() {
        let mainMenu = NSMenu()

        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(
            withTitle: "Quit \(appName)",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        // Never shown (the app has no menu bar), but it's what makes ⌘O work
        // while the panel is in front.
        let fileItem = NSMenuItem()
        let fileMenu = NSMenu(title: "File")
        fileMenu.addItem(addFilesItem())
        fileItem.submenu = fileMenu
        mainMenu.addItem(fileItem)

        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = NSMenuItem(title: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(redo)
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)

        NSApp.mainMenu = mainMenu
    }

    private func addFilesItem() -> NSMenuItem {
        let item = NSMenuItem(title: "Add Files…", action: #selector(addFiles), keyEquivalent: "o")
        item.target = self
        return item
    }

    /// Bring the panel forward first, so the files are seen arriving on the
    /// Ingest tab once they are picked.
    @objc private func addFiles() {
        showPanel()
        intake.presentAddFilesPanel()
    }

    func validateMenuItem(_ menuItem: NSMenuItem) -> Bool {
        menuItem.action == #selector(addFiles) ? intake.acceptsFiles : true
    }

    private func makePanel() -> NSPanel {
        let store = PipelineStore(config: config, backendStartup: backendStartup)
        self.store = store
        let hosting = NSHostingView(
            rootView: ContentView(config: config)
                .environmentObject(store)
                .environmentObject(intake)
                .environmentObject(updates)
                .environmentObject(ListExpansion())
        )
        hosting.sizingOptions = []

        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: Theme.Metric.popoverWidth, height: 420),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        panel.contentView = DropContainerView(content: hosting, intake: intake)
        panel.delegate = self
        panel.setContentSize(NSSize(width: Theme.Metric.popoverWidth, height: 420))
        panel.title = ""
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isMovableByWindowBackground = false
        panel.level = .normal
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.appearance = NSAppearance(named: .darkAqua)
        // Matches the top stop of the content's background gradient so the
        // title strip and the content read as one continuous surface.
        panel.backgroundColor = NSColor(Theme.Colors.panelChrome)
        panel.standardWindowButton(.miniaturizeButton)?.isHidden = true
        panel.standardWindowButton(.zoomButton)?.isHidden = true
        self.panel = panel
        return panel
    }

    /// Drop the panel just under the menu bar on the status item's screen.
    /// The vertical edge comes from the screen's visible frame (always just
    /// below the menu bar) rather than the status item's window, which has no
    /// reliable frame yet at launch and would otherwise push the panel
    /// off-screen. The horizontal centre tracks the icon once it's laid out,
    /// falling back to the menu-bar corner.
    private func positionUnderStatusItem(_ panel: NSPanel) {
        let screen = statusItem.button?.window?.screen ?? NSScreen.main
        guard let visible = screen?.visibleFrame else { return }
        let size = panel.frame.size

        var centerX = visible.maxX - size.width / 2 - 8
        if let button = statusItem.button, let window = button.window {
            let iconRect = window.convertToScreen(button.convert(button.bounds, to: nil))
            if iconRect.width > 1 { centerX = iconRect.midX }
        }

        let x = min(max(centerX - size.width / 2, visible.minX + 8), visible.maxX - size.width - 8)
        let y = visible.maxY - size.height - 4
        panel.setFrameOrigin(NSPoint(x: x, y: y))
    }

    private static let menuBarIconHeight: CGFloat = 27

    /// Menu bar glyph: the app logo's node-graph, cut out as a template so
    /// macOS tints it to the bar. Falls back to a matching SF Symbol when
    /// the bundled asset isn't present (e.g. running via `swift run`).
    private static func statusBarIcon() -> NSImage? {
        logoGlyph() ?? symbolGlyph()
    }

    private static func logoGlyph() -> NSImage? {
        guard let url = Bundle.main.url(forResource: "MenuBarIcon", withExtension: "png"),
              let source = NSImage(contentsOf: url), source.size.height > 0 else { return nil }
        let height = menuBarIconHeight
        let width = height * (source.size.width / source.size.height)
        let glyph = NSImage(size: NSSize(width: width, height: height))
        glyph.lockFocus()
        NSGraphicsContext.current?.imageInterpolation = .high
        source.draw(in: NSRect(x: 0, y: 0, width: width, height: height))
        glyph.unlockFocus()
        glyph.isTemplate = true
        return glyph
    }

    private static func symbolGlyph() -> NSImage? {
        let config = NSImage.SymbolConfiguration(pointSize: 15, weight: .regular)
        let candidates = [
            "point.3.connected.trianglepath.dotted",
            "point.topleft.down.to.point.bottomright.curvepath",
            "brain",
        ]
        for name in candidates {
            if let image = NSImage(systemSymbolName: name, accessibilityDescription: "Second Brain") {
                let configured = image.withSymbolConfiguration(config) ?? image
                configured.isTemplate = true
                return configured
            }
        }
        return nil
    }
}
