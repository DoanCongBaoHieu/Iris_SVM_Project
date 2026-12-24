"""HIEU ID OAuth/OIDC client and Iris-only application sessions."""
from dataclasses import dataclass, field
from hmac import compare_digest
import logging
import os
from secrets import token_urlsafe
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadData, URLSafeTimedSerializer

from backend.sso_store import SSOMember, SSOStore


SESSION_COOKIE = "iris_sso_session"
FLOW_COOKIE = "iris_sso_flow"
FLOW_TTL = 600
SESSION_TTL = 8 * 3600
ASYMMETRIC_ALGORITHMS = {"ES256", "RS256"}
OIDC_CLOCK_SKEW_SECONDS = 60
router = APIRouter(prefix="/auth/sso")
logger = logging.getLogger(__name__)


def origin(value: str) -> str:
    url = urlsplit(value)
    return f"{url.scheme}://{url.netloc}"


def valid_browser_url(value: str) -> bool:
    url = urlsplit(value)
    return (
        bool(url.hostname) and not url.username and not url.password
        and not url.query and not url.fragment
        and (url.scheme == "https" or (url.scheme == "http" and url.hostname == "localhost"))
    )


@dataclass(frozen=True)
class SSOSettings:
    supabase_url: str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    frontend_url: str
    database_url: str = field(repr=False)
    session_secret: str = field(repr=False)

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        enabled = env.get("SSO_ENABLED", "false").strip().lower()
        if enabled == "false":
            return None
        if enabled != "true":
            raise RuntimeError("SSO_ENABLED must be true or false.")
        keys = (
            "SUPABASE_URL", "SSO_CLIENT_ID", "SSO_CLIENT_SECRET", "SSO_REDIRECT_URI",
            "SUPABASE_DATABASE_URL", "IRIS_SESSION_SECRET",
        )
        values = {key: env.get(key, "").strip() for key in keys}
        missing = [key for key in keys if not values[key]]
        if missing:
            raise RuntimeError(f"Missing Iris SSO settings: {', '.join(missing)}.")
        frontend = env.get("SSO_FRONTEND_URL", "http://localhost:5501").strip().rstrip("/")
        redirect = values["SSO_REDIRECT_URI"]
        supabase = values["SUPABASE_URL"].rstrip("/")
        if not valid_browser_url(supabase) or origin(supabase) != supabase:
            raise RuntimeError("SUPABASE_URL must be the project origin.")
        if not valid_browser_url(redirect) or urlsplit(redirect).path != "/auth/sso/callback":
            raise RuntimeError("SSO_REDIRECT_URI must point to /auth/sso/callback on localhost or HTTPS.")
        if not valid_browser_url(frontend) or urlsplit(frontend).scheme != urlsplit(redirect).scheme:
            raise RuntimeError("SSO_FRONTEND_URL must match the callback scheme and use localhost or HTTPS.")
        if len(values["IRIS_SESSION_SECRET"]) < 32:
            raise RuntimeError("IRIS_SESSION_SECRET must be at least 32 characters.")
        return cls(supabase, values["SSO_CLIENT_ID"], values["SSO_CLIENT_SECRET"], redirect,
                   frontend, values["SUPABASE_DATABASE_URL"], values["IRIS_SESSION_SECRET"])


