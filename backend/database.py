# === 1. IMPORTS ===
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker, declarative_base


# === 2. CONFIGURATION AND ENVIRONMENT ===
BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")


def legacy_engine():
    if os.getenv("SSO_ENABLED", "false").strip().lower() == "true":
        return None
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL chưa được cấu hình cho chế độ đăng nhập nội bộ.")
    url = make_url(database_url)
    if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise RuntimeError("DATABASE_URL phải là URL PostgreSQL.")
    return create_engine(url.set(drivername="postgresql+psycopg"), pool_pre_ping=True)


engine = legacy_engine()


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)


Base = declarative_base()


# === 4. DATABASE DEPENDENCIES ===
def get_db():
    if engine is None:
        yield None
        return
    db = SessionLocal()

    try:
        yield db

    finally:
        db.close()
