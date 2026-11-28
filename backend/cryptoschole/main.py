"""FastAPI application factory. In production it also serves the built frontend."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import __version__
from .logging import configure_logging
from .safety import assert_no_kraken_credentials, is_cross_site
from .settings import EnvSettings

log = structlog.get_logger(__name__)

_PLACEHOLDER = """<!doctype html><meta charset=utf-8><title>CryptoSchole</title>
<body style="font-family:system-ui;background:#0b0e14;color:#e6e9ef;display:grid;place-items:center;height:100vh;margin:0">
<div style="text-align:center"><p style="color:#fbbf24;font-weight:600;letter-spacing:.1em">PAPER MODE</p>
<h1>CryptoSchole</h1><p>The API is running, but the frontend has not been built.</p>
<p><code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code></p>
<p><a style="color:#5eead4" href="/api/health">/api/health</a></p></div>"""


def create_app(env: EnvSettings | None = None) -> FastAPI:
    env = env or EnvSettings()
    configure_logging(env.cryptoschole_log_level)
    # Hard stop: a Kraken credential anywhere in the environment means we do not run.
    assert_no_kraken_credentials(os.environ)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from .runtime import Runtime  # imported late so the safety check above always runs first

        runtime = Runtime(env)
        app.state.runtime = runtime
        await runtime.start()
        log.info("app.started", port=env.cryptoschole_port, version=__version__)
        try:
            yield
        finally:
            await runtime.stop()
            log.info("app.stopped")

    app = FastAPI(title="CryptoSchole", version=__version__, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")

    @app.middleware("http")
    async def same_site_only(request: Request, call_next):
        """The API has no login, so do not let other websites drive it through the user's browser.

        Browsers label every request with where it came from. A state-changing request that a
        different site initiated is refused; the dashboard itself, curl and scripts are unaffected.
        """
        if request.method not in ("GET", "HEAD", "OPTIONS") and is_cross_site(request.headers):
            return JSONResponse({"detail": "cross-site requests are not allowed"}, status_code=403)
        return await call_next(request)

    from .api.routes import router as api_router
    from .api.ws import router as ws_router

    app.include_router(api_router, prefix="/api")
    app.include_router(ws_router)

    dist = Path(env.cryptoschole_frontend_dist)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str):
        if full_path.startswith(("api/", "ws")):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if dist.is_dir():
            candidate = (dist / full_path).resolve()
            if full_path and candidate.is_file() and dist.resolve() in candidate.parents:
                headers = {"Cache-Control": "public, max-age=31536000, immutable"} if "/assets/" in f"/{full_path}" else {}
                return FileResponse(candidate, headers=headers)
            index = dist / "index.html"
            if index.is_file():
                return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(_PLACEHOLDER)

    return app


def run() -> None:
    import uvicorn

    env = EnvSettings()
    uvicorn.run(create_app(env), host="0.0.0.0", port=env.cryptoschole_port, log_config=None, ws_ping_interval=20)


if __name__ == "__main__":
    run()
