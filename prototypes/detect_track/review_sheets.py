"""Render review material for study_faces.py results (no detection re-run).

Per frame: <key>_chips.jpg  = grid of every cluster crop (2x context, upscaled to 96 px),
                              labelled "<id> <variant letters>" (f/t/u = YuNet full/tiles/up2, F/T/U = Vision)
           <key>_ov.jpg     = overview with thin boxes + small ids (for spotting MISSED faces),
                              split into halves/quadrants when the frame is large.
usage: python review_sheets.py [clip-substring ...]
"""
import json
import sys

from common import *

OUT = f"{WORK}/faces"
C = json.load(open(f"{OUT}/clusters.json"))
LET = {"Yf": "f", "Yt": "t", "Yu": "u", "Vf": "F", "Vt": "T", "Vu": "U"}
CH, COLS = 96, 12


def main():
    only = sys.argv[1:]
    byclip = {}
    for k, f in C.items():
        if only and not any(o in k for o in only):
            continue
        byclip.setdefault(f["clip"], []).append((k, f))
    for clip, items in byclip.items():
        grabbed = grab_frames_at(f"{SAMPLES}/{clip}", [f["t"] - 1e-3 for _, f in items])
        for (k, f), (_, img) in zip(items, grabbed):
            h, w = img.shape[:2]
            cl = f["clusters"]
            rows = max(1, (len(cl) + COLS - 1) // COLS)
            sheet = np.full((rows * (CH + 14), COLS * CH, 3), 40, np.uint8)
            for n, c in enumerate(cl):
                x1, y1, x2, y2 = c["box"]
                cx, cy, s = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, y2 - y1, 8) * 1.0
                a, b = int(max(0, cx - s)), int(max(0, cy - s))
                crop = img[b:int(min(h, cy + s)), a:int(min(w, cx + s))].copy()
                if crop.size == 0:
                    continue
                cv2.rectangle(crop, (int(x1 - a), int(y1 - b)), (int(x2 - a), int(y2 - b)), (0, 255, 0), 1)
                crop = cv2.resize(crop, (CH, CH), interpolation=cv2.INTER_CUBIC)
                r, q = divmod(n, COLS)
                sheet[r * (CH + 14) + 14:r * (CH + 14) + 14 + CH, q * CH:(q + 1) * CH] = crop
                lab = f"{c['id']} " + "".join(LET[v] for v in sorted(c["variants"], key=lambda v: "YfYtYuVfVtVu".index(v)))
                cv2.putText(sheet, lab, (q * CH + 2, r * (CH + 14) + 11), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1)
            cv2.imwrite(f"{OUT}/{k}_chips.jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
            vis = img.copy()
            for b in f["humans"]:
                cv2.rectangle(vis, (int(b[0]), int(b[1])), (int(b[2]), int(b[3])), (200, 0, 200), 1)
            for c in cl:
                x1, y1, x2, y2 = map(int, c["box"])
                cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 255), 1)
                cv2.putText(vis, str(c["id"]), (x1, max(9, y1 - 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 255, 255), 1)
            if max(h, w) <= 1300:
                cv2.imwrite(f"{OUT}/{k}_ov.jpg", vis, [cv2.IMWRITE_JPEG_QUALITY, 85])
            else:
                n = 0
                ph, pw = (h + 1) // 2, (w + 1) // 2
                for yy in (0, h - ph):
                    for xx in (0, w - pw):
                        crop = vis[yy:yy + ph, xx:xx + pw]
                        s = min(1.0, 1300 / max(crop.shape[:2]))
                        cv2.imwrite(f"{OUT}/{k}_ov{n}.jpg", cv2.resize(crop, None, fx=s, fy=s, interpolation=cv2.INTER_AREA),
                                    [cv2.IMWRITE_JPEG_QUALITY, 85])
                        n += 1
            print(k, len(cl))


if __name__ == "__main__":
    main()
