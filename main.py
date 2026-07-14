from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from routers import ai_extract, publications_ai

app = FastAPI(title="CRUK Datahub AI Microservice")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "https://crukdatahub-production.up.railway.app",
                   "https://crukdatahub-staging.up.railway.app"],  # can be called from the frontend.
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(ai_extract.router)
app.include_router(publications_ai.router)

@app.get("/")
def health_check():
    return {"status": "ok", "service": "ai-microservice"}
