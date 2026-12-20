// device 的本地识别：用 macOS 自带的 Vision 框架离线读文字和条码，不联网。
// 用法：ocr <图片>...；每张图输出一行 JSON：{"file", "text": [{"s", "c"}], "codes": [{"s", "kind"}], "error"}
import Foundation
import Vision

func read(_ path: String) -> [String: Any] {
    var out: [String: Any] = ["file": path, "text": [], "codes": []]
    let url = URL(fileURLWithPath: path)
    let handler = VNImageRequestHandler(url: url, options: [:])
    let text = VNRecognizeTextRequest()
    text.recognitionLevel = .accurate
    text.usesLanguageCorrection = false  // 编号不要被“纠正”成单词
    text.recognitionLanguages = ["zh-Hans", "en-US"]
    let codes = VNDetectBarcodesRequest()
    do {
        try handler.perform([text, codes])
    } catch {
        out["error"] = "\(error.localizedDescription)"
        return out
    }
    out["text"] = (text.results ?? []).compactMap { obs -> [String: Any]? in
        guard let best = obs.topCandidates(1).first else { return nil }
        return ["s": best.string, "c": Double(best.confidence)]
    }
    out["codes"] = (codes.results ?? []).compactMap { obs -> [String: Any]? in
        guard let payload = obs.payloadStringValue else { return nil }
        return ["s": payload, "kind": obs.symbology.rawValue]
    }
    return out
}

for path in CommandLine.arguments.dropFirst() {
    let data = try! JSONSerialization.data(withJSONObject: read(path), options: [])
    print(String(data: data, encoding: .utf8)!)
}
