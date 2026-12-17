import os
from dataclasses import dataclass, field
from hmac import compare_digest
from http.cookies import SimpleCookie
from ipaddress import ip_address
from math import ceil
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from urllib.parse import urlencode, urlsplit

import requests
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.requests_client import OAuth2Session
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from joserfc.jws import JWSRegistry

LOGIN_SECONDS = 300
OIDC_TIMEOUT = 10
WORK_ROLES = frozenset({"engineer", "senior_engineer"})
WORK_ROLES_CLAIM = "engineer_helper_roles"
ENDPOINTS = (
    "authorization_endpoint",
    "token_endpoint",
    "jwks_uri",
    "end_session_endpoint",
)
ENV_NAMES = {
    "APP_ORIGIN",
    "OIDC_ISSUER",
    "OIDC_CLIENT_ID",
    "OIDC_CLIENT_SECRET",
    "SESSION_TTL_SECONDS",
}


class InvalidLogin(ValueError):
    pass


class ProviderUnavailable(RuntimeError):
    pass


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def checked_url(value):
    url = urlsplit(value)
    if (
        not value
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        or "\\" in value
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or url.port == 0
        or (
            url.scheme != "https"
            and not (url.scheme == "http" and loopback(url.hostname))
        )
    ):
        raise ValueError("Укажите HTTPS URL или HTTP URL на loopback.")
    return url


@dataclass(frozen=True)
class AuthSettings:
    origin: str
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    session_seconds: int = 3600

    def __post_init__(self):
        origin = checked_url(self.origin)
        checked_url(self.issuer)
        if origin.path or self.issuer.endswith("/"):
            raise ValueError(
                "Укажите APP_ORIGIN и OIDC_ISSUER без конечного /."
            )
        host = origin.hostname
        authority = f"[{host}]" if ":" in host else host
        default_port = 443 if origin.scheme == "https" else 80
        if origin.port and origin.port != default_port:
            authority += f":{origin.port}"
        object.__setattr__(self, "origin", f"{origin.scheme}://{authority}")
        if not self.client_id or not self.client_secret:
            raise ValueError("Заполните OIDC_CLIENT_ID и OIDC_CLIENT_SECRET.")
        if not 1 <= self.session_seconds <= 86400:
            raise ValueError("SESSION_TTL_SECONDS должен быть от 1 до 86400.")

    @classmethod
    def from_environment(cls, path, port):
        values = {}
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                name, separator, value = line.partition("=")
                name = name.strip()
                if separator and name in ENV_NAMES:
                    values.setdefault(name, value.strip().strip("\"'"))
        values.update(
            {key: os.environ[key] for key in ENV_NAMES & os.environ.keys()}
        )
        try:
            duration = int(values.get("SESSION_TTL_SECONDS", "3600"))
        except ValueError as error:
            raise ValueError(
                "SESSION_TTL_SECONDS должен быть целым числом."
            ) from error
        return cls(
            values.get("APP_ORIGIN", f"http://127.0.0.1:{port}"),
            values.get(
                "OIDC_ISSUER", "http://localhost:8080/realms/engineer-helper"
            ),
            values.get("OIDC_CLIENT_ID", "engineer-helper"),
            values.get("OIDC_CLIENT_SECRET", ""),
            duration,
        )

    @property
    def secure(self):
        return urlsplit(self.origin).scheme == "https"

    @property
    def callback(self):
        return self.origin + "/auth/callback"


@dataclass(frozen=True)
class Account:
    issuer: str
    sub: str
    display_name: str
    roles: tuple[str, ...] = ()

    def payload(self):
        return {
            "issuer": self.issuer,
            "sub": self.sub,
            "display_name": self.display_name,
        }


@dataclass(frozen=True)
class Session:
    account: Account
    csrf_token: str
    expires_at: float
    logout_url: str


@dataclass(frozen=True)
class Login:
    state: str
    nonce: str
    verifier: str
    expires_at: float
    endpoints: dict[str, str]
    review_id: str = ""


def matches(value, expected):
    return value.isascii() and compare_digest(value, expected)


def provider_json(url):
    try:
        with requests.Session() as client:
            client.trust_env = False
            response = client.get(
                url, timeout=OIDC_TIMEOUT, allow_redirects=False
            )
            if response.status_code != 200:
                raise ProviderUnavailable
            data = response.json()
    except (requests.RequestException, ValueError) as error:
        raise ProviderUnavailable from error
    if not isinstance(data, dict):
        raise ProviderUnavailable
    return data


