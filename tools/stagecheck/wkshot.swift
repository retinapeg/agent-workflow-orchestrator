// Render a page in WebKit (the engine the application's window uses), off screen, and report
// what happened: a picture, any script errors, and the value of a script run in the page.
// Usage: wkshot <url> <out.png> <seconds to wait> [script to run before the picture]
import AppKit
import WebKit

final class Shot: NSObject, WKNavigationDelegate, WKScriptMessageHandler, WKUIDelegate {
    let web: WKWebView
    let window: NSWindow
    var errors: [String] = []
    let out: String
    let wait: Double
    let script: String?
    let after: Double
    var finalScript: String?

    init(url: URL, out: String, wait: Double, script: String?, after: Double) {
        self.after = after
        self.out = out
        self.wait = wait
        self.script = script
        let configuration = WKWebViewConfiguration()
        if ProcessInfo.processInfo.environment["WK_VISIBLE_TIMERS"] != nil {
            // Behave like a window the user can see: WebKit slows the timers of hidden pages.
            configuration.preferences.setValue(false, forKey: "hiddenPageDOMTimerThrottlingEnabled")
            configuration.preferences.setValue(false, forKey: "pageVisibilityBasedProcessSuppressionEnabled")
        }
        let capture = """
            window.addEventListener("error", (e) => window.webkit.messageHandlers.errors.postMessage(String(e.message) + " @" + e.lineno));
            window.addEventListener("unhandledrejection", (e) => window.webkit.messageHandlers.errors.postMessage("rejection: " + String(e.reason)));
            """
        configuration.userContentController.addUserScript(
            WKUserScript(source: capture, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        web = WKWebView(frame: NSRect(x: 0, y: 0, width: 1280, height: 820), configuration: configuration)
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 820),
                          styleMask: [.borderless], backing: .buffered, defer: false)
        super.init()
        configuration.userContentController.add(self, name: "errors")
        web.navigationDelegate = self
        web.uiDelegate = self
        window.contentView = web
        web.load(URLRequest(url: url))
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        errors.append(String(describing: message.body))
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) { self.runScript() }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        print("LOAD FAILED: \(error.localizedDescription)")
        exit(2)
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        print("CONFIRM ASKED: \(message.replacingOccurrences(of: "\n", with: " | "))")
        completionHandler(true)
    }

    func runScript() {
        guard let script = script else { return snapshot() }
        web.evaluateJavaScript(script) { value, error in
            if let error = error { print("SCRIPT ERROR: \(error)") } else { print("SCRIPT VALUE: \(value ?? "nil")") }
            DispatchQueue.main.asyncAfter(deadline: .now() + self.after) { self.snapshot() }
        }
    }

    func snapshot() {
        guard let last = finalScript else { return takePicture() }
        web.evaluateJavaScript(last) { value, error in
            print("FINAL VALUE: \(value ?? error ?? "nil")")
            self.takePicture()
        }
    }

    func takePicture() {
        web.takeSnapshot(with: nil) { image, error in
            if let tiff = image?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
                let png = rep.representation(using: .png, properties: [:]) {
                try? png.write(to: URL(fileURLWithPath: self.out))
                print("SNAPSHOT: \(self.out)")
            } else {
                print("SNAPSHOT FAILED: \(String(describing: error))")
            }
            print("PAGE ERRORS: \(self.errors)")
            exit(0)
        }
    }
}

let arguments = CommandLine.arguments
let application = NSApplication.shared
application.setActivationPolicy(.prohibited)  // no Dock icon, no window on screen
let shot = Shot(url: URL(string: arguments[1])!, out: arguments[2], wait: Double(arguments[3]) ?? 3,
                script: arguments.count > 4 ? arguments[4] : nil,
                after: arguments.count > 5 ? Double(arguments[5]) ?? 1.2 : 1.2)
shot.finalScript = arguments.count > 6 ? arguments[6] : nil
application.run()
