"""随机头像预览使用网关保存头像时的生成器，不产生磁盘写入。"""

from types import SimpleNamespace

import pytest

from nanobot.bots.avatar import prepare_avatar
from tests.webui.test_bots_api import FakeRegistry, api_request, build_services


@pytest.mark.asyncio
async def test_avatar_preview_matches_saved_renderer_without_writes(tmp_path, monkeypatch):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    services = build_services(tmp_path, FakeRegistry(tmp_path / "bots"))
    token = services.tokens.issue_api_token(60)
    connection = SimpleNamespace(remote_address=("127.0.0.1", 12345))
    before = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    seed = "chosen-seed_123"
    prepared = prepare_avatar({"type": "svg", "seed": seed})

    for _ in range(2):
        response = await services.http.dispatch(
            connection, api_request(f"/api/bots/avatar/preview?seed={seed}", token),
        )
        assert response.status_code == 200
        assert response.body == prepared.content
        assert response.headers["Content-Type"].startswith("image/svg+xml")
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Content-Security-Policy"] == "sandbox"
        assert response.headers["Cache-Control"] == "no-store"
    assert sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*")) == before

    unauthorized = await services.http.dispatch(
        connection, api_request(f"/api/bots/avatar/preview?seed={seed}", "fixture-invalid"),
    )
    assert unauthorized.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "", "?seed=", "?seed=" + "a" * 129, "?seed=%3Cscript%3E",
    "?seed=valid&seed=other", "?seed=valid&extra=1", "?seed=a%0Ab",
])
async def test_avatar_preview_rejects_invalid_seed_query(tmp_path, monkeypatch, query):
    monkeypatch.setattr("nanobot.config.paths.get_data_dir", lambda: tmp_path / "data")
    services = build_services(tmp_path, FakeRegistry(tmp_path / "bots"))
    response = await services.http.dispatch(
        SimpleNamespace(remote_address=("127.0.0.1", 12345)),
        api_request("/api/bots/avatar/preview" + query, services.tokens.issue_api_token(60)),
    )
    assert response.status_code == 400
