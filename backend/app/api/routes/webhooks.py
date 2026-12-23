import hashlib
import hmac
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.routes.modules import _validate_scan_path
from app.config import settings
from app.scanner.multi_store import find_store_roots
from app.tasks.queue import get_arq_pool

router = APIRouter()


class WebhookScanResponse(BaseModel):
    status: str


def _verify_signature(raw_body: bytes, signature_header: str | None) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(settings.webhook_hmac_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.removeprefix("sha256=")
    # As bytes: compare_digest raises on a str with non-ASCII characters.
    return hmac.compare_digest(expected.encode(), provided.encode())


@router.post("/webhooks/scan", response_model=WebhookScanResponse, status_code=202)
async def webhook_scan(request: Request) -> WebhookScanResponse:
    if not settings.webhook_hmac_secret:
        raise HTTPException(status_code=503, detail="webhook not configured")

    raw_body = await request.body()
    signature = request.headers.get("X-Signature-256")
    if not _verify_signature(raw_body, signature):
        raise HTTPException(status_code=401, detail="invalid or missing signature")

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="invalid JSON body") from exc

    path = payload.get("path") if isinstance(payload, dict) else None
    # Untrusted JSON, unlike POST /scan[/stream]'s validated Pydantic field -- path
    # may be missing/empty/not a string. is_within_scan_roots fails closed (returns
    # False, not a TypeError) for a non-string value, so _validate_scan_path below
    # still raises a clean 400 rather than letting a bad JSON shape propagate as an
    # unhandled 500. The containment+isdir check past that point is the same real
    # access-control gate as POST /scan[/stream] (_validate_scan_path), kept in one
    # place after a past incident where it drifted between two independent copies
    # — see the project-decision-log skill.
    if not path:
        raise HTTPException(status_code=400, detail=f"not a directory: {path}")
    _validate_scan_path(path)

    # Like POST /scan, a folder of several stores means every store in it.
    roots = [str(root) for root in find_store_roots(Path(path).resolve()) if settings.is_within_scan_roots(str(root))]
    if not roots:
        raise HTTPException(status_code=400, detail=f"no Magento store or module found in {path}")

    enqueued = [await _enqueue_scan(root) for root in roots]
    return WebhookScanResponse(status="enqueued" if any(enqueued) else "duplicate")


async def _enqueue_scan(repo_root: str) -> bool:
    pool = await get_arq_pool()
    # arq refuses an id that is queued or running. A running scan may already have
    # read the files this push changed, so one more scan may wait behind it; further
    # pushes until then are covered by that one.
    for job_id in (f"webhook-scan:{repo_root}", f"webhook-scan:{repo_root}:next"):
        if await pool.enqueue_job("scan_repository_job", repo_root, _job_id=job_id) is not None:
            return True
    return False
