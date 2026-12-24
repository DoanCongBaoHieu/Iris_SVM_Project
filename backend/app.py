# === 1. IMPORTS ===
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from threading import Lock
from uuid import UUID

import bcrypt
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadData, URLSafeTimedSerializer
import joblib
import numpy as np
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.orm import Session

from backend.database import Base, engine, get_db
from backend.evaluation import get_evaluation_report
from backend.models import LoginSession, PredictionHistory, User
from backend.sso import SESSION_COOKIE, SSOService, SSOSettings, origin, router as sso_router
from backend.sso_store import SSOMember

# === 2. CONFIGURATION AND ENVIRONMENT ===
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

sso_settings = SSOSettings.from_env()
MemberSession = LoginSession | SSOMember

SESSION_TTL = 8 * 60 * 60
session_secret = os.getenv("IRIS_SESSION_SECRET", "")
if len(session_secret) < 32:
    raise RuntimeError("Configure IRIS_SESSION_SECRET with a random secret (at least 32 characters).")
session_signer = URLSafeTimedSerializer(
    session_secret, salt="iris-member-session-v1",
    signer_kwargs={"digest_method": hashlib.sha256},
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    if sso_settings:
        service = SSOService(sso_settings)
        app.state.sso = service
        try:
            service.start()
            yield
        finally:
            service.store.engine.dispose()
    else:
        create_database_tables()
        yield


app = FastAPI(
    title="Iris Classification API",
    description="API phân loại hoa Iris bằng nhiều thuật toán học máy",
    version="1.0.0",
    lifespan=lifespan,
)
app.state.sso = None
app.include_router(sso_router)
app.mount("/app", StaticFiles(directory=Path(__file__).resolve().parents[1] / "frontend", html=True), name="frontend")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin(sso_settings.frontend_url)] if sso_settings else [
        "http://127.0.0.1:5500",
        "http://localhost:5500",
        "http://localhost:5501",
        "http://127.0.0.1:5501",
        "https://iris-svm-frontend-alrz.onrender.com",
    ],
    allow_credentials=bool(sso_settings),
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def prevent_sensitive_response_caching(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/predict", "/history", "/session", "/login", "/logout", "/change-password", "/auth/")):
        response.headers["Cache-Control"] = "no-store"
    if request.url.path.startswith("/auth/sso/"):
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


# Fixed one-minute windows per client IP and route, per API worker.
request_limits = {"/predict": 60, "/predict/batch": 10, "/login": 15}
rate_counts: dict[tuple[str, str], int] = {}
rate_window = -1
rate_lock = Lock()


def limit_requests(request: Request):
    global rate_window
    path = request.url.path
    key = (path, request.client.host if request.client else "")
    with rate_lock:
        window = int(time.monotonic()) // 60
        if window != rate_window:
            rate_counts.clear()
            rate_window = window
        count = rate_counts.get(key, 0)
        if count >= request_limits[path] or (count == 0 and len(rate_counts) >= 10_000):
            raise HTTPException(429, "Quá nhiều yêu cầu. Vui lòng thử lại sau.", headers={"Retry-After": "60"})
        rate_counts[key] = count + 1


def unauthorized():
    return HTTPException(401, "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.", headers={"WWW-Authenticate": "Bearer"})


def optional_session(request: Request, db: Session | None = Depends(get_db)) -> MemberSession | None:
    values = request.headers.getlist("authorization")
    if service := request.app.state.sso:
        if values:
            raise unauthorized()
        if SESSION_COOKIE in request.cookies and request.method not in {"GET", "HEAD"}:
            service.check_origin(request)
        return service.member_from_request(request)
    if not values:
        return None
    scheme, _, token = values[0].partition(" ")
    if len(values) != 1 or scheme.lower() != "bearer" or not token:
        raise unauthorized()
    try:
        session_id = session_signer.loads(token, max_age=SESSION_TTL)
    except BadData:
        raise unauthorized() from None
    session = db.get(LoginSession, session_id)
    if session is None or session.expires_at <= int(time.time()):
        raise unauthorized()
    return session


def require_session(session: MemberSession | None = Depends(optional_session)) -> MemberSession:
    if session is None:
        raise unauthorized()
    return session


def history_owner(user_id: str, session: MemberSession = Depends(require_session)):
    try:
        identifier = UUID(user_id) if isinstance(session, SSOMember) else int(user_id)
    except ValueError:
        raise HTTPException(422, "Mã tài khoản không hợp lệ.") from None
    if identifier != session.user_id:
        raise HTTPException(403, "Bạn không có quyền truy cập lịch sử của tài khoản này.")
    return session


def legacy_only(request: Request):
    if request.app.state.sso:
        raise HTTPException(404, "Phương thức này không khả dụng.")


@app.get("/auth/config")
def auth_config(request: Request):
    return {"sso_enabled": request.app.state.sso is not None}


# === 4. MACHINE LEARNING MODELS ===
MODEL_DIR = Path(__file__).resolve().parents[1] / "model"
MAIN_MODEL_PATH = MODEL_DIR / "iris_svm_model.pkl"
if not MAIN_MODEL_PATH.exists():
    raise FileNotFoundError(
        f"Main SVM model not found at {MAIN_MODEL_PATH}. "
        "Create it with `python model/save_model.py`."
    )
main_model = joblib.load(MAIN_MODEL_PATH)

KERNEL_MODEL_FILES = {
    "linear": "iris_svm_linear_model.pkl",
    "rbf": "iris_svm_rbf_model.pkl",
    "polynomial": "iris_svm_poly_model.pkl",
    "sigmoid": "iris_svm_sigmoid_model.pkl",
}
comparison_models = {}



# === MODEL CLASS LABELS ===
target_names = [
    "setosa",
    "versicolor",
    "virginica"
]

# === 5. PYDANTIC SCHEMAS ===
class IrisInput(BaseModel):
    kernels: list[str] = Field(
        default_factory=list,
        description="Optional kernels to compare with the main SVM model"
    )

    sepal_length: float = Field(
        ...,
        gt=0,
        le=10,
        description="Chiều dài đài hoa (cm)"
    )

    sepal_width: float = Field(
        ...,
        gt=0,
        le=10,
        description="Chiều rộng đài hoa (cm)"
    )

    petal_length: float = Field(
        ...,
        gt=0,
        le=10,
        description="Chiều dài cánh hoa (cm)"
    )

    petal_width: float = Field(
        ...,
        gt=0,
        le=10,
        description="Chiều rộng cánh hoa (cm)"
    )

class BatchIrisSample(BaseModel):
    sepal_length: float = Field(..., gt=0, le=10, allow_inf_nan=False)
    sepal_width: float = Field(..., gt=0, le=10, allow_inf_nan=False)
    petal_length: float = Field(..., gt=0, le=10, allow_inf_nan=False)
    petal_width: float = Field(..., gt=0, le=10, allow_inf_nan=False)


class BatchPredictionInput(BaseModel):
    kernels: list[str] = Field(default_factory=list, max_length=4)
    kernel: str | None = Field(default=None)
    samples: list[BatchIrisSample] = Field(..., min_length=1, max_length=500)


class RegisterInput(BaseModel):
    username: str = Field(
        ...,
        min_length=3,
        max_length=50,
        description="Tên đăng nhập"
    )

    password: str = Field(
        ...,
        min_length=6,
        max_length=100,
        description="Mật khẩu"
    )

class LoginInput(BaseModel):
    username: str = Field(
        ...,
        min_length=3,
        max_length=50,
        description="Tên đăng nhập"
    )

    password: str = Field(
        ...,
        min_length=6,
        max_length=100,
        description="Mật khẩu"
    )


class ChangePasswordInput(BaseModel):
    current_password: str = Field(
        ...,
        min_length=1,
        description="Mật khẩu hiện tại"
    )

    new_password: str = Field(
        ...,
        min_length=6,
        max_length=100,
        description="Mật khẩu mới"
    )

# === 3. DATABASE INITIALIZATION ===
def create_database_tables():
    Base.metadata.create_all(bind=engine)
    history_columns = {
        column["name"]
        for column in inspect(engine).get_columns("prediction_history")
    }
    with engine.begin() as connection:
        if "comparison_kernels" not in history_columns:
            connection.execute(
                text("ALTER TABLE prediction_history ADD COLUMN comparison_kernels TEXT")
            )


# === 7. API ENDPOINTS ===
@app.get("/")
def root():

    return {
        "message": "Iris classification API is running"
    }


@app.get("/evaluation")
def model_evaluation():
    """Return separate fixed-holdout and train-only cross-validation results."""
    return get_evaluation_report()


@app.post("/predict", dependencies=[Depends(limit_requests)])
def predict(
    data: IrisInput,
    request: Request,
    session: MemberSession | None = Depends(optional_session),
    db: Session = Depends(get_db),
):
    features = np.array([[
        data.sepal_length,
        data.sepal_width,
        data.petal_length,
        data.petal_width,
    ]])

    # The original, separately trained SVM always produces the official result.
    prediction_started_at = time.perf_counter()
    main_prediction = int(main_model.predict(features)[0])
    prediction_time_ms = (time.perf_counter() - prediction_started_at) * 1000
    main_result = target_names[main_prediction]

    if len(set(data.kernels)) != len(data.kernels):
        raise HTTPException(
            status_code=422,
            detail="The kernels list must not contain duplicates.",
        )

    unsupported_kernels = [
        kernel for kernel in data.kernels if kernel not in KERNEL_MODEL_FILES
    ]
    if unsupported_kernels:
        raise HTTPException(
            status_code=422,
            detail="Unsupported kernels: " + ", ".join(unsupported_kernels),
        )

    comparison_results = {}
    comparison_times_ms = {}
    for kernel in data.kernels:
        if kernel not in comparison_models:
            model_path = MODEL_DIR / KERNEL_MODEL_FILES[kernel]
            if not model_path.exists():
                raise HTTPException(
                    status_code=500,
                    detail=f"Comparison model file not found: {model_path.name}",
                )
            comparison_models[kernel] = joblib.load(model_path)

        comparison_started_at = time.perf_counter()
        prediction = int(comparison_models[kernel].predict(features)[0])
        comparison_times_ms[kernel] = round(
            (time.perf_counter() - comparison_started_at) * 1000,
            4,
        )
        comparison_results[kernel] = target_names[prediction]

    if session is not None:
        values = {
            "sepal_length": data.sepal_length, "sepal_width": data.sepal_width,
            "petal_length": data.petal_length, "petal_width": data.petal_width,
            "prediction": main_prediction, "species": main_result,
            "comparison_kernels": data.kernels, "prediction_time_ms": round(prediction_time_ms, 4),
        }
        if isinstance(session, SSOMember):
            request.app.state.sso.store.save_prediction(session.user_id, values)
        else:
            values["comparison_kernels"] = json.dumps(data.kernels)
            db.add(PredictionHistory(user_id=session.user_id, **values))
            db.commit()

    return {
        "main_result": main_result,
        "main_prediction_time_ms": round(prediction_time_ms, 4),
        "comparison_results": comparison_results,
        "comparison_times_ms": comparison_times_ms,
        "history_saved": session is not None,
    }

@app.post("/predict/batch", dependencies=[Depends(limit_requests), Depends(optional_session)])
def predict_batch(data: BatchPredictionInput):
    kernel = data.kernel if data.kernel is not None else "original"
    if kernel != "original" and kernel not in KERNEL_MODEL_FILES:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported kernel: {kernel}",
        )

    # Keep the former comparison request shape working for existing clients.
    legacy_comparison_kernels = data.kernels if data.kernel is None else []
    if len(set(legacy_comparison_kernels)) != len(legacy_comparison_kernels):
        raise HTTPException(
            status_code=422,
            detail="The kernels list must not contain duplicates.",
        )

    unsupported_kernels = [
        item for item in legacy_comparison_kernels if item not in KERNEL_MODEL_FILES
    ]
    if unsupported_kernels:
        raise HTTPException(
            status_code=422,
            detail="Unsupported kernels: " + ", ".join(unsupported_kernels),
        )

    features = np.array([
        [
            sample.sepal_length,
            sample.sepal_width,
            sample.petal_length,
            sample.petal_width,
        ]
        for sample in data.samples
    ])
    model = main_model
    if kernel != "original":
        if kernel not in comparison_models:
            model_path = MODEL_DIR / KERNEL_MODEL_FILES[kernel]
            if not model_path.exists():
                raise HTTPException(
                    status_code=500,
                    detail=f"Selected model file not found: {model_path.name}",
                )
            comparison_models[kernel] = joblib.load(model_path)
        model = comparison_models[kernel]

    predictions = []
    sample_metrics = []
    inference_time_ms = 0.0
    for sample_features in features:
        sample_matrix = sample_features.reshape(1, -1)
        inference_started_at = time.perf_counter()
        prediction = int(model.predict(sample_matrix)[0])
        decision_scores = np.asarray(model.decision_function(sample_matrix)).reshape(-1)
        prediction_time_ms = (time.perf_counter() - inference_started_at) * 1000
        inference_time_ms += prediction_time_ms

        if decision_scores.size == 1:
            confidence_margin = abs(float(decision_scores[0]))
        else:
            predicted_class_index = int(np.flatnonzero(np.asarray(model.classes_) == prediction)[0])
            other_scores = np.delete(decision_scores, predicted_class_index)
            confidence_margin = float(decision_scores[predicted_class_index] - other_scores.max())

        predictions.append(prediction)
        sample_metrics.append({
            "confidence_margin": round(confidence_margin, 4),
            "prediction_time_ms": round(prediction_time_ms, 4),
        })
    predictions = np.asarray(predictions)

    comparison_predictions = {}
    for comparison_kernel in legacy_comparison_kernels:
        if comparison_kernel not in comparison_models:
            model_path = MODEL_DIR / KERNEL_MODEL_FILES[comparison_kernel]
            if not model_path.exists():
                raise HTTPException(
                    status_code=500,
                    detail=f"Comparison model file not found: {model_path.name}",
                )
            comparison_models[comparison_kernel] = joblib.load(model_path)
        comparison_predictions[comparison_kernel] = comparison_models[comparison_kernel].predict(features)

    results = []
    for index, sample in enumerate(data.samples):
        results.append({
            "sepal_length": sample.sepal_length,
            "sepal_width": sample.sepal_width,
            "petal_length": sample.petal_length,
            "petal_width": sample.petal_width,
            "main_result": target_names[int(predictions[index])],
            "prediction": target_names[int(predictions[index])],
            "confidence_margin": sample_metrics[index]["confidence_margin"],
            "prediction_time_ms": sample_metrics[index]["prediction_time_ms"],
            "comparison_results": {
                comparison_kernel: target_names[int(comparison_predictions[comparison_kernel][index])]
                for comparison_kernel in comparison_predictions
            },
        })

    return {
        "total": len(results),
        "counts": {
            species: int(np.count_nonzero(predictions == index))
            for index, species in enumerate(target_names)
        },
        "results": results,
        "kernel_used": kernel,
        "inference_time_ms": round(inference_time_ms, 4),
        "history_saved": False,
    }


