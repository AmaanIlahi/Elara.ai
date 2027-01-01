from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.core.config import settings
from app.core.access_log import skip_paths_in_access_log
from app.core.limiter import limiter
from app.services.session_service import SessionExpired
from app.routes.health import router as health_router
from app.routes.chat import router as chat_router
from app.routes.practice import router as practice_router
from app.routes.voice import router as voice_router
from app.routes.appointments import router as appointments_router
from app.clinics.maintenance import run_startup_maintenance
from app.lines.routes import router as lines_router
from app.agent.webhook import router as lines_webhook_router
from app.reviews.routes import router as reviews_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_startup_maintenance()
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    debug=settings.debug,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

print(settings.startup_summary(), flush=True)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
# Applies the default limit to every route without its own. Added before CORS so
# CORS stays outermost and 429 responses still carry the CORS headers.
app.add_middleware(SlowAPIMiddleware)


@app.exception_handler(SessionExpired)
async def session_expired_handler(request: Request, exc: SessionExpired):
    return JSONResponse(status_code=404, content={"error": "session_expired"})

origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "https://elara-ai-frontend.vercel.app",
    "https://elara-ai-frontend-5hst.vercel.app",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Each request is logged once, by uvicorn's access log. Fly's check and the browser
# warm-up hit /health every few seconds; keep it out of that log.
LOG_SKIP_PATHS = {f"{settings.api_v1_prefix}/health"}
skip_paths_in_access_log(LOG_SKIP_PATHS)


@app.get("/", tags=["Root"])
def root():
    return {
        "message": f"Welcome to {settings.app_name}",
        "version": settings.app_version,
    }


app.include_router(health_router, prefix=settings.api_v1_prefix)
app.include_router(chat_router, prefix=settings.api_v1_prefix)
app.include_router(practice_router, prefix=settings.api_v1_prefix)
app.include_router(voice_router, prefix=settings.api_v1_prefix)
app.include_router(appointments_router, prefix=settings.api_v1_prefix)
app.include_router(lines_router, prefix=settings.api_v1_prefix)
app.include_router(lines_webhook_router, prefix=settings.api_v1_prefix)
app.include_router(reviews_router, prefix=settings.api_v1_prefix)