class SSOService:
    def __init__(self, settings: SSOSettings):
        self.settings = settings
        self.issuer = f"{settings.supabase_url}/auth/v1"
        self.secure = urlsplit(settings.redirect_uri).scheme == "https"
        self.flow_signer = URLSafeTimedSerializer(settings.session_secret, salt="iris-oidc-flow-v1")
        self.session_signer = URLSafeTimedSerializer(settings.session_secret, salt="iris-sso-session-v1")
        self.store = SSOStore(settings.database_url)

    def start(self):
        import jwt
        import requests

        self.store.check()
        try:
            response = requests.get(f"{self.issuer}/.well-known/openid-configuration",
                                    timeout=5, allow_redirects=False)
            response.raise_for_status()
            metadata = response.json()
            self.check_metadata(metadata)
            algorithms = ASYMMETRIC_ALGORITHMS.intersection(metadata["id_token_signing_alg_values_supported"])
            jwks = jwt.PyJWKClient(metadata["jwks_uri"], lifespan=300, timeout=5)
            if not any(key.algorithm_name in algorithms for key in jwks.get_signing_keys()):
                raise ValueError("No asymmetric signing key.")
        except (jwt.PyJWTError, requests.RequestException, TypeError, KeyError, AttributeError, ValueError):
            raise RuntimeError("Iris SSO discovery failed. Verify OAuth Server, PKCE, client_secret_basic and an asymmetric OIDC signing key.") from None
        self.metadata = metadata
        self.algorithms = sorted(algorithms)
        self.jwks = jwks

    def check_metadata(self, metadata: dict):
        if metadata["issuer"] != self.issuer:
            raise ValueError("Unexpected issuer.")
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            endpoint = metadata[name]
            if not valid_browser_url(endpoint) or origin(endpoint) != self.settings.supabase_url:
                raise ValueError("Unexpected issuer endpoint.")
        requirements = {
            "code_challenge_methods_supported": "S256",
            "token_endpoint_auth_methods_supported": "client_secret_basic",
            "response_types_supported": "code",
            "scopes_supported": "openid",
        }
        if any(value not in metadata.get(key, []) for key, value in requirements.items()):
            raise ValueError("OAuth discovery does not advertise required capabilities.")

    def client(self):
        from authlib.integrations.requests_client import OAuth2Session

        return OAuth2Session(
            self.settings.client_id, self.settings.client_secret,
            redirect_uri=self.settings.redirect_uri, scope="openid profile",
            token_endpoint_auth_method="client_secret_basic",
            code_challenge_method="S256",
        )

    def authorize(self, signup: bool):
        flow = {"state": token_urlsafe(32), "nonce": token_urlsafe(32), "verifier": token_urlsafe(48)}
        params = {}
        if signup and "create" in self.metadata.get("prompt_values_supported", []):
            params["prompt"] = "create"
        with self.client() as client:
            url, _ = client.create_authorization_url(
                self.metadata["authorization_endpoint"], state=flow["state"],
                nonce=flow["nonce"], code_verifier=flow["verifier"], **params,
            )
        return url, self.flow_signer.dumps(flow)

    def exchange(self, code: str, flow: dict):
        with self.client() as client:
            token = client.fetch_token(
                self.metadata["token_endpoint"], grant_type="authorization_code",
                code=code, code_verifier=flow["verifier"], timeout=8,
                allow_redirects=False,
            )
        return self.verify_identity(token["id_token"], flow["nonce"])

    def verify_identity(self, id_token: str, nonce: str):
        import jwt

        header = jwt.get_unverified_header(id_token)
        if header.get("alg") not in self.algorithms:
            raise jwt.InvalidAlgorithmError("Unexpected signing algorithm.")
        key = self.jwks.get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token, key, issuer=self.issuer, audience=self.settings.client_id,
            algorithms=self.algorithms, leeway=OIDC_CLOCK_SKEW_SECONDS, options={
                "require": ["sub", "iss", "aud", "exp", "iat", "nonce"],
                "strict_aud": True,
            },
        )
        if not same_value(claims["nonce"], nonce):
            raise jwt.InvalidTokenError("Invalid nonce.")
        for claim in ("azp", "client_id"):
            if claim in claims and claims[claim] != self.settings.client_id:
                raise jwt.InvalidTokenError("Invalid OAuth client.")
        user_id = UUID(claims["sub"])
        name = next((value.strip()[:120] for key in ("name", "preferred_username")
                     if isinstance(value := claims.get(key), str) and value.strip()), "Thành viên")
        ttl = min(SESSION_TTL, int(claims["exp"]) - int(time.time()))
        if ttl <= 0:
            raise jwt.ExpiredSignatureError("Expired identity.")
        return SSOMember(user_id, uuid4(), name), ttl

    def member_from_request(self, request: Request):
        cookie = request.cookies.get(SESSION_COOKIE)
        if cookie is None:
            return None
        try:
            uid, sid = self.session_signer.loads(cookie, max_age=SESSION_TTL)
            member = self.store.get_session(UUID(uid), UUID(sid))
        except (BadData, ValueError, TypeError):
            member = None
        if member is None:
            raise HTTPException(401, "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.")
        return member

    def check_origin(self, request: Request):
        if request.headers.get("origin") not in {
            origin(self.settings.frontend_url), origin(self.settings.redirect_uri),
        }:
            raise HTTPException(403, "Yêu cầu không đến từ giao diện được phép.")

    def cookie(self, response: Response, key: str, value: str, ttl: int, path: str = "/"):
        response.set_cookie(key, value, max_age=ttl, path=path, httponly=True,
                            secure=self.secure, samesite="lax")

    def redirect(self, page: str):
        return RedirectResponse(f"{self.settings.frontend_url}/{page}", status_code=303)


