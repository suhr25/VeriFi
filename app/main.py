from __future__ import annotations

import logging
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from fastapi import Depends

from app.api.routes import router
from app.auth.routes import auth_router, public_router, require_session
from app.config import BASE_DIR, get_settings
from app.storage.database import engine, init_db

settings = get_settings()
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("financial_research_agent")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    from app.industry.service import IndustryService
    from app.industry.universe import list_industries

    # Hand-picked sectors are kept fresh from startup; the generated NSE
    # sectors (hundreds of companies) refresh when someone opens them.
    for industry in list_industries():
        if not industry.auto:
            IndustryService().refresh_in_background(industry.id)

    from app.industry.directory import get_directory

    threading.Thread(target=get_directory, name="directory-warmup", daemon=True).start()

    # The LLM client imports pydantic.v1 too; importing it here, before the
    # RAG warm-up thread imports LangChain, stops the two racing (a partially
    # initialised pydantic.v1 crashed both the warm-up and the first request).
    try:
        import openai  # noqa: F401
    except Exception:  # noqa: BLE001
        logger.warning("Couldn't preload the LLM client", exc_info=True)

    if settings.rag_enabled:
        from app.rag import warm_up as warm_up_rag

        threading.Thread(target=warm_up_rag, name="rag-warmup", daemon=True).start()

    logger.info(
        "Startup complete. demo_mode=%s llm_provider=%s llm_available=%s",
        settings.effective_demo_mode,
        settings.llm_provider,
        settings.llm_available,
    )
    yield
    engine.dispose()
    logger.info("Shutdown complete.")


app = FastAPI(title="Financial Research Agent", version="0.1.0", lifespan=lifespan)

# Authlib's Google OAuth flow stores short-lived state/nonce in a signed
# cookie via Starlette's session - unrelated to VeriFi's own session cookie
# (app/auth/service.py), which stays a custom HttpOnly token either way.
app.add_middleware(SessionMiddleware, secret_key=settings.oauth_state_secret or secrets.token_hex(32),
                   https_only=settings.session_cookie_secure)

# Only for a frontend on a different origin (CORS_ORIGINS); the default
# deployment serves the built frontend from this same server.
if settings.cors_origin_list:
    from starlette.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware, allow_origins=settings.cors_origin_list, allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type"],
    )

app.add_middleware(GZipMiddleware, minimum_size=500)

app.include_router(public_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(router, prefix="/api", dependencies=[Depends(require_session)])

# Verify with VeriFi: a self-contained page at /verify (its own HTML/CSS/JS
# under app/web/verify), public receipts at /r/{id}, and its API under /api.
from app.verify.routes import WEB_DIR as VERIFY_WEB_DIR, pages_router as verify_pages  # noqa: E402
from app.verify.routes import public_router as verify_public, router as verify_router  # noqa: E402

app.include_router(verify_public, prefix="/api")
app.include_router(verify_router, prefix="/api", dependencies=[Depends(require_session)])
app.include_router(verify_pages)
app.mount("/verify-assets", StaticFiles(directory=str(VERIFY_WEB_DIR)), name="verify-assets")

# VeriFi Assistant: the bottom-right chatbot (app/web/chat) and its API.
from app.chat.routes import router as chat_router  # noqa: E402

app.include_router(chat_router, prefix="/api", dependencies=[Depends(require_session)])
app.mount("/chat-assets", StaticFiles(directory=str(BASE_DIR / "app" / "web" / "chat")), name="chat-assets")

class ImmutableStaticFiles(StaticFiles):
    """Vite fingerprints everything under /assets (content hash in the file
    name), so browsers can keep it for a year instead of re-fetching."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


FRONTEND_DIR = BASE_DIR / "frontend" / "dist"
if not FRONTEND_DIR.exists():
    FRONTEND_DIR = BASE_DIR / "frontend"
if FRONTEND_DIR.exists():
    if (FRONTEND_DIR / "assets").exists():
        app.mount("/assets", ImmutableStaticFiles(directory=str(FRONTEND_DIR / "assets")), name="assets")
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/")
    def index():
        return FileResponse(str(FRONTEND_DIR / "index.html"))
