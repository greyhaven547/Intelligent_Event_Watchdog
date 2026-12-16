"""Log ingestion: batch body and file upload."""

from fastapi import APIRouter, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from event_watchdog.api.deps import SettingsDep
from event_watchdog.ingest.service import IngestResult, ingest_lines
from event_watchdog.schemas.logs import IngestResponse

router = APIRouter(prefix="/api/v1/logs", tags=["ingestion"])

MAX_LINES = 5000
MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
ACCEPTED_TYPES = {
    "application/x-ndjson",
    "application/ndjson",
    "application/jsonl",
    "application/json-lines",
    "text/plain",
}
UPLOAD_EXTENSIONS = (".log", ".txt", ".jsonl", ".ndjson")


async def _read_limited(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, f"body larger than {limit} bytes")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(413, f"body larger than {limit} bytes")
    return bytes(body)


def _to_response(result: IngestResult) -> IngestResponse:
    return IngestResponse(
        accepted=result.accepted,
        malformed=result.malformed,
        malformed_examples=result.malformed_examples,
        services=result.services,
        windows=result.windows,
        sampled=result.sampled,
        dropped=result.dropped,
    )


@router.post("", status_code=202, response_model=IngestResponse)
async def ingest_batch(request: Request, settings: SettingsDep) -> IngestResponse:
    """Ingest up to 5000 lines of NDJSON or plain text (formats may be mixed per line)."""
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype not in ACCEPTED_TYPES:
        raise HTTPException(415, f"content-type must be one of {sorted(ACCEPTED_TYPES)}")
    body = await _read_limited(request, MAX_BODY_BYTES)
    lines = [ln for ln in body.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    if len(lines) > MAX_LINES:
        raise HTTPException(413, f"batch has {len(lines)} lines; maximum is {MAX_LINES}")
    result = await run_in_threadpool(
        ingest_lines,
        request.app.state.sessionmaker,
        lines,
        window_seconds=settings.effective_window_seconds,
        sample_per_window=settings.sample_per_window,
        novelty_seconds=settings.novelty_horizon_seconds,
    )
    return _to_response(result)


@router.post("/upload", status_code=202, response_model=IngestResponse)
async def upload_file(request: Request, file: UploadFile, settings: SettingsDep) -> IngestResponse:
    """Upload a log file (max 10 MB). It is ingested in batches of 5000 lines."""
    name = (file.filename or "").lower()
    if not name.endswith(UPLOAD_EXTENSIONS):
        raise HTTPException(415, f"file must end with one of {UPLOAD_EXTENSIONS}")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"file larger than {MAX_UPLOAD_BYTES} bytes")
    lines = [ln for ln in data.decode("utf-8", errors="replace").splitlines() if ln.strip()]

    total = IngestResult()
    for i in range(0, len(lines), MAX_LINES):
        part = await run_in_threadpool(
            ingest_lines,
            request.app.state.sessionmaker,
            lines[i : i + MAX_LINES],
            window_seconds=settings.effective_window_seconds,
            sample_per_window=settings.sample_per_window,
            novelty_seconds=settings.novelty_horizon_seconds,
        )
        total.merge(part)
    return _to_response(total)
