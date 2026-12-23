from fastapi.testclient import TestClient

from atlas.api.app import create_app
from atlas.config import Mode, Settings


def test_healthz_reports_mode():
    client = TestClient(create_app(Settings(mode=Mode.REPLAY)))
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["mode"] == "replay"