def same_value(value, expected) -> bool:
    return (isinstance(value, str) and isinstance(expected, str)
            and compare_digest(value.encode("utf-8"), expected.encode("utf-8")))


def sso_service(request: Request) -> SSOService:
    service = request.app.state.sso
    if service is None:
        raise HTTPException(404, "Không tìm thấy phương thức đăng nhập.")
    return service


@router.get("/login")
def login(request: Request, register: bool = False):
    service = sso_service(request)
    try:
        member = service.member_from_request(request)
    except HTTPException:
        member = None
    if member and not register:
        return service.redirect("index.html")
    url, flow = service.authorize(register)
    response = RedirectResponse(url, status_code=303)
    service.cookie(response, FLOW_COOKIE, flow, FLOW_TTL, "/auth/sso")
    return response


@router.get("/callback")
def callback(request: Request):
    from authlib.integrations.base_client.errors import OAuthError
    import jwt
    import requests
    from sqlalchemy.exc import SQLAlchemyError

    service = sso_service(request)
    query = request.query_params
    try:
        flow = service.flow_signer.loads(request.cookies.get(FLOW_COOKIE, ""), max_age=FLOW_TTL)
        states, codes = query.getlist("state"), query.getlist("code")
        if (len(states) != 1 or not same_value(states[0], flow["state"]) or len(codes) != 1
                or not codes[0] or "error" in query or query.get("iss", service.issuer) != service.issuer):
            raise ValueError("Invalid authorization response.")
        member, ttl = service.exchange(codes[0], flow)
        service.store.start_session(member, ttl)
        response = service.redirect("index.html")
        token = service.session_signer.dumps([str(member.user_id), str(member.session_id)])
        service.cookie(response, SESSION_COOKIE, token, ttl)
    except (BadData, ValueError, OAuthError, jwt.PyJWTError, requests.RequestException,
            SQLAlchemyError, KeyError, TypeError) as error:
        # Keep the browser response generic; log only the exception class so no
        # authorization code, token, password, or provider response is exposed.
        logger.error("SSO callback failed: %s", type(error).__name__)
        response = service.redirect("login-form.html?login=failed")
    response.delete_cookie(FLOW_COOKIE, path="/auth/sso", httponly=True, secure=service.secure, samesite="lax")
    return response


@router.get("/me")
def me(request: Request):
    service = sso_service(request)
    member = service.member_from_request(request)
    if member is None:
        raise HTTPException(401, "Bạn chưa đăng nhập.")
    return {"user_id": str(member.user_id), "username": member.username}


@router.post("/logout")
def logout(request: Request, response: Response):
    service = sso_service(request)
    service.check_origin(request)
    try:
        member = service.member_from_request(request)
    except HTTPException:
        member = None
    if member:
        service.store.revoke(member)
    response.delete_cookie(SESSION_COOKIE, httponly=True, secure=service.secure, samesite="lax")
    response.delete_cookie(FLOW_COOKIE, path="/auth/sso", httponly=True, secure=service.secure, samesite="lax")
    return {"message": "Đã đăng xuất khỏi Iris."}
