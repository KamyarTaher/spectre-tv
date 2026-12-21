import AppKit
import CoreGraphics
import Foundation

// Renders the Spectre TV macOS squircle icon (1024px) plus square / maskable PWA icons.
// Usage: swift render_icon.swift <emblem_path> <out_mac_1024.png> [out_square_512.png] [out_maskable_512.png]
guard CommandLine.arguments.count >= 3 else {
    fputs("Usage: render_icon.swift <emblem_path> <out_mac_1024.png> [out_square_512.png] [out_maskable_512.png]\n", stderr)
    exit(1)
}
let emblemPath = CommandLine.arguments[1]
let outMac = CommandLine.arguments[2]
let outSquare = CommandLine.arguments.count >= 4 ? CommandLine.arguments[3] : nil
let outMaskable = CommandLine.arguments.count >= 5 ? CommandLine.arguments[4] : nil

guard let emblemImg = NSImage(contentsOfFile: emblemPath),
      let emblemCG = emblemImg.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    fputs("Failed to load emblem image: \(emblemPath)\n", stderr)
    exit(1)
}

func renderIcon(size: Int, squircle: Bool, emblemScale: CGFloat) -> Data? {
    let s = CGFloat(size)
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: size,
        pixelsHigh: size,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else { return nil }

    NSGraphicsContext.saveGraphicsState()
    guard let nsCtx = NSGraphicsContext(bitmapImageRep: rep) else { return nil }
    NSGraphicsContext.current = nsCtx
    let ctx = nsCtx.cgContext
    ctx.interpolationQuality = .high
    ctx.setAllowsAntialiasing(true)
    ctx.setShouldAntialias(true)

    let pad = squircle ? s * 0.09765625 : 0
    let card = CGRect(x: pad, y: pad, width: s - 2 * pad, height: s - 2 * pad)
    let radius = squircle ? card.width * 0.2237 : 0
    let path = squircle ? CGPath(roundedRect: card, cornerWidth: radius, cornerHeight: radius, transform: nil)
                        : CGPath(rect: card, transform: nil)

    if squircle {
        ctx.saveGState()
        ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.018), blur: s * 0.036,
                      color: CGColor(red: 0, green: 0, blue: 0, alpha: 0.55))
        ctx.addPath(path)
        ctx.setFillColor(CGColor(red: 0.043, green: 0.047, blue: 0.063, alpha: 1))
        ctx.fillPath()
        ctx.restoreGState()
    }

    ctx.saveGState()
    ctx.addPath(path)
    ctx.clip()

    let cs = CGColorSpaceCreateDeviceRGB()
    if let bgGrad = CGGradient(
        colorsSpace: cs,
        colors: [
            CGColor(red: 0.10, green: 0.02, blue: 0.035, alpha: 1),
            CGColor(red: 0.043, green: 0.047, blue: 0.063, alpha: 1),
            CGColor(red: 0.025, green: 0.027, blue: 0.036, alpha: 1),
        ] as CFArray,
        locations: [0.0, 0.55, 1.0]
    ) {
        let center = CGPoint(x: card.midX, y: card.midY + card.height * 0.04)
        ctx.drawRadialGradient(bgGrad, startCenter: center, startRadius: 0,
                               endCenter: center, endRadius: card.width * 0.72,
                               options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    }

    if let glow = CGGradient(
        colorsSpace: cs,
        colors: [
            CGColor(red: 0.85, green: 0.05, blue: 0.10, alpha: 0.34),
            CGColor(red: 0.50, green: 0.02, blue: 0.06, alpha: 0.12),
            CGColor(red: 0.0, green: 0.0, blue: 0.0, alpha: 0.0),
        ] as CFArray,
        locations: [0.0, 0.48, 1.0]
    ) {
        let center = CGPoint(x: card.midX, y: card.midY)
        ctx.drawRadialGradient(glow, startCenter: center, startRadius: 0,
                               endCenter: center, endRadius: card.width * 0.44,
                               options: [])
    }

    let ew = card.width * emblemScale
    let eh = card.height * emblemScale
    let eRect = CGRect(x: card.midX - ew / 2, y: card.midY - eh / 2, width: ew, height: eh)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.012), blur: s * 0.028,
                  color: CGColor(red: 0, green: 0, blue: 0, alpha: 0.58))
    ctx.draw(emblemCG, in: eRect)
    ctx.restoreGState()

    if squircle {
        ctx.addPath(path)
        ctx.setLineWidth(max(2.0, s * 0.004))
        ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.12))
        ctx.strokePath()
    }
    ctx.restoreGState()
    NSGraphicsContext.restoreGraphicsState()

    return rep.representation(using: .png, properties: [:])
}

if let macData = renderIcon(size: 1024, squircle: true, emblemScale: 0.76) {
    try macData.write(to: URL(fileURLWithPath: outMac))
}
if let outSquare, let sqData = renderIcon(size: 512, squircle: false, emblemScale: 0.78) {
    try sqData.write(to: URL(fileURLWithPath: outSquare))
}
if let outMaskable, let mData = renderIcon(size: 512, squircle: false, emblemScale: 0.60) {
    try mData.write(to: URL(fileURLWithPath: outMaskable))
}
