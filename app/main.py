from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import register_error_handlers
from app.routers import booths, documents, events, sessions, speakers

app = FastAPI(title="EventPilot Event API", version="0.1.0")
register_error_handlers(app)

app.include_router(events.router)
app.include_router(speakers.router)
app.include_router(sessions.router)
app.include_router(booths.router)
app.include_router(documents.router)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ok", "db": "ok"}