@app.get("/db-test", dependencies=[Depends(legacy_only)])
def database_test(db: Session = Depends(get_db)):

    result = db.execute(text("SELECT 1"))
    value = result.scalar()

    return {
        "database": "IrisSVM_DB",
        "status": "connected",
        "test": value
    }

@app.post("/register", dependencies=[Depends(legacy_only)])
def register(data: RegisterInput, db: Session = Depends(get_db)):
    username = data.username.strip()
    if len(username) < 3:
        raise HTTPException(422, "Tên đăng nhập phải có ít nhất 3 ký tự.")
    password = valid_bcrypt_password(data.password)

    existing_user = db.execute(
        select(User).where(func.lower(User.username) == username.lower())
    ).scalar_one_or_none()

    if existing_user:
        raise HTTPException(
            status_code=400,
            detail="Tên đăng nhập đã tồn tại."
        )

    password_hash = bcrypt.hashpw(
        password,
        bcrypt.gensalt()
    ).decode("utf-8")

    new_user = User(
        username=username,
        password_hash=password_hash
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)

    return {
        "message": "Đăng ký tài khoản thành công.",
        "user_id": new_user.id,
        "username": new_user.username
    }


def valid_bcrypt_password(password: str) -> bytes:
    encoded = password.encode("utf-8")
    if len(encoded) > 72:
        raise HTTPException(422, "Mật khẩu không được vượt quá 72 byte UTF-8.")
    return encoded


