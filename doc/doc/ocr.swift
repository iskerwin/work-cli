// doc 的本地识别：macOS 自带的 Vision 离线读文字，PDF 先用 PDFKit 画成图，不联网。
// 用法：ocr <图片或 PDF>...；每页输出一行 JSON：{"file", "page", "text": [{"s", "c", "x", "y", "w", "h"}], "error"}，坐标从左上角起，0 到 1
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

func pages(_ path: String) -> [CGImage] {
    let url = URL(fileURLWithPath: path)
    if path.lowercased().hasSuffix(".pdf") {
        guard let doc = PDFDocument(url: url) else { return [] }
        return (0..<doc.pageCount).compactMap { n in
            guard let page = doc.page(at: n) else { return nil }
            let box = page.bounds(for: .mediaBox)
            let turned = page.rotation % 180 != 0
            let size = turned ? CGSize(width: box.height, height: box.width) : box.size
            let scale = 2400 / max(size.width, size.height)
            let w = Int(size.width * scale), h = Int(size.height * scale)
            guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
            ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
            ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
            ctx.scaleBy(x: scale, y: scale)
            page.draw(with: .mediaBox, to: ctx)
            return ctx.makeImage()
        }
    }
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                                                      kCGImageSourceThumbnailMaxPixelSize: 5000] as CFDictionary) else { return [] }
    return [image]
}

func emit(_ row: [String: Any]) {
    print(String(data: try! JSONSerialization.data(withJSONObject: row), encoding: .utf8)!)
}

for path in CommandLine.arguments.dropFirst() {
    let found = pages(path)
    if found.isEmpty { emit(["file": path, "page": 0, "text": [], "error": "打不开"]) }
    for (n, image) in found.enumerated() {
        do { emit(["file": path, "page": n + 1, "text": try read(image)]) } catch { emit(["file": path, "page": n + 1, "text": [], "error": "\(error.localizedDescription)"]) }
    }
}
