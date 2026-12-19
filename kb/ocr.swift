// kb 的本地识别：macOS 自带的 Vision 离线读文字，PDF 先用 PDFKit 画成图，不联网。
// 用法：ocr [页,页…] < 图片或 PDF；每页输出一行 JSON：{"page", "text": [{"s", "c", "x", "y", "w", "h"}], "error"}，坐标从左上角起，0 到 1
import CoreGraphics
import Foundation
import ImageIO
import PDFKit
import Vision

func read(_ image: CGImage) throws -> [[String: Any]] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false  // 型号不要被“纠正”成单词
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
    return (request.results ?? []).compactMap { seen in
        guard let best = seen.topCandidates(1).first else { return nil }
        let b = seen.boundingBox
        return ["s": best.string, "c": Double(best.confidence), "x": b.minX, "y": 1 - b.maxY, "w": b.width, "h": b.height]
    }
}

func draw(_ page: PDFPage) -> CGImage? {
    let box = page.bounds(for: .mediaBox)
    let turned = page.rotation % 180 != 0
    let size = turned ? CGSize(width: box.height, height: box.width) : box.size
    let scale = 2400 / max(size.width, size.height, 1)
    guard let ctx = CGContext(data: nil, width: max(1, Int(size.width * scale)), height: max(1, Int(size.height * scale)), bitsPerComponent: 8, bytesPerRow: 0,
                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: ctx.width, height: ctx.height))
    ctx.scaleBy(x: scale, y: scale)
    page.draw(with: .mediaBox, to: ctx)
    return ctx.makeImage()
}

func emit(_ row: [String: Any]) {
    print(String(data: try! JSONSerialization.data(withJSONObject: row), encoding: .utf8)!)
}

func show(_ n: Int, _ image: CGImage?) {
    guard let image = image else { return emit(["page": n, "text": [], "error": "打不开"]) }
    do { emit(["page": n, "text": try read(image)]) } catch { emit(["page": n, "text": [], "error": "识别失败"]) }
}

let data = FileHandle.standardInput.readDataToEndOfFile()
let wanted = Set((CommandLine.arguments.dropFirst().first ?? "").split(separator: ",").compactMap { Int($0) })
if data.prefix(1024).range(of: Data("%PDF-".utf8)) != nil {
    guard let doc = PDFDocument(data: data), !doc.isLocked else { emit(["page": 0, "text": [], "error": "打不开"]); exit(1) }
    for n in 0..<doc.pageCount where wanted.isEmpty || wanted.contains(n + 1) {
        autoreleasepool { show(n + 1, doc.page(at: n).flatMap(draw)) }
    }
} else {
    let options = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true, kCGImageSourceThumbnailMaxPixelSize: 5000] as CFDictionary
    show(1, CGImageSourceCreateWithData(data as CFData, nil).flatMap { CGImageSourceCreateThumbnailAtIndex($0, 0, options) })
}
