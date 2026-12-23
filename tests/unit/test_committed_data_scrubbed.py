"""Spec acceptance 7 on what is committed: no AWS identifier in any evidence or fixture file.

Account IDs are matched where AWS writes them (ARNs, ECR hosts); a bare account ID elsewhere is caught at capture time
by --account-id and by verify-session.sh, not here.
"""

from pathlib import Path

import pytest

from atlas.recorder.capture import LEAK

ROOT = Path(__file__).resolve().parents[2]
FILES = [p for d in ("evidence", "tests/fixtures") for p in (ROOT / d).rglob("*") if p.is_file()]


def test_there_is_committed_data_to_scan():
    assert len(FILES) > 10


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_aws_identifier(path):
    match = LEAK.search(path.read_text(errors="replace"))
    assert match is None, f"{match.group()!r} in {path.relative_to(ROOT)}"