def password_matches(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), stored_hash.encode("utf-8"))
    except ValueError:
        return False


@app.post("/login", dependencies=[Depends(legacy_only), Depends(limit_requests)])
def login(data: LoginInput, db: Session = Depends(get_db)):
    user = db.execute(
        select(User).where(func.lower(User.username) == data.username.strip().lower())
        .with_for_update()
    ).scalar_one_or_none()
    if not user or not password_matches(data.password, user.password_hash):
        raise HTTPException(401, "Tên đăng nhập hoặc mật khẩu không đúng.")

    now = int(time.time())
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
    session = LoginSession(
        id=secrets.token_urlsafe(32),
        user_id=user.id,
        expires_at=now + SESSION_TTL,
    )
    token = session_signer.dumps(session.id)
    db.add(session)
    db.commit()
    return {
        "message": "Đăng nhập thành công.",
        "user_id": user.id,
        "username": user.username,
        "access_token": token,
        "token_type": "bearer",
    }


@app.get("/session", dependencies=[Depends(legacy_only)])
def current_session(session: LoginSession = Depends(require_session), db: Session = Depends(get_db)):
    user = db.get(User, session.user_id)
    return {"user_id": user.id, "username": user.username}


@app.post("/logout", dependencies=[Depends(legacy_only)])
def logout(session: LoginSession = Depends(require_session), db: Session = Depends(get_db)):
    db.delete(session)
    db.commit()
    return {"message": "Đã đăng xuất."}


