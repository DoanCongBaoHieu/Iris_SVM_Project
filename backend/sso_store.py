"""Private Iris tables accessed only through the dedicated runtime role."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError


@dataclass(frozen=True)
class SSOMember:
    user_id: UUID
    session_id: UUID
    username: str


class SSOStore:
    def __init__(self, database_url: str):
        try:
            url = make_url(database_url)
            if url.drivername not in {"postgres", "postgresql", "postgresql+psycopg"}:
                raise ValueError
            if (url.username or "").split(".", 1)[0] != "iris_app_runtime":
                raise ValueError
            if url.host not in {"localhost", "127.0.0.1", "::1"}:
                sslmode = url.query.get("sslmode", "require")
                if sslmode not in {"require", "verify-ca", "verify-full"}:
                    raise ValueError
                url = url.update_query_dict({"sslmode": sslmode})
            self.engine = create_engine(
                url.set(drivername="postgresql+psycopg"),
                pool_pre_ping=True, pool_size=3, max_overflow=1, pool_timeout=5,
                hide_parameters=True,
                connect_args={"connect_timeout": 5, "prepare_threshold": None},
            )
        except (ValueError, SQLAlchemyError):
            raise RuntimeError("SUPABASE_DATABASE_URL must use PostgreSQL, iris_app_runtime, and TLS for remote hosts.") from None

    def check(self):
        try:
            with self.engine.begin() as db:
                for table in ("iris.sso_sessions", "iris.prediction_history"):
                    ready = db.execute(text("""
                        SELECT current_user = 'iris_app_runtime'
                           AND row_security_active(CAST(:table AS regclass))
                           AND has_table_privilege(:table, 'SELECT')
                           AND has_table_privilege(:table, 'INSERT')
                           AND has_table_privilege(:table, 'DELETE')
                           AND NOT has_table_privilege(:table, 'UPDATE')
                    """), {"table": table}).scalar_one()
                    if not ready:
                        raise RuntimeError("The Iris runtime role or RLS permissions are not configured correctly.")
                    db.execute(text(f"SELECT * FROM {table} LIMIT 0"))
        except SQLAlchemyError as error:
            message = str(error).lower()
            if "password authentication failed" in message:
                raise RuntimeError(
                    "Iris database rejected the runtime role password. Verify the "
                    "iris_app_runtime credentials in SUPABASE_DATABASE_URL."
                ) from None
            raise RuntimeError(
                "Cannot use the Iris database. Check SUPABASE_DATABASE_URL, "
                "runtime grants and migration 001."
            ) from None

    @contextmanager
    def for_user(self, user_id: UUID):
        with self.engine.begin() as db:
            db.execute(text("SELECT set_config('iris.user_id', :user_id, true)"), {"user_id": str(user_id)})
            yield db

    def start_session(self, member: SSOMember, ttl: int):
        with self.for_user(member.user_id) as db:
            db.execute(text("DELETE FROM iris.sso_sessions WHERE user_id = :uid AND expires_at <= now()"),
                       {"uid": member.user_id})
            db.execute(text("""
                INSERT INTO iris.sso_sessions (id, user_id, username, expires_at)
                VALUES (:sid, :uid, :username, now() + (:ttl * interval '1 second'))
            """), {"sid": member.session_id, "uid": member.user_id, "username": member.username, "ttl": ttl})

    def get_session(self, user_id: UUID, session_id: UUID):
        with self.for_user(user_id) as db:
            username = db.execute(text("""
                SELECT username FROM iris.sso_sessions
                WHERE id = :sid AND user_id = :uid AND expires_at > now()
            """), {"sid": session_id, "uid": user_id}).scalar_one_or_none()
        return SSOMember(user_id, session_id, username) if username is not None else None

    def revoke(self, member: SSOMember):
        with self.for_user(member.user_id) as db:
            db.execute(text("DELETE FROM iris.sso_sessions WHERE id = :sid AND user_id = :uid"),
                       {"sid": member.session_id, "uid": member.user_id})

    def save_prediction(self, user_id: UUID, values: dict):
        with self.for_user(user_id) as db:
            db.execute(text("""
                INSERT INTO iris.prediction_history (
                    user_id, sepal_length, sepal_width, petal_length, petal_width,
                    prediction, species, comparison_kernels, prediction_time_ms
                ) VALUES (
                    :uid, :sepal_length, :sepal_width, :petal_length, :petal_width,
                    :prediction, :species, CAST(:kernels AS jsonb), :prediction_time_ms
                )
            """), {**values, "uid": user_id, "kernels": json.dumps(values["comparison_kernels"])})

    def history(self, user_id: UUID):
        with self.for_user(user_id) as db:
            return db.execute(text("""
                SELECT id, sepal_length, sepal_width, petal_length, petal_width,
                       prediction, species, comparison_kernels, prediction_time_ms, created_at
                FROM iris.prediction_history WHERE user_id = :uid ORDER BY created_at DESC, id DESC
            """), {"uid": user_id}).mappings().all()

    def delete_history(self, user_id: UUID, history_id: int | None = None):
        query = "DELETE FROM iris.prediction_history WHERE user_id = :uid"
        if history_id is not None:
            query += " AND id = :id"
        with self.for_user(user_id) as db:
            return db.execute(text(query), {"uid": user_id, "id": history_id}).rowcount
