// Minimal Apple Vision CLI used to re-check the pyobjc results of the first prototype.
// Build: swiftc -O vision_cli.swift -o $WORK/vision_cli
// Usage: vision_cli <list.txt> [tile_px] [requests]
//   list.txt: one image path per line. Output: one JSON object per line on stdout.
//   tile_px:  0 (default) = full image only; N = also run face detection on overlapping NxN tiles
//             (25% overlap), returned separately as "faces_tiles".
//   requests: comma list of face,hum_ub,hum_full,pose (default all).
// All boxes are [x1, y1, x2, y2, confidence] in top-left-origin pixel coordinates of the image as
// stored (EXIF orientation is NOT applied - same as the WIDER FACE annotations).
import CoreGraphics
import Foundation
import ImageIO
import Vision

func loadImage(_ path: String) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(src, 0, nil)
}

func toPx(_ r: CGRect, _ w: Int, _ h: Int, _ ox: Int = 0, _ oy: Int = 0) -> [Double] {
    let x1 = Double(r.origin.x) * Double(w) + Double(ox)
    let y1 = (1.0 - Double(r.origin.y) - Double(r.size.height)) * Double(h) + Double(oy)
    return [x1, y1, x1 + Double(r.size.width) * Double(w), y1 + Double(r.size.height) * Double(h)]
}

func faces(_ img: CGImage, _ ox: Int = 0, _ oy: Int = 0) -> [[Double]] {
    let req = VNDetectFaceRectanglesRequest()
    req.revision = VNDetectFaceRectanglesRequestRevision3
    let h = VNImageRequestHandler(cgImage: img, options: [:])
    do { try h.perform([req]) } catch { FileHandle.standardError.write("face err \(error)\n".data(using: .utf8)!); return [] }
    return (req.results ?? []).map { toPx($0.boundingBox, img.width, img.height, ox, oy) + [Double($0.confidence)] }
}

func humans(_ img: CGImage, upper: Bool) -> [[Double]] {
    let req = VNDetectHumanRectanglesRequest()
    req.revision = VNDetectHumanRectanglesRequestRevision2
    req.upperBodyOnly = upper
    let h = VNImageRequestHandler(cgImage: img, options: [:])
    do { try h.perform([req]) } catch { return [] }
    return (req.results ?? []).map { toPx($0.boundingBox, img.width, img.height) + [Double($0.confidence)] }
}

let headJoints: [VNHumanBodyPoseObservation.JointName] = [.nose, .leftEye, .rightEye, .leftEar, .rightEar, .neck,
                                                          .leftShoulder, .rightShoulder]

func pose(_ img: CGImage) -> [[[Double]]] {
    // per person: 8 joints [x, y, conf] (conf 0 = missing), order = headJoints
    let req = VNDetectHumanBodyPoseRequest()
    let h = VNImageRequestHandler(cgImage: img, options: [:])
    do { try h.perform([req]) } catch { return [] }
    var out: [[[Double]]] = []
    for o in req.results ?? [] {
        var person: [[Double]] = []
        let pts = (try? o.recognizedPoints(.all)) ?? [:]
        for j in headJoints {
            if let p = pts[j], p.confidence > 0 {
                person.append([Double(p.location.x) * Double(img.width), (1 - Double(p.location.y)) * Double(img.height),
                               Double(p.confidence)])
            } else {
                person.append([0, 0, 0])
            }
        }
        out.append(person)
    }
    return out
}

func tiles(_ w: Int, _ h: Int, _ t: Int) -> [(Int, Int, Int, Int)] {
    let tt = min(t, w, h)
    let step = Int(Double(tt) * 0.75)
    var xs = Array(stride(from: 0, through: max(0, w - tt), by: step))
    var ys = Array(stride(from: 0, through: max(0, h - tt), by: step))
    if xs.last! + tt < w { xs.append(w - tt) }
    if ys.last! + tt < h { ys.append(h - tt) }
    var out: [(Int, Int, Int, Int)] = []
    for y in ys { for x in xs { out.append((x, y, tt, tt)) } }
    return out
}

let args = CommandLine.arguments
guard args.count >= 2, let list = try? String(contentsOfFile: args[1], encoding: .utf8) else {
    print("usage: vision_cli <list.txt> [tile_px] [face,hum_ub,hum_full,pose]"); exit(2)
}
let tilePx = args.count >= 3 ? Int(args[2]) ?? 0 : 0
let reqs = Set((args.count >= 4 ? args[3] : "face,hum_ub,hum_full,pose").split(separator: ",").map(String.init))
for path in list.split(separator: "\n").map(String.init) where !path.isEmpty {
    autoreleasepool {
        guard let img = loadImage(path) else { print("{\"path\":\"\(path)\",\"error\":\"load\"}"); return }
        var rec: [String: Any] = ["path": path, "w": img.width, "h": img.height]
        var ms: [String: Double] = [:]
        func timed<T>(_ k: String, _ f: () -> T) -> T {
            let t0 = Date(); let r = f(); ms[k] = Date().timeIntervalSince(t0) * 1000; return r
        }
        if reqs.contains("face") { rec["faces"] = timed("face") { faces(img) } }
        if reqs.contains("face") && tilePx > 0 {
            rec["faces_tiles"] = timed("face_tiles") { () -> [[Double]] in
                var all: [[Double]] = []
                for (x, y, tw, th) in tiles(img.width, img.height, tilePx) {
                    if let c = img.cropping(to: CGRect(x: x, y: y, width: tw, height: th)) { all += faces(c, x, y) }
                }
                return all
            }
        }
        if reqs.contains("hum_ub") { rec["hum_ub"] = timed("hum_ub") { humans(img, upper: true) } }
        if reqs.contains("hum_full") { rec["hum_full"] = timed("hum_full") { humans(img, upper: false) } }
        if reqs.contains("pose") { rec["pose"] = timed("pose") { pose(img) } }
        rec["ms"] = ms
        let d = try! JSONSerialization.data(withJSONObject: rec)
        print(String(data: d, encoding: .utf8)!)
        fflush(stdout)
    }
}
