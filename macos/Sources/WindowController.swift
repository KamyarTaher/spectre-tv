import AppKit
import Foundation
import WebKit

private final class TitlebarDragStrip: NSView {
    override func mouseDown(with event: NSEvent) {
        if event.clickCount == 2 {
            window?.performZoom(nil)
            return
        }
        window?.performDrag(with: event)
    }
}

final class SplashView: NSView {
    private let iconView = NSImageView()
    private let statusLabel = NSTextField(labelWithString: "Could not reach Spectre TV")
    private let detailLabel = NSTextField(labelWithString: "")
    private let retryButton = NSButton(title: "Try Again", target: nil, action: nil)
    private let serverButton = NSButton(title: "Change Server…", target: nil, action: nil)
    private let buttonRow = NSStackView()

    var onRetry: (() -> Void)?
    var onChooseServer: (() -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.black.cgColor
        isHidden = true
        setupLayout()
    }

    required init?(coder: NSCoder) { fatalError() }

    private func setupLayout() {
        iconView.image = NSApp.applicationIconImage
        iconView.imageScaling = .scaleProportionallyUpOrDown
        iconView.translatesAutoresizingMaskIntoConstraints = false

        statusLabel.font = .systemFont(ofSize: 16, weight: .semibold)
        statusLabel.textColor = NSColor(white: 0.94, alpha: 1.0)
        statusLabel.alignment = .center

        detailLabel.font = .systemFont(ofSize: 13, weight: .regular)
        detailLabel.textColor = NSColor(white: 0.65, alpha: 1.0)
        detailLabel.alignment = .center

        retryButton.bezelStyle = .rounded
        retryButton.target = self
        retryButton.action = #selector(handleRetry)

        serverButton.bezelStyle = .rounded
        serverButton.target = self
        serverButton.action = #selector(handleChooseServer)

        buttonRow.orientation = .horizontal
        buttonRow.spacing = 12
        buttonRow.addArrangedSubview(retryButton)
        buttonRow.addArrangedSubview(serverButton)

        let stack = NSStackView(views: [iconView, statusLabel, detailLabel, buttonRow])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)

        NSLayoutConstraint.activate([
            iconView.widthAnchor.constraint(equalToConstant: 112),
            iconView.heightAnchor.constraint(equalToConstant: 112),
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    func showError(_ message: String) {
        detailLabel.stringValue = message
        isHidden = false
        window?.makeFirstResponder(retryButton)
    }

    @objc private func handleRetry() { onRetry?() }
    @objc private func handleChooseServer() { onChooseServer?() }
}

final class MainWindowController: NSWindowController, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, BridgeDelegate {
    private let resolver = ServerResolver()
    let playback = PlaybackCoordinator()
    private let bridge = SpectreBridge()
    private let splash = SplashView()
    private let dragStrip = TitlebarDragStrip()
    private var webView: WKWebView!

    private(set) var currentServerURL: URL?
    private var quietRounds = 0
    private var retryTimer: Timer?
    private var pendingShutdownCallbacks: [() -> Void] = []
    private var shutdownTimeout: DispatchWorkItem?
    private var isTearingDown = false
    private var hasLoadedOnce = false
    private var lastPushedState: (top: Int, left: Int, fullscreen: Bool)?

    private static let screenDidLock = Notification.Name("com.apple.screenIsLocked")
    private static let screenDidUnlock = Notification.Name("com.apple.screenIsUnlocked")
    private var screenAsleep = false
    private var screenLocked = false
    private var systemAsleep = false
    private var windowMiniaturized = false
    private var appHidden = false
    private var isDisplayInactive: Bool {
        screenAsleep || screenLocked || systemAsleep || windowMiniaturized || appHidden
    }

    var onServerChanged: ((URL?) -> Void)?
    var onRequestServerDialog: (() -> Void)?

    var trustedOrigin: (scheme: String, host: String, port: Int)? {
        guard let url = currentServerURL,
              let scheme = url.scheme?.lowercased(),
              let host = url.host.map(SpectreBridge.normalizedHost) else {
            return nil
        }
        let port = url.port ?? (scheme == "https" ? 443 : 80)
        return (scheme, host, port)
    }

    init() {
        let style: NSWindow.StyleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        let win = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1440, height: 860),
                           styleMask: style,
                           backing: .buffered,
                           defer: false)
        win.title = "Spectre TV"
        win.titleVisibility = .hidden
        win.titlebarAppearsTransparent = true
        win.isMovableByWindowBackground = false
        win.minSize = NSSize(width: 960, height: 600)
        win.backgroundColor = NSColor.black
        win.appearance = NSAppearance(named: .darkAqua)
        win.collectionBehavior = [.fullScreenPrimary]
        win.isReleasedWhenClosed = false
        win.center()
        win.setFrameAutosaveName("SpectreTVMainWindow")

        super.init(window: win)
        win.delegate = self
        bridge.delegate = self

        setupContent(in: win)
        windowMiniaturized = win.isMiniaturized
        appHidden = NSApp.isHidden
        observeDisplayActivity()
        playback.onStateChange = { [weak self] coord in
            DispatchQueue.main.async {
                guard let win = self?.window else { return }
                if coord.isActive && !coord.title.isEmpty {
                    win.title = coord.subtitle.isEmpty ? "\(coord.title) · Spectre TV" : "\(coord.title) (\(coord.subtitle)) · Spectre TV"
                } else {
                    win.title = "Spectre TV"
                }
            }
        }
    }

