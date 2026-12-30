import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from utmn_parser.config import Config, ROOT

from .accounts import status
from .database import prepare
from .routes import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    config = Config()
    path = Path(os.getenv("UTMN_API_DATABASE", config.database_path))
    prepare(path, config)
    app.state.path = path
    app.state.zone = ZoneInfo(config.timezone)
    yield


def create_app():
    app = FastAPI(title="Медиамониторинг ТюмГУ", version="1.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    app.include_router(router)

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
                return JSONResponse(status_code=403, content={"detail": "Недопустимый источник запроса"})
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError):
        # Validation errors must never echo submitted passwords.
        if request.url.path.startswith(("/api/v1/auth/", "/api/v1/admin/")):
            return JSONResponse(status_code=422, content={"detail": "Проверьте имя, логин и длину пароля"})
        return await request_validation_exception_handler(request, exc)

    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    def home(request: Request):
        if not status(request).user:
            return RedirectResponse("/login")
        return FileResponse(ROOT / "frontend/index.html")

    @app.get("/login", include_in_schema=False)
    def login_page(request: Request):
        if status(request).user:
            return RedirectResponse("/")
        return FileResponse(ROOT / "frontend/login.html")

    @app.exception_handler(sqlite3.OperationalError)
    async def unavailable(request: Request, exc: sqlite3.OperationalError):
        logging.getLogger("uvicorn.error").exception("SQLite error on %s", request.url.path)
        return JSONResponse(status_code=503, content={"detail": "База данных временно недоступна"})

    app.mount("/", StaticFiles(directory=ROOT / "frontend"), name="frontend")
    return app


app = create_app()
