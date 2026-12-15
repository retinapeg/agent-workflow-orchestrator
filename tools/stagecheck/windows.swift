import CoreGraphics
import Foundation
// Lists on-screen windows by owning application: size and position are readable without
// screen-recording permission (window titles are not).
let options: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
let windows = CGWindowListCopyWindowInfo(options, kCGNullWindowID) as? [[String: Any]] ?? []
for window in windows {
    let owner = window[kCGWindowOwnerName as String] as? String ?? ""
    guard owner.contains("Agent Workflow") else { continue }
    let bounds = window[kCGWindowBounds as String] as? [String: Any] ?? [:]
    let layer = window[kCGWindowLayer as String] as? Int ?? -1
    let number = window[kCGWindowNumber as String] as? Int ?? 0
    print("window \(number) owner=\(owner) layer=\(layer) bounds=\(bounds["Width"] ?? 0)x\(bounds["Height"] ?? 0) at \(bounds["X"] ?? 0),\(bounds["Y"] ?? 0)")
}
