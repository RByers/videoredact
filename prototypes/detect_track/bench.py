"""Q4: throughput. Run with nothing else busy.
1) decode-only fps (PyAV, frame threading, incl. conversion to BGR ndarray) for several codecs/sizes,
   plus VideoToolbox hwaccel decode when PyAV supports it.
2) per-variant detection latency on 30 frames at 1080p and 4K.
usage: python bench.py [decode|detect|all]
"""
import sys

from common import *

DECODE = ["mixkit_4437.mp4", "portrait_nyc_protest_1080x1920.webm", "dashcam_markham_1080p.webm",
          "dashcam_urban_1080p.ogv", "crowd_protest_aberfeldy_4k.webm"]


def bench_decode(n=300):
    for clip in DECODE:
        for hw in (None, "videotoolbox"):
            try:
                kw = {}
                if hw:
                    from av.codec.hwaccel import HWAccel
                    kw["hwaccel"] = HWAccel(device_type=hw, allow_software_fallback=False)
                c = av.open(f"{SAMPLES}/{clip}", **kw)
                s = c.streams.video[0]
                s.thread_type = "AUTO"
                t0 = now()
                k = 0
                tconv = 0.0
                for fr in c.decode(s):
                    a = now()
                    fr.to_ndarray(format="bgr24")
                    tconv += now() - a
                    k += 1
                    if k >= n:
                        break
                dt = now() - t0
                c.close()
                print(f"decode {clip:40s} hw={hw!s:12s} {k / dt:6.1f} fps (bgr conversion {1000 * tconv / k:.1f} ms/frame)",
                      flush=True)
            except Exception as e:
                print(f"decode {clip:40s} hw={hw!s:12s} FAILED: {str(e)[:100]}", flush=True)


def bench_detect(n=30):
    y, v, hu = YuNet(0.3), VisionFaces(), VisionHumans()
    pc, pcpu = Plates("coreml"), Plates("cpu")
    for clip, t0s in [("mixkit_4437.mp4", 3.0), ("crowd_protest_aberfeldy_4k.webm", 2.0)]:
        imgs = [im for _, _, im in iter_frames(f"{SAMPLES}/{clip}", n, t0s)]
        h, w = imgs[0].shape[:2]
        for name, fn in [("YuNet full(1280)", lambda im: y.detect(im, "full")),
                         ("YuNet full+tiles640", lambda im: y.detect(im, "tiles")),
                         ("YuNet full+2x tiles", lambda im: y.detect(im, "up2")),
                         ("Vision faces full", lambda im: v.detect(im, "full")),
                         ("Vision faces full+tiles640", lambda im: v.detect(im, "tiles")),
                         ("Vision humans full", lambda im: hu.detect(im)),
                         ("Plates full CoreML", lambda im: pc.detect(im, "full")),
                         ("Plates full CPU", lambda im: pcpu.detect(im, "full")),
                         ("Plates tiles CoreML", lambda im: pc.detect(im, "tiles")),
                         ("Plates tiles CPU", lambda im: pcpu.detect(im, "tiles"))]:
            fn(imgs[0])
            t = now()
            for im in imgs:
                fn(im)
            ms = 1000 * (now() - t) / len(imgs)
            print(f"detect {w}x{h} {name:28s} {ms:7.1f} ms/frame  {1000 / ms:6.1f} fps", flush=True)


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what in ("decode", "all"):
        bench_decode()
    if what in ("detect", "all"):
        bench_detect()
