from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import ORIGIN


def test_health_is_public(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"]


def test_protected_routes_require_token(client: TestClient) -> None:
    for path in ("/api/status", "/api/system/metrics", "/api/settings"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_status_reports_components(client: TestClient, auth: dict[str, str]) -> None:
    body = client.get("/api/status", headers=auth).json()
    assert body["state"] == {"state": "idle", "detail": None}
    by_name = {c["name"]: c for c in body["components"]}
    assert by_name["core"]["status"] == "ok"
    assert by_name["database"]["status"] == "ok"
    assert by_name["ollama"]["status"] == "unavailable"
    assert by_name["voice"]["status"] == "not_configured"  # Phase 3: voice exists, but is off by default
    assert by_name["cloud"]["status"] == "not_configured"  # local_only by default


def test_metrics_are_real_values(client: TestClient, auth: dict[str, str]) -> None:
    m = client.get("/api/system/metrics", headers=auth).json()
    assert 0 <= m["cpu_percent"] <= 100
    assert m["cpu_count"] >= 1
    assert m["memory"]["total"] > m["memory"]["available"] > 0
    assert m["disk"]["total"] > 0
    assert m["process_rss"] > 0
    assert m["uptime_s"] > 0


def test_settings_roundtrip(client: TestClient, auth: dict[str, str]) -> None:
    assert client.get("/api/settings", headers=auth).json()["language"] == "en"
    resp = client.patch(
        "/api/settings", headers=auth, json={"language": "en", "start_minimised": True}
    )
    assert resp.status_code == 200
    assert resp.json()["language"] == "en"
    again = client.get("/api/settings", headers=auth).json()
    assert again["start_minimised"] is True
    assert again["reduce_motion"] is False


def test_only_english_can_be_chosen(client: TestClient, auth: dict[str, str]) -> None:
    for body in (
        {"language": "hinglish"},
        {"language": "auto"},
        {"voice_language": "hi"},
        {"voice_hinglish_voice": "hindi", "reduce_motion": True},
    ):
        resp = client.patch("/api/settings", headers=auth, json=body)
        assert resp.status_code == 422 and "only English" in resp.json()["detail"]
    settings = client.get("/api/settings", headers=auth).json()
    assert (settings["language"], settings["voice_language"]) == ("en", "en")
    assert settings["reduce_motion"] is False  # a refused change saves nothing


def test_settings_rejects_invalid_and_unknown(client: TestClient, auth: dict[str, str]) -> None:
    assert client.patch("/api/settings", headers=auth, json={"language": "fr"}).status_code == 422
    assert client.patch("/api/settings", headers=auth, json={"api_key": "x"}).status_code == 422


def test_cors_allows_tauri_origin_only(client: TestClient) -> None:
    preflight = {
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    }
    ok = client.options("/api/status", headers={"Origin": ORIGIN, **preflight})
    assert ok.headers.get("access-control-allow-origin") == ORIGIN
    bad = client.options("/api/status", headers={"Origin": "https://evil.example", **preflight})
    assert "access-control-allow-origin" not in bad.headers
