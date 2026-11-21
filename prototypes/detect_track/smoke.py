"""Smoke test: every detector on one frame, prints counts + latency, writes 2 annotated JPEGs."""
from common import *

fr = grab_frames_at(f"{SAMPLES}/crowd_tessa_demo_720p.webm", [3.0])[0][1]
print(fr.shape)
y, v, hu = YuNet(), VisionFaces(), VisionHumans()
for name, f in [("yunet", lambda: y.detect(fr)), ("yunet tiles", lambda: y.detect(fr, "tiles")),
                ("vision", lambda: v.detect(fr)), ("vision tiles", lambda: v.detect(fr, "tiles")),
                ("human", lambda: hu.detect(fr))]:
    f()
    t = now()
    d = f()
    print(name, len(d), round((now() - t) * 1000, 1), "ms", [tuple(round(x, 2) if isinstance(x, float) else x for x in e) for e in d[:2]])
fr2 = grab_frames_at(f"{SAMPLES}/mixkit_2037.mp4", [5.0])[0][1]
for p in ["cpu", "coreml"]:
    pl = Plates(p)
    pl.detect(fr2)
    t = now()
    d = pl.detect(fr2)
    print("plate", p, len(d), round((now() - t) * 1000, 1), d[:3])
cv2.imwrite(f"{WORK}/smoke_plate.jpg", draw(fr2.copy(), d))
cv2.imwrite(f"{WORK}/smoke_face.jpg", draw(fr.copy(), merge_dets(y.detect(fr, "tiles") + v.detect(fr))))
