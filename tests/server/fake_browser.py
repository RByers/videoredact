"""Stand-in for Chrome in serve tests (VIDEOREDACT_BROWSER): takes Chrome's flags and the launch URL, opens the app's
event stream like a viewer tab, then per FAKE_BROWSER:
  quit       - closes the tab and exits (the user quit Chrome)
  close_tab  - closes the tab but keeps running (Chrome on macOS stays open with no windows) until serve quits it
"""
import os
import re
import sys
import threading
import urllib.request

base, token = re.match(r"(http://127\.0\.0\.1:\d+)/\?t=(\S+)", sys.argv[-1]).groups()
assert any(a.startswith("--user-data-dir=") for a in sys.argv[1:-1])
req = urllib.request.Request(f"{base}/api/events", headers={"X-VR-Token": token})
with urllib.request.urlopen(req, timeout=30) as r:
    r.readline()                                   # the stream is open: serve counts a viewer
if os.environ["FAKE_BROWSER"] == "close_tab":
    threading.Event().wait()                       # until serve terminates us
