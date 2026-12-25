import Foundation
import Vision

guard CommandLine.arguments.count == 2 else {
    fputs("Expected one image path.\n", stderr)
    exit(2)
}

let imageURL = URL(fileURLWithPath: CommandLine.arguments[1])
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
request.recognitionLanguages = ["en-US"]

do {
    let handler = VNImageRequestHandler(url: imageURL, options: [:])
    try handler.perform([request])
    let lines = (request.results ?? []).compactMap {
        $0.topCandidates(1).first?.string
    }
    let data = try JSONSerialization.data(withJSONObject: ["lines": lines])
    print(String(data: data, encoding: .utf8) ?? "{}")
} catch {
    fputs("OCR failed: \(error.localizedDescription)\n", stderr)
    exit(1)
}
