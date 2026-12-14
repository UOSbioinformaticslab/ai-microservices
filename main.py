import os
from dotenv import load_dotenv

# Ensure .env from this directory is loaded
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)

from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import asyncio
from datetime import datetime, timedelta, timezone
from routers import ai_extract, publications_ai, ai_analytics, tools_ai
from helpers.gemini_service import refresh_working_models, get_active_models
from fastapi import Request, BackgroundTasks
from fastapi.responses import JSONResponse
import httpx
import uuid
import traceback
import os
from slowapi import _rate_limit_exceeded_handler
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded
from rate_limit import limiter

MIDDLELAYER_URL = os.getenv("MIDDLELAYER_URL", "http://localhost:8002")

async def log_error_to_middlelayer(service_name: str, correlation_id: str, message: str, stack_trace: str):
    try:
        async with httpx.AsyncClient() as client:
            await client.post(
                f"{MIDDLELAYER_URL}/logs/error",
                json={
                    "service_name": service_name,
                    "correlation_id": correlation_id,
                    "message": message,
                    "stack_trace": stack_trace
                },
                timeout=5.0
            )
    except Exception:
        pass # Fail silently if the logger is down

async def _daily_model_probe_loop():
    """Run Gemini model discovery daily at MODEL_PROBE_HOUR_UTC:MODEL_PROBE_MINUTE_UTC (default 1:00 GMT/UTC)."""
    probe_hour = int(os.getenv("MODEL_PROBE_HOUR_UTC", "1"))
    probe_minute = int(os.getenv("MODEL_PROBE_MINUTE_UTC", "0"))

    while True:
        now = datetime.now(timezone.utc)
        next_run = now.replace(hour=probe_hour, minute=probe_minute, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        wait_seconds = (next_run - now).total_seconds()
        print(
            f"[Gemini Service] Next scheduled model probe at {next_run.strftime('%Y-%m-%dT%H:%M:%SZ')} "
            f"(in {int(wait_seconds)}s)"
        )
        await asyncio.sleep(wait_seconds)
        await asyncio.to_thread(refresh_working_models, f"scheduled-{probe_hour:02d}{probe_minute:02d}-gmt")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(refresh_working_models, "startup")
    probe_task = asyncio.create_task(_daily_model_probe_loop())
    try:
        yield
    finally:
        probe_task.cancel()
        try:
            await probe_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="CRUK Datahub AI Microservice", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

from starlette.exceptions import HTTPException as StarletteHTTPException

ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://crukdatahub-production.up.railway.app",
    "https://crukdatahub-dev.up.railway.app",
    "https://crukdatahub-staging.up.railway.app",
]


def _add_cors_headers(response: JSONResponse, request: Request) -> JSONResponse:
    """Attach CORS headers to error responses only for explicitly allowed origins."""
    origin = request.headers.get("origin")
    if origin and origin in ALLOWED_ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Methods"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "*"
        response.headers["Vary"] = "Origin"
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    response = JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "message": exc.detail},
    )
    return _add_cors_headers(response, request)

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    correlation_id = str(uuid.uuid4())
    message = str(exc)
    stack_trace = traceback.format_exc()

    # Fire and forget the logging task
    background_tasks = BackgroundTasks()
    background_tasks.add_task(
        log_error_to_middlelayer,
        service_name="ai_microservice",
        correlation_id=correlation_id,
        message=message,
        stack_trace=stack_trace
    )

    debug_mode = os.getenv("DEBUG", "false").lower() == "true"
    error_content = {
        "detail": message if debug_mode else "An internal server error occurred.",
        "message": message if debug_mode else "An internal server error occurred.",
        "correlation_id": correlation_id,
    }
    if debug_mode:
        error_content["stack_trace"] = stack_trace

    response = JSONResponse(
        status_code=500,
        content=error_content,
        background=background_tasks
    )
    return _add_cors_headers(response, request)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,  # can be called from the frontend.
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(SlowAPIMiddleware)

app.include_router(ai_extract.router)
app.include_router(publications_ai.router)
app.include_router(ai_analytics.router, prefix="/api/ai", tags=["analytics"])
app.include_router(tools_ai.router)

@app.get("/")
def health_check():
    models = get_active_models()
    return {
        "status": "ok",
        "service": "ai-microservice",
        "current_model": models[0] if models else None,
        "active_models": models,
    }
