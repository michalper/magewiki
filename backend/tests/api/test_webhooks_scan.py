import hashlib
import hmac
import json

import pytest
from arq.worker import Worker
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.main import app
from app.tasks import jobs as jobs_module
from app.tasks.queue import get_arq_pool
from app.tasks.worker import WorkerSettings

TEST_SECRET = "test-webhook-secret"


def _sign(body: bytes, secret: str = TEST_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def _configure_secret(monkeypatch):
    monkeypatch.setattr(settings, "webhook_hmac_secret", TEST_SECRET)


@pytest.mark.asyncio
async def test_webhook_scan_enqueues_with_valid_signature(demo_store_path):
    body = json.dumps({"path": str(demo_store_path.resolve())}).encode()
    signature = _sign(body)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": signature},
        )

    assert response.status_code == 202
    assert response.json()["status"] in ("enqueued", "duplicate")


@pytest.mark.asyncio
async def test_webhook_scan_rejects_invalid_signature(demo_store_path):
    body = json.dumps({"path": str(demo_store_path.resolve())}).encode()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": "sha256=deadbeef"},
        )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_webhook_scan_rejects_missing_signature(demo_store_path):
    body = json.dumps({"path": str(demo_store_path.resolve())}).encode()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan", content=body, headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_webhook_scan_rejects_a_signature_with_non_ascii_characters():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/webhooks/scan", content=b"{}", headers={"X-Signature-256": "sha256=é".encode()})

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_webhook_scan_rejects_json_that_is_not_an_object():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/webhooks/scan", content=b"[]", headers={"X-Signature-256": _sign(b"[]")})

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_webhook_scan_rejects_a_missing_path():
    """payload.get("path") on untrusted JSON (unlike POST /scan[/stream]'s
    validated Pydantic field) can be None -- _validate_scan_path doesn't
    itself guard against that, so this must be rejected before reaching it.
    """
    body = json.dumps({}).encode()
    signature = _sign(body)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": signature},
        )

    assert response.status_code == 400
    assert "not a directory" in response.json()["detail"]


@pytest.mark.asyncio
async def test_webhook_scan_rejects_nonexistent_path():
    body = json.dumps({"path": "/no/such/path"}).encode()
    signature = _sign(body)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": signature},
        )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_webhook_scan_returns_503_when_not_configured(demo_store_path, monkeypatch):
    monkeypatch.setattr(settings, "webhook_hmac_secret", "")
    body = json.dumps({"path": str(demo_store_path.resolve())}).encode()
    signature = _sign(body)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": signature},
        )

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_webhook_scan_rejects_a_real_directory_outside_every_configured_scan_root(
    tmp_path, monkeypatch
):
    """Same access-control fix as POST /scan — a valid signature over a payload
    naming a real directory outside every configured scan root must still be
    rejected, not just a nonexistent path.
    """
    outside = tmp_path / "outside-any-scan-root"
    outside.mkdir()
    monkeypatch.setattr("app.api.routes.webhooks.settings.magewiki_scan_root_1", str(tmp_path / "allowed-only"))
    monkeypatch.setattr("app.api.routes.webhooks.settings.magewiki_scan_root_2", "")
    monkeypatch.setattr("app.api.routes.webhooks.settings.magewiki_scan_root_3", "")

    body = json.dumps({"path": str(outside)}).encode()
    signature = _sign(body)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": signature},
        )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_webhook_scan_queues_one_more_scan_behind_a_running_one(demo_store_path, monkeypatch):
    """The running scan may have read the changed files already, so a push during
    it must not be dropped; further pushes are covered by the waiting scan. Once
    that is done, the next push scans again right away."""
    scans: list[str] = []
    statuses: list[str] = []
    body = json.dumps({"path": str(demo_store_path.resolve())}).encode()

    async def push() -> None:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/webhooks/scan", content=body, headers={"X-Signature-256": _sign(body)})
        statuses.append(response.json()["status"])

    async def fake_scan(repo_root, session):
        scans.append(repo_root)
        if len(scans) == 1:
            await push()
            await push()

    monkeypatch.setattr(jobs_module, "scan_repository", fake_scan)
    pool = await get_arq_pool()
    await pool.flushdb()  # leftovers of other tests would run here too

    async def drain() -> None:
        await Worker(functions=WorkerSettings.functions[3:], redis_pool=pool, burst=True, poll_delay=0, max_jobs=1).main()

    await push()
    await drain()
    assert (statuses, len(scans)) == (["enqueued", "enqueued", "duplicate"], 2)

    await push()
    await drain()
    assert (statuses[-1], len(scans)) == ("enqueued", 3)


@pytest.mark.asyncio
async def test_webhook_scan_queues_every_store_in_a_folder(tmp_path):
    for store in ("store-a", "store-b"):
        (tmp_path / store / "app" / "code").mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    pool = await get_arq_pool()
    await pool.flushdb()
    body = json.dumps({"path": f"{tmp_path}/"}).encode()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/webhooks/scan", content=body, headers={"X-Signature-256": _sign(body)})

    assert response.json() == {"status": "enqueued"}
    assert sorted(job.args[0] for job in await pool.queued_jobs()) == [
        str(tmp_path.resolve() / "store-a"),
        str(tmp_path.resolve() / "store-b"),
    ]


@pytest.mark.asyncio
async def test_webhook_scan_rejects_a_folder_without_a_store(tmp_path):
    body = json.dumps({"path": str(tmp_path)}).encode()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/webhooks/scan", content=body, headers={"X-Signature-256": _sign(body)})

    assert response.status_code == 400
    assert "no Magento store or module found" in response.json()["detail"]


@pytest.mark.asyncio
async def test_webhook_scan_rejects_invalid_json_with_a_valid_signature():
    body = b"not valid json"
    signature = _sign(body)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/webhooks/scan",
            content=body,
            headers={"Content-Type": "application/json", "X-Signature-256": signature},
        )

    assert response.status_code == 400
    assert response.json()["detail"] == "invalid JSON body"