@app.post("/change-password", dependencies=[Depends(legacy_only)])
def change_password(
    data: ChangePasswordInput,
    session: LoginSession = Depends(require_session),
    db: Session = Depends(get_db),
):
    user = db.get(User, session.user_id, with_for_update=True)
    if not password_matches(data.current_password, user.password_hash):
        raise HTTPException(400, "Mật khẩu hiện tại không đúng.")

    new_password = valid_bcrypt_password(data.new_password)
    if password_matches(data.new_password, user.password_hash):
        raise HTTPException(400, "Mật khẩu mới phải khác mật khẩu hiện tại.")

    user.password_hash = bcrypt.hashpw(new_password, bcrypt.gensalt()).decode("utf-8")
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
    db.commit()
    return {"message": "Đổi mật khẩu thành công."}


# === 6. HELPER FUNCTIONS ===
def serialize_history_timestamp(created_at: datetime) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)

    return created_at.isoformat()


def deserialize_history_comparison_kernels(value):
    if isinstance(value, list):
        return value
    if not value:
        return None
    try:
        kernels = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return None
    return kernels if isinstance(kernels, list) else None


@app.get("/history/{user_id}")
def get_prediction_history(
    request: Request,
    session: MemberSession = Depends(history_owner),
    db: Session = Depends(get_db),
):
    if isinstance(session, SSOMember):
        username = session.username
        items = request.app.state.sso.store.history(session.user_id)
    else:
        username = db.get(User, session.user_id).username
        items = db.execute(
            select(*(column for column in PredictionHistory.__table__.c if column.name != "user_id"))
            .where(PredictionHistory.user_id == session.user_id)
            .order_by(PredictionHistory.created_at.desc())
        ).mappings().all()

    return {
        "user_id": session.user_id,
        "username": username,
        "total": len(items),
        "history": [
            {
                **item,
                "comparison_kernels": deserialize_history_comparison_kernels(item["comparison_kernels"]),
                "created_at": serialize_history_timestamp(item["created_at"]),
            }
            for item in items
        ],
    }


def delete_owned_history(request, session, db, history_id=None):
    if isinstance(session, SSOMember):
        return request.app.state.sso.store.delete_history(session.user_id, history_id)
    statement = delete(PredictionHistory).where(PredictionHistory.user_id == session.user_id)
    if history_id is not None:
        statement = statement.where(PredictionHistory.id == history_id)
    result = db.execute(statement)
    db.commit()
    return result.rowcount or 0


@app.delete("/history/{user_id}/{history_id}")
def delete_prediction_history(
    request: Request,
    history_id: int,
    session: MemberSession = Depends(history_owner),
    db: Session = Depends(get_db),
):
    if not delete_owned_history(request, session, db, history_id):
        raise HTTPException(404, "Không tìm thấy bản ghi lịch sử của tài khoản này.")
    return {"message": "Đã xóa bản ghi lịch sử dự đoán.", "deleted": 1}


@app.delete("/history/{user_id}")
def delete_all_prediction_history(
    request: Request,
    session: MemberSession = Depends(history_owner),
    db: Session = Depends(get_db),
):
    count = delete_owned_history(request, session, db)
    return {"message": f"Đã xóa {count} bản ghi lịch sử dự đoán.", "deleted": count}