    required init?(coder: NSCoder) { fatalError() }

    deinit {
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        DistributedNotificationCenter.default().removeObserver(self)
        NotificationCenter.default.removeObserver(self)
    }

    private func observeDisplayActivity() {
        let selector = #selector(displayActivityChanged(_:))
        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.screensDidSleepNotification, NSWorkspace.screensDidWakeNotification,
                     NSWorkspace.willSleepNotification, NSWorkspace.didWakeNotification] {
            workspace.addObserver(self, selector: selector, name: name, object: nil)
        }
        for name in [Self.screenDidLock, Self.screenDidUnlock] {
            DistributedNotificationCenter.default().addObserver(self, selector: selector, name: name,
                                                                object: nil, suspensionBehavior: .deliverImmediately)
        }
        for name in [NSApplication.didHideNotification, NSApplication.didUnhideNotification] {
            NotificationCenter.default.addObserver(self, selector: selector, name: name, object: NSApp)
        }
    }

    @objc nonisolated private func displayActivityChanged(_ notification: Notification) {
        let name = notification.name
        if Thread.isMainThread {
            MainActor.assumeIsolated { updateDisplayActivity(name) }
        } else {
            DispatchQueue.main.async { [weak self] in self?.updateDisplayActivity(name) }
        }
    }

    private func updateDisplayActivity(_ name: Notification.Name) {
        let wasInactive = isDisplayInactive
        switch name {
        case NSWorkspace.screensDidSleepNotification: screenAsleep = true
        case NSWorkspace.screensDidWakeNotification: screenAsleep = false
        case Self.screenDidLock: screenLocked = true
        case Self.screenDidUnlock: screenLocked = false
        case NSWorkspace.willSleepNotification: systemAsleep = true
        case NSWorkspace.didWakeNotification: systemAsleep = false
        case NSWindow.didMiniaturizeNotification: windowMiniaturized = true
        case NSWindow.didDeminiaturizeNotification: windowMiniaturized = false
        case NSApplication.didHideNotification: appHidden = true
        case NSApplication.didUnhideNotification: appHidden = false
        default: return
        }
        if wasInactive != isDisplayInactive { pushDisplayActivityToWeb() }
    }

    private func pushDisplayActivityToWeb() {
        webView?.evaluateJavaScript("window.spectreMac && window.spectreMac._setDisplayAsleep(\(isDisplayInactive));",
                                    completionHandler: nil)
    }

    private func currentWindowState() -> (top: Int, left: Int, fullscreen: Bool) {
        guard let win = window else { return (28, 78, false) }
        let fs = win.styleMask.contains(.fullScreen)
        if fs {
            return (0, 0, true)
        }
        let zoom = max(0.5, Double(webView?.pageZoom ?? 1.0))
        let rawTop = max(28.0, Double(win.frame.height - win.contentLayoutRect.height))
        let top = max(20, Int(round(rawTop / zoom)))
        let left = max(52, Int(round(78.0 / zoom)))
        return (top, left, false)
    }

    private func pushStateToWeb(force: Bool = false) {
        let st = currentWindowState()
        dragStrip.isHidden = st.fullscreen
        if !force, let prev = lastPushedState, prev == st {
            return
        }
        lastPushedState = st
        let fsLiteral = st.fullscreen ? "true" : "false"
        webView?.evaluateJavaScript("window.spectreMac && window.spectreMac._applyState(\(st.top), \(st.left), \(fsLiteral));",
                                    completionHandler: nil)
    }

    func restoreFocus() {
        guard splash.isHidden, let win = window, let wv = webView else { return }
        if win.firstResponder !== wv {
            win.makeFirstResponder(wv)
        }
    }

    func zoomIn() {
        guard let wv = webView else { return }
        let next = min(1.5, ((wv.pageZoom * 10.0).rounded() + 1.0) / 10.0)
        wv.pageZoom = next
        pushStateToWeb(force: true)
    }

    func zoomOut() {
        guard let wv = webView else { return }
        let next = max(0.75, ((wv.pageZoom * 10.0).rounded() - 1.0) / 10.0)
        wv.pageZoom = next
        pushStateToWeb(force: true)
    }

    func resetZoom() {
        guard let wv = webView else { return }
        wv.pageZoom = 1.0
        pushStateToWeb(force: true)
    }

    private func setupContent(in win: NSWindow) {
        let container = NSView(frame: win.contentView?.bounds ?? .zero)
        container.autoresizingMask = [.width, .height]
        container.wantsLayer = true
        container.layer?.backgroundColor = win.backgroundColor.cgColor

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.preferences.isElementFullscreenEnabled = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.allowsAirPlayForMediaPlayback = true
        config.applicationNameForUserAgent = "SpectreTVMac/1.0"

        let st = currentWindowState()
        config.userContentController.add(bridge, name: SpectreBridge.handlerName)
        config.userContentController.addUserScript(
            SpectreBridge.userScript(insetTop: st.top, insetLeft: st.left, fullscreen: st.fullscreen)
        )

        let wv = WKWebView(frame: container.bounds, configuration: config)
        wv.autoresizingMask = [.width, .height]
        wv.navigationDelegate = self
        wv.uiDelegate = self
        wv.allowsBackForwardNavigationGestures = false
        wv.setValue(false, forKey: "drawsBackground")
        wv.underPageBackgroundColor = win.backgroundColor
        #if DEBUG
        if #available(macOS 13.3, *) {
            wv.isInspectable = true
        }
        #endif
        webView = wv

        dragStrip.translatesAutoresizingMaskIntoConstraints = false

        splash.frame = container.bounds
        splash.autoresizingMask = [.width, .height]
        splash.onRetry = { [weak self] in self?.connect(forceReset: true) }
        splash.onChooseServer = { [weak self] in self?.onRequestServerDialog?() }

        container.addSubview(wv)
        container.addSubview(dragStrip)
        container.addSubview(splash)
        NSLayoutConstraint.activate([
            dragStrip.topAnchor.constraint(equalTo: container.topAnchor),
            dragStrip.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: 78),
            dragStrip.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            dragStrip.heightAnchor.constraint(equalToConstant: 24),
        ])
        win.contentView = container
    }

    func connect(forceReset: Bool = false) {
        retryTimer?.invalidate()
        retryTimer = nil
        splash.isHidden = true
        lastPushedState = nil
        if forceReset { quietRounds = 0 }
        resolver.resolve { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(let url):
                self.quietRounds = 0
                self.loadServer(url)
            case .failure:
                self.quietRounds += 1
                if self.quietRounds < 3 {
                    self.retryTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: false) { [weak self] _ in
                        self?.connect(forceReset: false)
                    }
                } else {
                    self.splash.showError("Check the server address and your network connection.")
                }
            }
        }
    }

    private func loadServer(_ url: URL) {
        let switchBlock = { [weak self] in
            guard let self else { return }
            self.currentServerURL = url
            self.hasLoadedOnce = false
            self.lastPushedState = nil
            self.onServerChanged?(url)
            var req = URLRequest(url: url)
            req.cachePolicy = .reloadIgnoringLocalCacheData
            self.webView.load(req)
        }
        if playback.isActive {
            requestShutdown(completion: switchBlock)
        } else {
            switchBlock()
        }
    }

    func reloadPage() {
        guard splash.isHidden, currentServerURL != nil else {
            connect(forceReset: true)
            return
        }
        requestShutdown { [weak self] in
            self?.webView.reload()
        }
    }

    func focusSearch() {
        webView.evaluateJavaScript("""
            (function () {
              var ev = new KeyboardEvent('keydown', { key: '/', code: 'Slash', bubbles: true, cancelable: true });
              document.dispatchEvent(ev);
            })();
        """, completionHandler: nil)
    }

    func navigateBack() {
        webView.evaluateJavaScript("""
            (function () {
              var ev = new KeyboardEvent('keydown', { key: 'Escape', keyCode: 27, which: 27, bubbles: true, cancelable: true });
              document.dispatchEvent(ev);
            })();
        """, completionHandler: nil)
    }

    func requestShutdown(completion: @escaping () -> Void) {
        if !playback.isActive || webView == nil || currentServerURL == nil {
            playback.reset()
            completion()
            return
        }
        pendingShutdownCallbacks.append(completion)
        if pendingShutdownCallbacks.count > 1 { return }

        let timeout = DispatchWorkItem { [weak self] in
            self?.completeShutdown()
        }
        shutdownTimeout = timeout
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2, execute: timeout)

        webView.evaluateJavaScript("""
            (function () {
              try {
                if (window.spectrePlayerShutdown) {
                  var p = window.spectrePlayerShutdown();
                  if (p && typeof p.then === 'function') {
                    p.finally(function () { window.spectreMac && window.spectreMac.notifyShutdownDone(); });
                    return true;
                  }
                }
              } catch (_) {}
              window.spectreMac && window.spectreMac.notifyShutdownDone();
              return false;
            })();
        """) { [weak self] _, err in
            if err != nil {
                self?.completeShutdown()
            }
        }
    }

    private func completeShutdown() {
        shutdownTimeout?.cancel()
        shutdownTimeout = nil
        playback.reset()
        let cbs = pendingShutdownCallbacks
        pendingShutdownCallbacks.removeAll()
        cbs.forEach { $0() }
    }

    // MARK: - BridgeDelegate

    func bridgeDidUpdatePlayback(active: Bool, playing: Bool, title: String, subtitle: String) {
        playback.update(active: active, playing: playing, title: title, subtitle: subtitle)
    }

    func bridgeRequestedToggleFullscreen() {
        window?.toggleFullScreen(nil)
    }

    func bridgeRequestedSwitchServer() {
        onRequestServerDialog?()
    }

    func bridgeDidFinishShutdown() {
        completeShutdown()
    }

    func bridgeDidBecomeReady() {
        restoreFocus()
    }

    // MARK: - NSWindowDelegate

    func windowDidBecomeKey(_ notification: Notification) { restoreFocus() }
    func windowDidMiniaturize(_ notification: Notification) { updateDisplayActivity(notification.name) }
    func windowDidDeminiaturize(_ notification: Notification) { updateDisplayActivity(notification.name) }
    func windowDidEnterFullScreen(_ notification: Notification) { pushStateToWeb(); restoreFocus() }
    func windowDidExitFullScreen(_ notification: Notification) { pushStateToWeb(); restoreFocus() }
    func windowDidResize(_ notification: Notification) { pushStateToWeb() }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if isTearingDown || !playback.isActive {
            return true
        }
        isTearingDown = true
        requestShutdown { [weak self] in
            guard let self else { return }
            self.window?.close()
            self.isTearingDown = false
        }
        return false
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
        restoreFocus()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        hasLoadedOnce = true
        pushStateToWeb(force: true)
        if isDisplayInactive { pushDisplayActivityToWeb() }
        restoreFocus()
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        handleLoadError(error)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        handleLoadError(error)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        playback.reset()
        if currentServerURL != nil {
            webView.reload()
        } else {
            connect(forceReset: true)
        }
    }

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else {
            decisionHandler(.cancel)
            return
        }
        if navigationAction.targetFrame == nil {
            if let scheme = url.scheme?.lowercased(), (scheme == "http" || scheme == "https") {
                NSWorkspace.shared.open(url)
            }
            decisionHandler(.cancel)
            return
        }
        if navigationAction.targetFrame?.isMainFrame == true {
            guard let origin = trustedOrigin,
                  url.scheme?.lowercased() == origin.scheme,
                  url.host.map(SpectreBridge.normalizedHost) == origin.host,
                  (url.port ?? (origin.scheme == "https" ? 443 : 80)) == origin.port else {
                decisionHandler(.cancel)
                return
            }
        }
        decisionHandler(.allow)
    }

    private func handleLoadError(_ error: Error) {
        let nsErr = error as NSError
        if nsErr.domain == NSURLErrorDomain && nsErr.code == NSURLErrorCancelled {
            return
        }
        playback.reset()
        if !hasLoadedOnce {
            splash.showError(error.localizedDescription)
        }
    }

    // MARK: - WKUIDelegate

    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url,
           let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https") {
            NSWorkspace.shared.open(url)
        }
        return nil
    }
}
