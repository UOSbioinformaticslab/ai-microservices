import os
from dotenv import load_dotenv

# Ensure .env from this directory is loaded
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
load_dotenv(env_path)

from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from routers import ai_extract, publications_ai, ai_analytics, tools_ai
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

app = FastAPI(title="CRUK Datahub AI Microservice")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

from starlette.exceptions import HTTPException as StarletteHTTPException

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    response = JSONResponse(
        status_code=exc.status_code,
        content={"message": exc.detail},
    )
    origin = request.headers.get("origin")
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Methods"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "*"
    return response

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

    response = JSONResponse(
        status_code=500,
        content={"message": message, "stack_trace": stack_trace, "correlation_id": correlation_id},
        background=background_tasks
    )
    origin = request.headers.get("origin")
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Methods"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "*"
    return response

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173",
                   "https://crukdatahub-production.up.railway.app",
                   "https://crukdatahub-dev.up.railway.app",
                   "https://crukdatahub-staging.up.railway.app"],  # can be called from the frontend.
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
    return {"status": "ok", "service": "ai-microservice"}
