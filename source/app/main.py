"""
Главный файл приложения FastAPI
"""

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.routes import pages
from app.config import STATIC_DIR, APP_NAME, APP_VERSION

app = FastAPI(
    title=APP_NAME,
    description="Автоматизация составления смет",
    version=APP_VERSION,
)

# Статические файлы
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Маршруты
app.include_router(pages.router)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "message": "Сервер локально запущен и работает"}
