"""playwright-svc FastAPI app — browser-apply + render + file transforms.

Endpoints (CONTRACT §2 playwright-svc rows):
    GET  /health           → {"status":"ok"}
    POST /apply            ApplyRequest        → ApplyResult
    POST /render           {profile,label}     → {pdf_path}
    POST /session/refresh  {ats_type}          → {ok}
    POST /convert          {path,target}       → {path}
    POST /compress         {path,max_kb}       → {path}

Orchestration (Phase 3 §4): detect the ATS playbook → navigate → initial blocker
check → run the playbook (fill/upload/answers) → ``finalize`` (gate/dry-run/
submit) → ALWAYS return a screenshot for the terminal state (CONTRACT §7).

Import-time safety (CONTRACT §7): importing this module launches no browser and
touches no external service; the browser starts lazily on first use.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .blockers import detect_blocker
from .browser import BrowserManager, capture_screenshot
from .config import get_settings
from .playbooks import get_playbook
from .render import render_pdf
from .schemas import (
    ApplyRequest,
    ApplyResult,
    CompressRequest,
    CompressResponse,
    ConvertRequest,
    ConvertResponse,
    HealthResponse,
    RenderRequest,
    RenderResponse,
    SessionRefreshRequest,
    SessionRefreshResponse,
)

logger = logging.getLogger("playwright_svc")

# Process-wide browser (one Chromium, serialized access). Started lazily.
manager = BrowserManager()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Pre-warm the browser on startup (best-effort); tear it down on shutdown."""
    get_settings().ensure_dirs()
    try:
        await manager.start()
    except Exception as exc:  # noqa: BLE001 — never block boot on browser launch
        logger.warning("Browser pre-warm failed (will retry lazily): %s", exc)
    try:
        yield
    finally:
        await manager.stop()


