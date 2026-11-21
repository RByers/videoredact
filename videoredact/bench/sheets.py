"""Annotated contact sheets for eyeballing detect/track quality (developer tool).

  python -m videoredact.bench.sheets JOB_DIR OUT.jpg [N_FRAMES] [first,last]

Per sampled frame: materialised plan boxes (green = face, cyan = head, thick), raw detections >= threshold
(red = face, blue = head, thin), sub-threshold candidates (yellow), object ids, frame number."""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

from ..common.jsonio import read_json, read_jsonl_gz, read_model
from ..common.paths import JobPaths
from ..common.plan import materialise, motion_context
from ..common.video import FrameReader, to_display_bgr
from ..contracts.models import IndexDoc


def sheet(job: JobPaths, out: Path, k: int = 12, rng: tuple[int, int] | None = None, width: int = 640,
          cols: int = 3) -> Path:
    index = read_model(job.index, IndexDoc)
    plan = read_json(job.plan)
    motion = read_json(job.motion) if job.motion.exists() else None
    ctx = motion_context(motion)
    dets: dict[int, list] = {}
    for p in sorted(job.detect_dir.glob("*.jsonl.gz")):
        for row in read_jsonl_gz(p):
            dets.setdefault(row["n"], []).extend(row["d"])
    a, b = rng or (0, index.n_frames - 1)
    frames = sorted({int(round(x)) for x in np.linspace(a, b, k)})
    cls_of = {o["id"]: o["cls"] for o in plan["objects"]}
    tiles = []
    with FrameReader(job.source(), index) as rd:
        for n in frames:
            img = to_display_bgr(rd.get(n), index)
            s = width / img.shape[1]
            for x0, y0, x1, y1, _, oid in materialise(plan, n, ctx):
                col = (0, 220, 0) if cls_of.get(oid) == "face" else (220, 220, 0)
                cv2.rectangle(img, (x0, y0), (x1, y1), col, max(2, int(3 / s)))
                cv2.putText(img, oid, (x0, max(12, y0 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5 / s, col, max(1, int(1 / s)))
            for d in dets.get(n, []):
                p1, p2 = (int(d[0]), int(d[1])), (int(d[2]), int(d[3]))
                if d[4] < 0.3:
                    col = (0, 230, 255)
                else:
                    col = (0, 0, 255) if d[5] == "face" else (255, 80, 0)
                cv2.rectangle(img, p1, p2, col, max(1, int(1 / s)))
            img = cv2.resize(img, (width, int(img.shape[0] * s)), interpolation=cv2.INTER_AREA)
            cv2.putText(img, f"n={n}", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            tiles.append(img)
    hmax = max(t.shape[0] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, hmax - t.shape[0], 0, 0, cv2.BORDER_CONSTANT) for t in tiles]
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])
    return out


if __name__ == "__main__":
    j = JobPaths(Path(sys.argv[1]))
    k = int(sys.argv[3]) if len(sys.argv) > 3 else 12
    r = tuple(int(x) for x in sys.argv[4].split(",")) if len(sys.argv) > 4 else None
    print(sheet(j, Path(sys.argv[2]), k, r))
