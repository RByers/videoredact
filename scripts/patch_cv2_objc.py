"""Rename the duplicate Objective-C classes in OpenCV's bundled libavdevice.

Both the opencv and PyAV wheels bundle their own copy of FFmpeg's libavdevice, and each copy defines the
ObjC classes AVFFrameReceiver / AVFAudioReceiver (AVFoundation capture). When both are loaded in one
process the ObjC runtime prints "Class ... is implemented in both ..." on every start, and which copy wins
is undefined. We use neither library for camera/mic capture, so we give OpenCV's copy distinct,
same-length class names and re-sign it ad hoc (the wheel's original signature is ad hoc too).

Idempotent. Run with the venv's python after every (re)install of opencv:
    .venv/bin/python -I scripts/patch_cv2_objc.py
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

RENAMES = {b"AVFFrameReceiver": b"CV2FrameReceiver", b"AVFAudioReceiver": b"CV2AudioReceiver"}


def main() -> int:
    spec = importlib.util.find_spec("cv2")   # locate without importing (importing loads the dylib)
    if spec is None or not spec.submodule_search_locations:
        print("patch_cv2_objc: cv2 not installed", file=sys.stderr)
        return 1
    libs = sorted(Path(next(iter(spec.submodule_search_locations)), ".dylibs").glob("libavdevice*.dylib"))
    if not libs:
        print("patch_cv2_objc: no bundled libavdevice in cv2; nothing to do")
        return 0
    for lib in libs:
        data = lib.read_bytes()
        new = data
        for old, repl in RENAMES.items():
            assert len(old) == len(repl)
            # Match the NUL-terminated class-name string exactly, not a longer name containing it.
            new = new.replace(b"\0" + old + b"\0", b"\0" + repl + b"\0")
        if new == data:
            already = all(b"\0" + r + b"\0" in data for r in RENAMES.values())
            print(f"patch_cv2_objc: {lib.name} {'already patched' if already else 'has no AVF classes; skipped'}")
            continue
        # Write a sibling file and rename over the original so a hard-linked package-cache copy is untouched.
        tmp = lib.with_suffix(".dylib.tmp")
        tmp.write_bytes(new)
        os.chmod(tmp, lib.stat().st_mode)
        subprocess.run(["codesign", "--force", "--sign", "-", "--preserve-metadata=identifier", str(tmp)], check=True, capture_output=True)
        os.replace(tmp, lib)
        print(f"patch_cv2_objc: renamed ObjC classes in {lib.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
