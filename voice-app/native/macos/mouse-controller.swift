import Foundation
import CoreGraphics

// mouse-controller: native cursor + typing control via CGEvent.
// Runs under the app's Accessibility permission (same as key-poster/globe-listener),
// so a separately-spawned helper doesn't need its own grant.
//
// Usage:
//   mouse-controller pos                 → print current cursor "x y"
//   mouse-controller move <x> <y>        → warp cursor to (x,y), print resulting "x y"
//   mouse-controller click <x> <y>       → move + left click
//   mouse-controller doubleclick <x> <y> → move + double click
//   mouse-controller rightclick <x> <y>  → move + right click
//   mouse-controller type <text...>      → type unicode text at the cursor/focus
//
// Coordinates are global screen points (top-left origin), matching what a
// vision model returns for [POINT:x,y] over a screenshot.

let args = CommandLine.arguments
guard args.count >= 2 else {
    fputs("Usage: mouse-controller <pos|move|click|doubleclick|rightclick|type> ...\n", stderr)
    exit(1)
}

let src = CGEventSource(stateID: .combinedSessionState)

func currentPos() -> CGPoint {
    return CGEvent(source: nil)?.location ?? .zero
}

func warp(_ x: Double, _ y: Double) {
    let p = CGPoint(x: x, y: y)
    CGWarpMouseCursorPosition(p)
    CGAssociateMouseAndMouseCursorPosition(1)
}

func postMouse(_ type: CGEventType, _ p: CGPoint, _ button: CGMouseButton, clicks: Int64 = 1) {
    guard let e = CGEvent(mouseEventSource: src, mouseType: type, mouseCursorPosition: p, mouseButton: button) else { return }
    if clicks > 1 { e.setIntegerValueField(.mouseEventClickState, value: clicks) }
    e.post(tap: .cgSessionEventTap)
}

func leftClick(_ p: CGPoint, clicks: Int64 = 1) {
    warp(p.x, p.y)
    usleep(20_000)
    for i in 1...clicks {
        postMouse(.leftMouseDown, p, .left, clicks: i)
        usleep(15_000)
        postMouse(.leftMouseUp, p, .left, clicks: i)
        usleep(40_000)
    }
}

func rightClick(_ p: CGPoint) {
    warp(p.x, p.y)
    usleep(20_000)
    postMouse(.rightMouseDown, p, .right)
    usleep(15_000)
    postMouse(.rightMouseUp, p, .right)
}

func typeText(_ s: String) {
    for chunk in s.unicodeScalars.map({ String($0) }) {
        guard let down = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true),
              let up = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false) else { continue }
        var utf16 = Array(chunk.utf16)
        down.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: &utf16)
        up.keyboardSetUnicodeString(stringLength: utf16.count, unicodeString: &utf16)
        down.post(tap: .cgSessionEventTap)
        up.post(tap: .cgSessionEventTap)
        usleep(4_000)
    }
}

let cmd = args[1].lowercased()

func xy() -> CGPoint {
    guard args.count >= 4, let x = Double(args[2]), let y = Double(args[3]) else {
        fputs("Need <x> <y>\n", stderr); exit(1)
    }
    return CGPoint(x: x, y: y)
}

switch cmd {
case "screen":
    // main display bounds in POINTS (logical), for scaling image-pixel coords
    let b = CGDisplayBounds(CGMainDisplayID())
    print("\(Int(b.width)) \(Int(b.height))")
case "pos":
    let p = currentPos(); print("\(Int(p.x)) \(Int(p.y))")
case "move":
    let p = xy(); warp(p.x, p.y); let n = currentPos(); print("\(Int(n.x)) \(Int(n.y))")
case "click":
    leftClick(xy()); print("ok")
case "doubleclick":
    leftClick(xy(), clicks: 2); print("ok")
case "rightclick":
    rightClick(xy()); print("ok")
case "type":
    let text = args[2...].joined(separator: " "); typeText(text); print("ok")
default:
    fputs("Unknown command: \(cmd)\n", stderr); exit(1)
}
