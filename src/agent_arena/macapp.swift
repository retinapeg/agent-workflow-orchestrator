// The window of Agent Workflow Orchestrator.
//
// Everything the application does lives in the Python package. This program only
//   1. starts the page server (the `backend` script beside it, which runs `team app --serve`),
//   2. waits for the line "READY <url>" that the server prints, and
//   3. shows that page in a window.
// Quitting closes the page server. Runs and the queue are processes of their own and carry on.
//
// `team app --install` builds this with the Swift compiler from Apple's Command Line Tools.
// It uses AppKit and WebKit, which are part of macOS, and nothing else.

import AppKit
import WebKit

let appName = "Agent Workflow Orchestrator"

// MARK: - The icon (the installer runs `<this program> --icon out.png` to get it)

func drawIcon(pixels: Int) -> NSBitmapImageRep? {
    guard let image = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8,
        samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
        bytesPerRow: 0, bitsPerPixel: 0)
    else { return nil }
    image.size = NSSize(width: pixels, height: pixels)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: image)
    let side = CGFloat(pixels)

    // The rounded tile every macOS icon sits on, with the usual margin around it.
    let margin = side * 100 / 1024
    let tile = NSRect(x: margin, y: margin, width: side - 2 * margin, height: side - 2 * margin)
    let shape = NSBezierPath(roundedRect: tile, xRadius: side * 0.18, yRadius: side * 0.18)
    let top = NSColor(calibratedRed: 0.20, green: 0.44, blue: 0.88, alpha: 1)
    let bottom = NSColor(calibratedRed: 0.09, green: 0.17, blue: 0.42, alpha: 1)
    NSGradient(starting: top, ending: bottom)?.draw(in: shape, angle: -90)

    // The picture: one lead agent and the three workers it hands tasks to.
    let lead = NSPoint(x: side * 0.5, y: side * 0.665)
    let workers = [0.29, 0.5, 0.71].map { NSPoint(x: side * $0, y: side * 0.35) }
    NSColor.white.withAlphaComponent(0.8).setStroke()
    for worker in workers {
        let line = NSBezierPath()
        line.move(to: lead)
        line.line(to: worker)
        line.lineWidth = side * 0.026
        line.lineCapStyle = .round
        line.stroke()
    }
    NSColor.white.setFill()
    func dot(_ centre: NSPoint, _ radius: CGFloat) {
        NSBezierPath(ovalIn: NSRect(
            x: centre.x - radius, y: centre.y - radius, width: 2 * radius, height: 2 * radius)).fill()
    }
    dot(lead, side * 0.098)
    for worker in workers { dot(worker, side * 0.068) }
    NSGraphicsContext.restoreGraphicsState()
    return image
}

// MARK: - Reading the server's output a line at a time

final class LineReader {
    private var pending = Data()
    private let onLine: (String) -> Void

    init(onLine: @escaping (String) -> Void) { self.onLine = onLine }

    func feed(_ chunk: Data) {
        pending.append(chunk)
        while let newline = pending.firstIndex(of: 0x0A) {
            let line = String(decoding: pending[pending.startIndex..<newline], as: UTF8.self)
            pending.removeSubrange(pending.startIndex...newline)
            onLine(line)
        }
    }
}

// MARK: - Folder drops

// Take file drags before WebKit can insert a path in the prompt or navigate
// away from an unsaved conversation. Leave text selection and text drops alone.
private final class ProjectWebView: WKWebView {
    var onFolder: ((URL) -> Void)?

    private func folder(_ drag: NSDraggingInfo) -> URL? {
        let urls = drag.draggingPasteboard.readObjects(
            forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL]
        guard let urls = urls, urls.count == 1,
            (try? urls[0].resourceValues(forKeys: [.isDirectoryKey]))?.isDirectory == true
        else { return nil }
        return urls[0]
    }

    private func hasFiles(_ drag: NSDraggingInfo) -> Bool {
        drag.draggingPasteboard.types?.contains(.fileURL) == true
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard hasFiles(sender) else { return super.draggingEntered(sender) }
        return folder(sender) == nil ? [] : .copy
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard hasFiles(sender) else { return super.draggingUpdated(sender) }
        return folder(sender) == nil ? [] : .copy
    }

    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard hasFiles(sender) else { return super.prepareForDragOperation(sender) }
        return folder(sender) != nil
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard hasFiles(sender) else { return super.performDragOperation(sender) }
        guard let url = folder(sender) else { return false }
        onFolder?(url)
        return true
    }
}

