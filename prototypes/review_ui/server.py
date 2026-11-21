#!/usr/bin/env python3
"""Review-UI prototype server. Usage: server.py DATADIR [--port 8701]   (binds 127.0.0.1 only)"""
import argparse, json, os, re
import cv2
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser()
ap.add_argument("data"); ap.add_argument("--port", type=int, default=8701)
args, _ = ap.parse_known_args()
D = os.path.abspath(args.data)
app = FastAPI()
meta = json.load(open(f"{D}/meta.json"))
_thumbs = {}


def tracks_path():
    e = f"{D}/tracks.edited.json"
    return e if os.path.exists(e) else f"{D}/tracks.json"


@app.get("/api/meta")
def get_meta(): return meta


@app.get("/api/tracks")
def get_tracks():
    return FileResponse(tracks_path(), media_type="application/json", headers={"Cache-Control": "no-store"})


@app.put("/api/tracks")
async def put_tracks(req: Request):
    doc = await req.json()
    tmp = f"{D}/tracks.edited.json.tmp"
    json.dump(doc, open(tmp, "w")); os.replace(tmp, f"{D}/tracks.edited.json")
    return {"ok": True, "objects": len(doc.get("objects", []))}


@app.post("/api/selftest-report")
async def report(req: Request):
    doc = await req.json()
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", doc.get("tag", "unknown"))
    json.dump(doc, open(f"{D}/selftest-{name}.json", "w"), indent=1)
    return {"ok": True}


@app.get("/api/thumb/{oid}.jpg")
def thumb(oid: str):
    if oid in _thumbs: return Response(_thumbs[oid], media_type="image/jpeg")
    o = next((o for o in json.load(open(tracks_path()))["objects"] if o["id"] == oid), None)
    if not o or not o["frames"]: return Response(status_code=404)
    ks = sorted(int(k) for k in o["frames"]); f = ks[len(ks) // 2]
    x, y, w, h = o["frames"][str(f)]
    s = meta["proxy_w"] / meta["src_w"]
    cap = cv2.VideoCapture(f"{D}/proxy.mp4"); cap.set(cv2.CAP_PROP_POS_FRAMES, f)
    ok, img = cap.read(); cap.release()
    if not ok: return Response(status_code=404)
    px, py = w * .25, h * .25
    x0, y0 = max(0, int((x - px) * s)), max(0, int((y - py) * s))
    x1, y1 = int((x + w + px) * s), int((y + h + py) * s)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0: return Response(status_code=404)
    crop = cv2.resize(crop, (64, max(1, int(64 * crop.shape[0] / crop.shape[1]))))
    _thumbs[oid] = cv2.imencode(".jpg", crop)[1].tobytes()
    return Response(_thumbs[oid], media_type="image/jpeg")


@app.get("/video/proxy.mp4")
def video(req: Request):
    path = f"{D}/proxy.mp4"; size = os.path.getsize(path)
    rng = req.headers.get("range")
    start, end, code = 0, size - 1, 200
    m = re.match(r"bytes=(\d*)-(\d*)", rng) if rng else None
    if m:
        if m.group(1): start = int(m.group(1))
        if m.group(2): end = int(m.group(2))
        if not m.group(1) and m.group(2): start, end = max(0, size - int(m.group(2))), size - 1
        end = min(end, size - 1); code = 206

    def it():
        with open(path, "rb") as f:
            f.seek(start); left = end - start + 1
            while left > 0:
                b = f.read(min(1 << 20, left))
                if not b: break
                left -= len(b); yield b
    h = {"Accept-Ranges": "bytes", "Content-Length": str(end - start + 1), "Cache-Control": "no-store"}
    if code == 206: h["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(it(), status_code=code, media_type="video/mp4", headers=h)


@app.get("/")
def index(): return FileResponse(f"{HERE}/static/index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=f"{HERE}/static"), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
