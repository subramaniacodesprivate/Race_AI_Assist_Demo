from fastapi.testclient import TestClient

from vdvc_ccu.can_ui import TraceModel, create_app
from vdvc_ccu.codec import Codec


def test_api(tmp_path):
    sim = tmp_path / "sim.json"
    client = TestClient(create_app(TraceModel(Codec()), sim))
    r = client.get("/")
    assert r.status_code == 200 and "default-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/can_ui.js").status_code == 200
    snap = client.get("/api/snapshot").json()
    assert snap["rows"] == [] and "0x3A0" in snap["byte_maps"]
    assert client.post("/api/sim", json={"speed_kph": 80}).json() == {"speed_kph": 80}
    assert client.get("/api/sim").json() == {"speed_kph": 80}
    assert client.post("/api/sim", json={"speed_kph": 9999}).status_code == 422


def test_basic_auth_when_password_set(tmp_path):
    import base64

    client = TestClient(create_app(TraceModel(Codec()), tmp_path / "sim.json", password="s3cret-pw"))
    assert client.get("/").status_code == 401
    assert client.get("/api/snapshot").status_code == 401
    assert "Basic" in client.get("/").headers["www-authenticate"]
    bad = "Basic " + base64.b64encode(b"vdvc:wrong").decode()
    assert client.get("/", headers={"Authorization": bad}).status_code == 401
    good = "Basic " + base64.b64encode(b"vdvc:s3cret-pw").decode()
    assert client.get("/", headers={"Authorization": good}).status_code == 200
    assert client.get("/api/snapshot", headers={"Authorization": good}).status_code == 200
    assert client.get("/", headers={"Authorization": "Basic !!notbase64"}).status_code == 401