// MARK: - The application

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate,
    WKScriptMessageHandlerWithReply
{
    private var window: NSWindow!
    private var web: ProjectWebView!
    private var pageReady = false
    private var pendingFolder: String?
    private var backend: Process?
    private var keepOpen: Pipe?  // the server stops when this closes, which is when we exit
    private var reader: LineReader?
    private var page: URL?  // where the server said the page is
    private var started = Date()  // when the server was last started
    private var restarts = 0
    private var retries = 0
    private let log = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent(".team/app.log")

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        buildWindow()
        startBackend()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        if !hasVisibleWindows { window.makeKeyAndOrderFront(nil) }
        return true
    }

    // macOS may deliver a Dock drop before applicationDidFinishLaunching.
    func application(_ application: NSApplication, open urls: [URL]) {
        guard urls.count == 1, let url = urls.first, url.isFileURL,
            (try? url.resourceValues(forKeys: [.isDirectoryKey]))?.isDirectory == true
        else { return }
        openProject(url.path)
    }

    func applicationWillTerminate(_ notification: Notification) {
        backend?.terminationHandler = nil
        backend?.terminate()
    }

    // MARK: The window

    private func buildWindow() {
        let configuration = WKWebViewConfiguration()
        configuration.userContentController.addScriptMessageHandler(
            self, contentWorld: .page, name: "native")
        web = ProjectWebView(frame: .zero, configuration: configuration)
        web.registerForDraggedTypes(web.registeredDraggedTypes + [.fileURL])
        web.onFolder = { [weak self] url in self?.openProject(url.path) }
        web.navigationDelegate = self
        web.uiDelegate = self
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1280, height: 820),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered, defer: false)
        window.title = appName
        // One surface from the top edge down, as in the design: the title bar keeps its
        // three buttons and takes the stage's own colour, with no title written across it.
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = NSColor(name: nil) { appearance in
            let dark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return dark
                ? NSColor(srgbRed: 0.086, green: 0.086, blue: 0.094, alpha: 1)  // #161618
                : NSColor(srgbRed: 0.922, green: 0.922, blue: 0.937, alpha: 1)  // #ebebef
        }
        window.minSize = NSSize(width: 860, height: 560)
        window.isReleasedWhenClosed = false
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("main")  // remember where the window was
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        show("Starting…")
    }

    private func show(_ title: String, detail: String = "") {
        func safe(_ text: String) -> String {
            text.replacingOccurrences(of: "&", with: "&amp;")
                .replacingOccurrences(of: "<", with: "&lt;")
        }
        let html = """
            <!doctype html><meta charset="utf-8"><style>
            html { color-scheme: light dark; }
            body { font: 15px -apple-system, sans-serif; margin: 0; height: 100vh; display: grid;
              place-items: center; background: #f6f5f1; color: #6b675e; }
            @media (prefers-color-scheme: dark) { body { background: #15161a; color: #9a978f; } }
            b { display: block; font-size: 17px; margin-bottom: 10px; }
            pre { white-space: pre-wrap; font: 12px ui-monospace, Menlo, monospace; max-width: 680px; }
            </style><div><b>\(safe(title))</b><pre>\(safe(detail))</pre></div>
            """
        web.loadHTMLString(html, baseURL: nil)
    }

    // MARK: The page server

    private func startBackend() {
        guard let script = Bundle.main.url(forResource: "backend", withExtension: nil) else {
            show("This copy of the application is incomplete.",
                 detail: "Install it again from a terminal:  team app --install")
            return
        }
        let process = Process()
        let output = Pipe()
        let input = Pipe()
        process.executableURL = script
        process.standardOutput = output
        process.standardInput = input
        let lines = LineReader { [weak self, weak process] line in
            guard line.hasPrefix("READY "),
                let url = URL(string: line.dropFirst(6).trimmingCharacters(in: .whitespaces)),
                let port = url.port, (1...65535).contains(port),
                url.absoluteString == "http://127.0.0.1:\(port)/"
            else { return }
            DispatchQueue.main.async {
                guard let owner = self, let server = process, owner.backend === server,
                    owner.page == nil else { return }
                owner.open(url)
            }
        }
        output.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty { handle.readabilityHandler = nil } else { lines.feed(chunk) }
        }
        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.backendEnded() }
        }
        do {
            try process.run()
            backend = process
            keepOpen = input
            reader = lines
            started = Date()
        } catch {
            show("The application could not start.", detail: error.localizedDescription)
        }
    }

    private func open(_ url: URL) {
        page = url
        pageReady = false
        retries = 0
        web.load(URLRequest(url: url))
    }

    // The server is ours alone and only stops when we quit, so this is always unexpected.
    private func backendEnded() {
        backend = nil
        if Date().timeIntervalSince(started) > 60 { restarts = 0 }  // it had been running fine
        if restarts < 2 {  // bring it back; the page reloads when it says READY again
            restarts += 1
            page = nil
            startBackend()
            return
        }
        show("The page server stopped and could not be restarted.",
             detail: "Last lines of \(log.path):\n\n" + logTail())
    }

    private func logTail() -> String {
        guard let data = try? Data(contentsOf: log) else { return "(no log yet)" }
        return String(decoding: data.suffix(1500), as: UTF8.self)
    }

    // MARK: Navigation

    func webView(
        _ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if url.scheme == "about" || isOurPage(url) { return decisionHandler(.allow) }
        if url.scheme == "http" || url.scheme == "https" { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)  // anything else is not this application's page
    }

    func webView(
        _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        guard let url = page, retries < 12 else {
            show("The page could not be loaded.", detail: error.localizedDescription)
            return
        }
        retries += 1  // the server said READY a moment before it began answering
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            self?.web.load(URLRequest(url: url))
        }
    }

    // MARK: Things the page asks the window to do

    func webView(
        _ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.runModal()
        completionHandler()
    }

    func webView(
        _ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    private func isOurPage(_ url: URL?) -> Bool {
        guard let page = page, let url = url else { return false }
        return url.scheme == page.scheme && url.host == page.host && url.port == page.port
    }

    private func openProject(_ path: String) {
        guard pageReady, isOurPage(web.url) else {
            pendingFolder = path
            return
        }
        guard window.attachedSheet == nil else {
            NSSound.beep()
            return
        }
        window.makeKeyAndOrderFront(nil)
        // Pass the file path as data. Finder names may include quotes and newlines.
        web.callAsyncJavaScript(
            "window.dispatchEvent(new CustomEvent('stage-open-folder', {detail: path}))",
            arguments: ["path": path], in: nil, in: .page, completionHandler: nil)
    }

    func userContentController(
        _ userContentController: WKUserContentController, didReceive message: WKScriptMessage,
        replyHandler: @escaping (Any?, String?) -> Void
    ) {
        guard message.frameInfo.isMainFrame, isOurPage(message.frameInfo.request.url),
            let request = message.body as? [String: Any]
        else { return replyHandler(nil, "unexpected page") }
        if request["command"] as? String == "ready" {
            pageReady = true
            replyHandler(true, nil)
            if let path = pendingFolder {
                pendingFolder = nil
                openProject(path)
            }
            return
        }
        guard request["command"] as? String == "chooseFolder", window.attachedSheet == nil
        else { return replyHandler(nil, "unknown request or dialog already open") }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Choose"
        panel.message = "Choose the project's folder"
        panel.beginSheetModal(for: window) { answer in
            replyHandler(answer == .OK ? panel.url?.path : nil, nil)
        }
    }

    // MARK: The menu bar

    @objc private func chooseFolder() { openProject("") }

    @objc private func reloadPage() {
        if let url = page { open(url) }
    }

    @objc private func zoomIn() { web.pageZoom = min(web.pageZoom + 0.1, 2.0) }
    @objc private func zoomOut() { web.pageZoom = max(web.pageZoom - 0.1, 0.6) }
    @objc private func zoomReset() { web.pageZoom = 1.0 }

    private func buildMenu() {
        let bar = NSMenu()
        func menu(_ title: String) -> NSMenu {
            let item = NSMenuItem()
            let submenu = NSMenu(title: title)
            item.submenu = submenu
            bar.addItem(item)
            return submenu
        }
        func add(_ menu: NSMenu, _ title: String, _ action: Selector, _ key: String = "") {
            let item = menu.addItem(withTitle: title, action: action, keyEquivalent: key)
            if action == #selector(chooseFolder) || action == #selector(reloadPage)
                || action == #selector(zoomIn)
                || action == #selector(zoomOut) || action == #selector(zoomReset)
            {
                item.target = self
            }
        }
        let application = menu(appName)
        add(application, "About \(appName)", #selector(NSApplication.orderFrontStandardAboutPanel(_:)))
        application.addItem(.separator())
        add(application, "Hide \(appName)", #selector(NSApplication.hide(_:)), "h")
        add(application, "Show All", #selector(NSApplication.unhideAllApplications(_:)))
        application.addItem(.separator())
        add(application, "Quit \(appName)", #selector(NSApplication.terminate(_:)), "q")

        let file = menu("File")
        add(file, "Open Folder…", #selector(chooseFolder), "o")

        let edit = menu("Edit")  // without these, Copy and Paste do not work in the page
        add(edit, "Undo", Selector(("undo:")), "z")
        add(edit, "Redo", Selector(("redo:")), "Z")
        edit.addItem(.separator())
        add(edit, "Cut", #selector(NSText.cut(_:)), "x")
        add(edit, "Copy", #selector(NSText.copy(_:)), "c")
        add(edit, "Paste", #selector(NSText.paste(_:)), "v")
        add(edit, "Select All", #selector(NSText.selectAll(_:)), "a")

        let view = menu("View")
        add(view, "Reload", #selector(reloadPage), "r")
        view.addItem(.separator())
        add(view, "Actual Size", #selector(zoomReset), "0")
        add(view, "Zoom In", #selector(zoomIn), "+")
        add(view, "Zoom Out", #selector(zoomOut), "-")

        let windowMenu = menu("Window")
        add(windowMenu, "Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")
        add(windowMenu, "Zoom", #selector(NSWindow.performZoom(_:)))
        add(windowMenu, "Close", #selector(NSWindow.performClose(_:)), "w")
        NSApp.mainMenu = bar
        NSApp.windowsMenu = windowMenu
    }
}

// MARK: - Start

if CommandLine.arguments.count == 3, CommandLine.arguments[1] == "--icon" {
    guard let image = drawIcon(pixels: 1024),
        let png = image.representation(using: .png, properties: [:]),
        (try? png.write(to: URL(fileURLWithPath: CommandLine.arguments[2]))) != nil
    else { exit(1) }
    exit(0)
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
