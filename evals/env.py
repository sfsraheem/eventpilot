"""The isolated eval environment: its own database and its own Event API process.

Isolation matters: retrieval searches every uploaded document, so case 10's injected
brief would leak into other cases if they shared a database. Each case starts empty.
"""

import os
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

EVAL_DB = "eventpilot_eval"
APP_TABLES = "agent_actions, agent_runs, chunks, documents, sessions, booths, speakers, events"


def eval_database_url(base_url: str) -> str:
    return make_url(base_url).set(database=EVAL_DB).render_as_string(hide_password=False)


def ensure_database(base_url: str) -> str:
    """Create the eval database if needed and migrate it to head. Returns its URL."""
    url = eval_database_url(base_url)
    admin = create_engine(base_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": EVAL_DB}):
            conn.execute(text(f'CREATE DATABASE "{EVAL_DB}"'))
    admin.dispose()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    return url


def reset(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {APP_TABLES} CASCADE"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EventApiProcess:
    """`uvicorn app.main:app` on a free port, pointed at the eval database."""

    def __init__(self, database_url: str) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--log-level", "warning"],
            env=os.environ | {"DATABASE_URL": database_url},  # beats .env (pydantic-settings)
        )

    def wait_ready(self, timeout_s: float = 30.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"eval Event API exited with code {self._proc.returncode}")
            try:
                with urlopen(f"{self.url}/health", timeout=1) as r:
                    if r.status == 200:
                        return
            except OSError:
                time.sleep(0.3)
        raise TimeoutError("eval Event API did not become healthy")

    def stop(self) -> None:
        self._proc.terminate()
        try:
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
