"""FastAPI application factory and server entry point."""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from docutrail.api.routes import feedback, health, jobs, stream

app = FastAPI(
    title="docutrail API",
    version="0.1.0",
    description="AI-powered trail mapper that turns any web app flow into Docusaurus documentation",
)

# Allow all origins for development — tighten in production
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(jobs.router)
app.include_router(feedback.router)
app.include_router(stream.router)


if __name__ == "__main__":
    uvicorn.run("docutrail.api.server:app", host="0.0.0.0", port=8000, reload=False)