app = FastAPI(title="playwright-svc", version="0.1.0", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Liveness probe (CONTRACT §0). Always ``{"status":"ok"}`` if the app is up."""
    return HealthResponse()


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


async def _run_apply(req: ApplyRequest) -> ApplyResult:
    """Drive a single application end-to-end and always return a screenshot.

    A screenshot is captured for every terminal state; on any browser error we
    fail closed with ``status="failed"`` (the recovery engine in agent-core,
    Phase 4, decides on retry/escalation).
    """
    if not Path(req.resume_path).exists():
        # Precondition from the tailoring/render stage — cannot proceed.
        return ApplyResult(
            status="failed",
            error=f"resume_path does not exist: {req.resume_path}",
        )

    playbook = get_playbook(req.ats_type)
    settings = get_settings()

    async with manager.session(req.ats_type) as page:
        try:
            await page.goto(req.url, wait_until="domcontentloaded", timeout=settings.nav_timeout_ms)
        except (PlaywrightTimeoutError, PlaywrightError) as exc:
            shot = await capture_screenshot(page, f"apply-{req.ats_type}-navfail")
            return ApplyResult(status="failed", error=f"navigation failed: {exc}", screenshot_path=shot)

        # Initial blocker check — a wall (e.g. Cloudflare) may greet us on load.
        blocker = await detect_blocker(page)
        if blocker is not None:
            shot = await capture_screenshot(page, f"apply-{req.ats_type}-{blocker}")
            return ApplyResult(
                status="needs_human", needs_human=True, human_reason=blocker, screenshot_path=shot
            )

        try:
            result = await playbook.apply(page, req)
        except PlaywrightTimeoutError as exc:
            shot = await capture_screenshot(page, f"apply-{req.ats_type}-timeout")
            return ApplyResult(status="failed", error=f"timeout: {exc}", screenshot_path=shot)
        except Exception as exc:  # noqa: BLE001 — surface as failed, never crash the request
            logger.exception("Unhandled error in %s playbook", req.ats_type)
            shot = await capture_screenshot(page, f"apply-{req.ats_type}-error")
            return ApplyResult(status="failed", error=str(exc), screenshot_path=shot)

        # Safety net: guarantee a screenshot on every terminal state (CONTRACT §7).
        if not result.screenshot_path:
            result.screenshot_path = await capture_screenshot(page, f"apply-{req.ats_type}-{result.status}")
        return result


@app.post("/apply", response_model=ApplyResult)
async def apply_endpoint(req: ApplyRequest) -> ApplyResult:
    """Open, fill, and (unless ``dry_run``) submit an application (CONTRACT §2)."""
    return await _run_apply(req)


# ---------------------------------------------------------------------------
# Render (HTML résumé → PDF)
# ---------------------------------------------------------------------------


@app.post("/render", response_model=RenderResponse)
async def render_endpoint(req: RenderRequest) -> RenderResponse:
    """Render a master-profile dict to a locked-template PDF (Phase 2 §4)."""
    try:
        pdf_path = await render_pdf(req.profile, req.label, manager)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"render failed: {exc}") from exc
    return RenderResponse(pdf_path=pdf_path)


# ---------------------------------------------------------------------------
# Session refresh
# ---------------------------------------------------------------------------


@app.post("/session/refresh", response_model=SessionRefreshResponse)
async def session_refresh_endpoint(req: SessionRefreshRequest) -> SessionRefreshResponse:
    """Re-establish the ``storageState`` for an ATS (Phase 3 §2, Phase 4 §2)."""
    try:
        await manager.refresh_session(req.ats_type)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"session refresh failed: {exc}") from exc
    return SessionRefreshResponse(ok=True)


# ---------------------------------------------------------------------------
# File transforms (recovery engine, Phase 4 §2)
# ---------------------------------------------------------------------------


async def _convert_file(path: str, target: str) -> str:
    """Convert a document to ``target`` via headless LibreOffice.

    Used by the recovery engine when an ATS demands DOCX instead of PDF
    (Phase 4 §2 'wrong file format'). LibreOffice (``soffice``) is not in the
    base Playwright image; install it in the Dockerfile if DOCX conversion
    becomes common (see README). Fails with 501 when unavailable.
    """
    src = Path(path)
    if not src.exists():
        raise HTTPException(status_code=400, detail=f"source not found: {path}")
    if src.suffix.lower() == f".{target.lower()}":
        return str(src)

    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise HTTPException(
            status_code=501,
            detail="LibreOffice (soffice) not installed; cannot convert. Add it to the image.",
        )

    proc = await asyncio.create_subprocess_exec(
        soffice, "--headless", "--convert-to", target, "--outdir", str(src.parent), str(src),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    out = src.with_suffix(f".{target.lower()}")
    if proc.returncode != 0 or not out.exists():
        raise HTTPException(
            status_code=500,
            detail=f"conversion failed: {stderr.decode(errors='ignore')[:300]}",
        )
    return str(out)


@app.post("/convert", response_model=ConvertResponse)
async def convert_endpoint(req: ConvertRequest) -> ConvertResponse:
    """PDF↔DOCX (and similar) file conversion (Phase 4 §2)."""
    return ConvertResponse(path=await _convert_file(req.path, req.target))


async def _compress_pdf(path: str, max_kb: int) -> str:
    """Shrink a PDF under ``max_kb`` (best-effort); return the smallest result.

    Strategy (Phase 4 §2 'PDF too large'): if already under the limit, return the
    original. Otherwise re-save with object streams + stream compression via
    pikepdf; if still too large and Ghostscript is present, downsample. Our
    text-only résumés are tiny, so this rarely triggers — but the recovery engine
    relies on it for image-heavy inputs.
    """
    src = Path(path)
    if not src.exists():
        raise HTTPException(status_code=400, detail=f"source not found: {path}")
    if src.suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="compress only supports PDF input")

    if src.stat().st_size / 1024 <= max_kb:
        return str(src)

    candidates: list[Path] = []
    out = src.with_name(f"{src.stem}_compressed.pdf")
    try:
        import pikepdf  # lazy import: heavy optional dep

        with pikepdf.open(src) as pdf:
            pdf.save(
                out,
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
            )
        candidates.append(out)
    except Exception as exc:  # noqa: BLE001
        logger.warning("pikepdf compression failed: %s", exc)

    gs = shutil.which("gs") or shutil.which("gswin64c")
    if gs:
        gs_out = src.with_name(f"{src.stem}_gs.pdf")
        proc = await asyncio.create_subprocess_exec(
            gs, "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.4", "-dPDFSETTINGS=/ebook",
            "-dNOPAUSE", "-dQUIET", "-dBATCH", f"-sOutputFile={gs_out}", str(src),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        if proc.returncode == 0 and gs_out.exists():
            candidates.append(gs_out)

    if not candidates:
        raise HTTPException(status_code=500, detail="compression produced no output")

    # Return the smallest artifact we managed to produce.
    best = min(candidates, key=lambda p: p.stat().st_size)
    return str(best)


@app.post("/compress", response_model=CompressResponse)
async def compress_endpoint(req: CompressRequest) -> CompressResponse:
    """Compress a PDF under a size ceiling (Phase 4 §2)."""
    return CompressResponse(path=await _compress_pdf(req.path, req.max_kb))