class Authentication:
    def __init__(self, settings, *, clock=monotonic):
        self.settings = settings
        self.clock = clock
        self.lock = Lock()
        self.sessions = {}
        self.logins = {}
        self.host = urlsplit(settings.origin).netloc.lower()
        prefix = "__Host-" if settings.secure else ""
        self.session_cookie = prefix + "engineer_session"
        prefix = "__Secure-" if settings.secure else ""
        self.login_cookie = prefix + "engineer_login"

    def cookie(self, name, value, max_age):
        cookie = SimpleCookie({name: value})[name]
        cookie["path"] = "/auth/" if name == self.login_cookie else "/"
        cookie["httponly"] = True
        cookie["samesite"] = "Lax"
        cookie["max-age"] = max_age
        if self.settings.secure:
            cookie["secure"] = True
        return cookie.OutputString()

    def provider_endpoints(self):
        issuer = self.settings.issuer
        metadata = provider_json(issuer + "/.well-known/openid-configuration")
        try:
            if metadata.get("issuer") != issuer:
                raise ValueError
            authority = urlsplit(issuer)
            endpoints = {key: metadata[key] for key in ENDPOINTS}
            for value in endpoints.values():
                url = checked_url(value)
                if (url.scheme, url.netloc) != (
                    authority.scheme,
                    authority.netloc,
                ):
                    raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise ProviderUnavailable from error
        return endpoints

    def oidc_client(self):
        client = OAuth2Session(
            self.settings.client_id,
            self.settings.client_secret,
            token_endpoint_auth_method="client_secret_basic",
            scope="openid profile",
            redirect_uri=self.settings.callback,
            code_challenge_method="S256",
            default_timeout=OIDC_TIMEOUT,
        )
        client.trust_env = False
        return client

    def begin_login(self, previous, *, review_id=""):
        endpoints = self.provider_endpoints()
        login = Login(
            token_urlsafe(32),
            token_urlsafe(32),
            token_urlsafe(48),
            self.clock() + LOGIN_SECONDS,
            endpoints,
            review_id=review_id,
        )
        with self.oidc_client() as client:
            url, _ = client.create_authorization_url(
                endpoints["authorization_endpoint"],
                state=login.state,
                nonce=login.nonce,
                code_verifier=login.verifier,
                response_type="code",
            )
        identity = token_urlsafe(32)
        with self.lock:
            self.logins.pop(previous, None)
            self.store_current(self.logins, identity, login)
        return url, self.cookie(self.login_cookie, identity, LOGIN_SECONDS)

    def consume_login(self, identity, state):
        with self.lock:
            login = self.logins.get(identity)
            if login is None or not matches(state, login.state):
                raise InvalidLogin
            del self.logins[identity]
        if login.expires_at <= self.clock():
            raise InvalidLogin
        return login

    def finish_login(self, login, code):
        try:
            with self.oidc_client() as client:
                tokens = client.fetch_token(
                    login.endpoints["token_endpoint"],
                    grant_type="authorization_code",
                    code=code,
                    code_verifier=login.verifier,
                    allow_redirects=False,
                )
            id_token = tokens.get("id_token")
            if not isinstance(id_token, str) or not id_token:
                raise InvalidLogin
            keys = provider_json(login.endpoints["jwks_uri"])
            signed = jwt.decode(
                id_token,
                KeySet.import_key_set(keys),
                registry=JWSRegistry(
                    algorithms=["RS256"], strict_check_header=False
                ),
            )
            claims = CodeIDToken(
                signed.claims,
                signed.header,
                {"iss": {"values": [self.settings.issuer]}},
                {
                    "client_id": self.settings.client_id,
                    "nonce": login.nonce,
                    "access_token": tokens.get("access_token"),
                },
            )
            claims.validate()
            subject = claims["sub"]
            if not isinstance(subject, str) or not subject.strip():
                raise InvalidLogin
        except requests.RequestException as error:
            raise ProviderUnavailable from error
        except (
            AuthlibBaseError,
            JoseError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            raise InvalidLogin from error
        name = next(
            (
                value.strip()
                for key in ("name", "preferred_username")
                if isinstance(value := claims.get(key), str) and value.strip()
            ),
            subject,
        )
        values = claims.get(WORK_ROLES_CLAIM)
        roles = tuple(
            sorted(
                role
                for role in WORK_ROLES
                if isinstance(values, list) and role in values
            )
        )
        account = Account(self.settings.issuer, subject, name[:500], roles)
        logout_url = (
            login.endpoints["end_session_endpoint"]
            + "?"
            + urlencode(
                {
                    "client_id": self.settings.client_id,
                    "post_logout_redirect_uri": self.settings.origin + "/",
                }
            )
        )
        return self.create_session(account, logout_url)

    def store_current(self, records, identity, record):
        now = self.clock()
        for expired in [
            key for key, item in records.items() if item.expires_at <= now
        ]:
            del records[expired]
        records[identity] = record

    def create_session(self, account, logout_url):
        identity = token_urlsafe(32)
        seconds = self.settings.session_seconds
        session = Session(
            account, token_urlsafe(32), self.clock() + seconds, logout_url
        )
        with self.lock:
            self.store_current(self.sessions, identity, session)
        return identity, session

    def get_session(self, identity):
        with self.lock:
            session = self.sessions.get(identity)
            if session and session.expires_at <= self.clock():
                del self.sessions[identity]
                return None
            return session

    def remove_session(self, identity):
        with self.lock:
            return self.sessions.pop(identity, None)

    def session_payload(self, session):
        return {
            **session.account.payload(),
            "roles": session.account.roles,
            "csrf_token": session.csrf_token,
            "expires_in": max(0, ceil(session.expires_at - self.clock())),
        }
