"""CLI: python -m videoredact <command> (bin/redact). Calls the same library functions as the web app.
Exit codes: 0 ok, 1 error, 2 usage/dependency, 3 blocking findings (verify/export gate), 4 unsupported input,
5 integrity failure, 130 cancelled."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import __version__


def _settings(a):
    from .contracts.models import ClassToggle, Settings
    s = Settings(preset=a.preset, style=a.style, audio=a.audio)
    if a.threshold is not None:
        s.threshold = a.threshold
    if getattr(a, "merge_overlap", None) is not None:
        s.merge_overlap = a.merge_overlap
    for c in ("plate", "text"):
        s.classes[c] = ClassToggle(enabled=c in (a.classes or "").split(","))
    if a.no_head:
        s.classes["face"] = ClassToggle(enabled=True, head_fallback=False)
    if getattr(a, "manual", False):          # manual-only flow: detect + track + motion skipped
        s.detect.enabled = False
        s.motion.enabled = False
    return s


def _job(ref: str):
    from .common.paths import JobPaths
    p = Path(ref)
    return JobPaths(p) if (p / "job.json").exists() else JobPaths.for_id(ref)


def _stage(a) -> int:
    from .common.progress import ConsoleProgress
    from .pipeline import run_stage
    args = {}
    if a.cmd == "export":
        args = {"dest_dir": a.dest, "name": a.name or "", "include_report": a.report,
                "override_verify": a.override_verify}
    res = run_stage(_job(a.job), a.cmd, actor="cli", progress=ConsoleProgress(a.cmd), force=getattr(a, "force", False),
                    **args)
    print(json.dumps({"outputs": res.outputs, "stats": res.stats}, indent=1))
    return 0


def _new(a) -> int:
    from .common.jobs import create_job
    for src in a.src:
        print(create_job(src, _settings(a)).root)
    return 0


def _estimate(a) -> int:
    from .common import eta
    from .common.paths import work_root
    from .common.video import quick_probe
    probes = [quick_probe(p) for p in a.src]
    w = work_root()
    est = eta.estimate_cost(probes, _settings(a), calibration=eta.load_calibration(w), factors=eta.history_factors(w))
    print(est.model_dump_json(indent=1, by_alias=True))
    return 0


def _probe(a) -> int:
    from .common.video import quick_probe
    print(json.dumps([quick_probe(p).model_dump(mode="json") for p in a.src], indent=1))
    return 0


def _status(a) -> int:
    from .common.jobs import list_jobs, load_job
    for j in list_jobs():
        d = load_job(j)
        st = " ".join(f"{k}:{v.state}" for k, v in d.stages.items())
        print(f"{d.id}  {d.status:<10} {d.label}  {st}")
    return 0


def _log(a) -> int:
    from .common.log import audit_check
    ok, bad = audit_check(_job(a.job).audit)
    print("audit chain OK" if ok else f"audit chain BROKEN at seq {bad}")
    return 0 if ok else 5


def _purge(a) -> int:
    j = _job(a.job)
    if not a.yes:
        print(f"would delete {j.root} (add --yes)")
        return 2
    shutil.rmtree(j.root)
    return 0


def _licenses(a) -> int:
    from .common import licenses
    print(licenses.to_markdown() if a.markdown else json.dumps(licenses.load(), indent=1))
    return 0


def _schemas(a) -> int:
    from .contracts import json_schemas
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for k, v in json_schemas().items():
        (out / (k.replace("videoredact.", "").replace("/", "_v") + ".schema.json")).write_text(json.dumps(v, indent=1))
    return 0


def _bench(a) -> int:
    from .bench import calibrate
    from .common.paths import work_root
    from .common.progress import ConsoleProgress
    print(calibrate(work_root(), Path(a.sample) if a.sample else None, ConsoleProgress("bench"))
          .model_dump_json(indent=1, by_alias=True))
    return 0


def _run(a) -> int:
    from .common.paths import work_root
    from .pipeline import create_batch, run_worker
    b = create_batch(a.src, _settings(a), name=a.name or "")
    print(b.id)
    run_worker(work_root(), drain=True)
    return 0


def _serve(a) -> int:
    from .server import serve
    serve(port=a.port, open_browser=not a.no_browser, dev=a.dev, start_worker=not a.no_worker)
    return 0


def _worker(a) -> int:
    from .common.paths import work_root
    from .pipeline import run_worker
    run_worker(work_root(), drain=a.drain)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="redact", description="Offline video redaction (NON-COMMERCIAL DEMO)")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def settings_args(p):
        p.add_argument("--preset", default="balanced", choices=["fast", "balanced", "thorough"])
        p.add_argument("--classes", default="", help="extra classes: plate,text (experimental)")
        p.add_argument("--no-head", action="store_true", help="disable RTMO head fallback")
        p.add_argument("--threshold", type=float)
        p.add_argument("--merge-overlap", type=float,
                       help="merge a face/head object into a more reliable one it overlaps on >= this share of its "
                            "frames (default 0.6; lower merges more, 0 = off)")
        p.add_argument("--style", default="pixelate", choices=["pixelate", "solid"])
        p.add_argument("--audio", default="keep", choices=["keep", "drop"])
        p.add_argument("--manual", action="store_true", help="manual-only flow: skip detection and motion")

    p = sub.add_parser("serve", help="web app + worker on 127.0.0.1")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--no-worker", action="store_true")
    p.add_argument("--dev", action="store_true", help="no token check (development only)")
    p.set_defaults(fn=_serve)
    p = sub.add_parser("worker", help="run queued stages")
    p.add_argument("--drain", action="store_true", help="exit when the queue is empty")
    p.set_defaults(fn=_worker)
    p = sub.add_parser("run", help="create a batch for SRC files and process it (overnight stages)")
    p.add_argument("src", nargs="+")
    p.add_argument("--name")
    settings_args(p)
    p.set_defaults(fn=_run)
    p = sub.add_parser("new", help="create a job for each SRC (no processing)")
    p.add_argument("src", nargs="+")
    settings_args(p)
    p.set_defaults(fn=_new)
    for st in ("ingest", "motion", "detect", "track", "plan", "render", "verify"):
        p = sub.add_parser(st, help=f"run the {st} stage for JOB (id or dir)")
        p.add_argument("job")
        if st in ("plan", "render"):
            p.add_argument("--force", action="store_true")
        p.set_defaults(fn=_stage)
    p = sub.add_parser("export", help="gated export of JOB to DEST dir")
    p.add_argument("job")
    p.add_argument("dest")
    p.add_argument("--name")
    p.add_argument("--report", action="store_true")
    p.add_argument("--override-verify", action="store_true", help="export even though verify FAILED")
    p.set_defaults(fn=_stage)
    p = sub.add_parser("estimate", help="predict processing time for SRC files")
    p.add_argument("src", nargs="+")
    settings_args(p)
    p.set_defaults(fn=_estimate)
    p = sub.add_parser("probe", help="quick ffprobe summary")
    p.add_argument("src", nargs="+")
    p.set_defaults(fn=_probe)
    p = sub.add_parser("bench", help="calibrate the ETA model on this machine")
    p.add_argument("--sample")
    p.set_defaults(fn=_bench)
    sub.add_parser("status", help="list jobs").set_defaults(fn=_status)
    p = sub.add_parser("log", help="check JOB's audit hash chain")
    p.add_argument("job")
    p.set_defaults(fn=_log)
    p = sub.add_parser("purge", help="delete JOB's working directory")
    p.add_argument("job")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=_purge)
    p = sub.add_parser("licenses", help="dependency and model licences")
    p.add_argument("--markdown", action="store_true")
    p.set_defaults(fn=_licenses)
    p = sub.add_parser("schemas", help="write JSON Schemas of all documents")
    p.add_argument("--out", default="schemas")
    p.set_defaults(fn=_schemas)
    return ap


def main(argv: list[str] | None = None) -> int:
    from .common.progress import Cancelled, StageError
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a)
    except StageError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.code
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except Cancelled:
        print("cancelled", file=sys.stderr)
        return 130
    except NotImplementedError as e:
        print(f"not implemented yet: {e}", file=sys.stderr)
        return 1
