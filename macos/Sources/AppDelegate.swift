import AppKit
import Foundation

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var mainController: MainWindowController!
    private var currentHostMenuItem: NSMenuItem!

    func applicationDidFinishLaunching(_ notification: Notification) {
        mainController = MainWindowController()
        mainController.onServerChanged = { [weak self] url in
            self?.updateServerMenu(activeURL: url)
        }
        mainController.onRequestServerDialog = { [weak self] in
            self?.promptCustomServer()
        }
        setupMenuBar()
        mainController.showWindow(nil)
        NSApp.activate(ignoringOtherApps: true)
        if ServerSettings.shared.origin == nil {
            promptCustomServer()
        } else {
            mainController.connect(forceReset: true)
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            mainController.showWindow(nil)
        }
        NSApp.activate(ignoringOtherApps: true)
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let mc = mainController, mc.playback.isActive else {
            return .terminateNow
        }
        mc.requestShutdown {
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }

    private func setupMenuBar() {
        let mainMenu = NSMenu()

        // App Menu
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "Spectre TV")
        appMenu.addItem(withTitle: "About Spectre TV", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())

        let serverSubmenu = NSMenu(title: "Server")
        currentHostMenuItem = NSMenuItem(title: "Connecting…", action: nil, keyEquivalent: "")
        currentHostMenuItem.isEnabled = false
        serverSubmenu.addItem(currentHostMenuItem)
        serverSubmenu.addItem(.separator())
        let change = serverSubmenu.addItem(withTitle: "Change Server…", action: #selector(promptCustomServer), keyEquivalent: ",")
        change.target = self
        let serverRoot = NSMenuItem(title: "Server", action: nil, keyEquivalent: "")
        serverRoot.submenu = serverSubmenu
        appMenu.addItem(serverRoot)

        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Spectre TV", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "Show All", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Spectre TV", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        // Edit Menu (enables Cmd+C/V/X/A in Search input)
        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        mainMenu.addItem(editItem)

        // Navigation Menu
        let navItem = NSMenuItem()
        let navMenu = NSMenu(title: "Navigation")
        let searchItem = NSMenuItem(title: "Search", action: #selector(handleSearch), keyEquivalent: "f")
        searchItem.target = self
        navMenu.addItem(searchItem)
        let backItem = NSMenuItem(title: "Back", action: #selector(handleBack), keyEquivalent: "[")
        backItem.target = self
        navMenu.addItem(backItem)
        navMenu.addItem(.separator())
        let reloadItem = NSMenuItem(title: "Reload", action: #selector(handleReload), keyEquivalent: "r")
        reloadItem.target = self
        navMenu.addItem(reloadItem)
        let reconnectItem = NSMenuItem(title: "Reconnect to Server", action: #selector(handleReconnect), keyEquivalent: "R")
        reconnectItem.keyEquivalentModifierMask = [.command, .shift]
        reconnectItem.target = self
        navMenu.addItem(reconnectItem)
        navItem.submenu = navMenu
        mainMenu.addItem(navItem)

        // View Menu
        let viewItem = NSMenuItem()
        let viewMenu = NSMenu(title: "View")
        let zoomInItem = NSMenuItem(title: "Zoom In", action: #selector(handleZoomIn), keyEquivalent: "+")
        zoomInItem.target = self
        viewMenu.addItem(zoomInItem)
        let zoomOutItem = NSMenuItem(title: "Zoom Out", action: #selector(handleZoomOut), keyEquivalent: "-")
        zoomOutItem.target = self
        viewMenu.addItem(zoomOutItem)
        let zoomResetItem = NSMenuItem(title: "Actual Size", action: #selector(handleResetZoom), keyEquivalent: "0")
        zoomResetItem.target = self
        viewMenu.addItem(zoomResetItem)
        viewMenu.addItem(.separator())
        let fsItem = NSMenuItem(title: "Toggle Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        fsItem.keyEquivalentModifierMask = [.command, .control]
        viewMenu.addItem(fsItem)
        viewItem.submenu = viewMenu
        mainMenu.addItem(viewItem)

        // Window Menu
        let winItem = NSMenuItem()
        let winMenu = NSMenu(title: "Window")
        winMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        winMenu.addItem(.separator())
        winMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = winMenu
        mainMenu.addItem(winItem)

        NSApp.mainMenu = mainMenu
        NSApp.windowsMenu = winMenu
        updateServerMenu(activeURL: nil)
    }

    private func updateServerMenu(activeURL: URL?) {
        currentHostMenuItem.title = activeURL?.deletingLastPathComponent().absoluteString ?? "No server connected"
    }

    @objc private func promptCustomServer() {
        guard let window = mainController.window, window.attachedSheet == nil else { return }
        let alert = NSAlert()
        alert.messageText = "Connect to Spectre TV"
        alert.informativeText = "Enter your server’s HTTP or HTTPS address."
        alert.addButton(withTitle: "Connect")
        alert.addButton(withTitle: "Cancel")
        let input = NSTextField(frame: NSRect(x: 0, y: 0, width: 360, height: 26))
        input.stringValue = ServerSettings.shared.origin ?? ServerSettings.local
        alert.accessoryView = input
        alert.window.initialFirstResponder = input
        alert.beginSheetModal(for: window) { [weak self] response in
            guard let self else { return }
            if response == .alertFirstButtonReturn {
                guard let origin = ServerSettings.normalizeOrigin(input.stringValue) else {
                    NSSound.beep()
                    DispatchQueue.main.async { self.promptCustomServer() }
                    return
                }
                ServerSettings.shared.origin = origin
                self.mainController.connect(forceReset: true)
            } else if ServerSettings.shared.origin == nil {
                NSApp.terminate(nil)
            }
            self.mainController.restoreFocus()
        }
    }

    @objc private func handleSearch() { mainController.focusSearch() }
    @objc private func handleBack() { mainController.navigateBack() }
    @objc private func handleReload() { mainController.reloadPage() }
    @objc private func handleReconnect() { mainController.connect(forceReset: true) }
    @objc private func handleZoomIn() { mainController.zoomIn() }
    @objc private func handleZoomOut() { mainController.zoomOut() }
    @objc private func handleResetZoom() { mainController.resetZoom() }
}
