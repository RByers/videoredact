"""Cancelling verify is prompt (the ffmpeg child is killed, the source is not drained) and leaves no report."""
from __future__ import annotations

import time

import pytest

from videoredact.common.progress import Cancelled
from videoredact.contracts.models import Settings
from videoredact.verify import verify


def test_verify_cancel_is_prompt_and_writes_no_report(builder):
    job = builder.clone(builder.build("base", verify=False))
    calls = {"n": 0}

    class C:
        def is_set(self):
            calls["n"] += 1
            return calls["n"] > 5
    t = time.time()
    with pytest.raises(Cancelled):
        verify(job, Settings(), cancel=C())
    assert not job.verify_report.exists() and time.time() - t < 10
