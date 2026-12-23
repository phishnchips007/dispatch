"""The published demo holds every answer the page asks for."""

import json
import re

import pytest

from atlas.api.demo import RECORDINGS
from atlas.api.static_site import PATHS, build

pytestmark = pytest.mark.recorded


def test_the_site_has_the_page_and_its_data(tmp_path):
    build(tmp_path)
    ids = [r["id"] for r in json.loads((tmp_path / "api/recordings").read_text())]
    assert ids == [bundle.name for bundle in RECORDINGS.values()]
    for name in ids:
        page = (tmp_path / name / "index.html").read_text()
        assert json.loads(re.search(r"const PATHS = (\[.*?\]);", page)[1]) == PATHS
        assert json.loads((tmp_path / name / "api/meta").read_text())["mode"] == "replay"
        for path in PATHS:
            json.loads((tmp_path / name / "api" / path).read_text())
