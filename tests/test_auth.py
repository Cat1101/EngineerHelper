import json
import unittest
from base64 import b64encode, urlsafe_b64encode
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from threading import Thread
from time import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from engineer_helper.auth import Account, Authentication, AuthSettings
from engineer_helper.server import AnalysisServer
from joserfc import jwt
from joserfc.jwk import RSAKey

ROOT = Path(__file__).resolve().parents[1]
CLIENT_ID = "test-client"
CLIENT_SECRET = "test-client-secret"


class FakeOIDC(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeOIDCHandler)
        self.issuer = f"http://127.0.0.1:{self.server_port}/realm"
        self.signing_key = RSAKey.generate_key(parameters={"kid": "test-key"})
        self.codes = {}
        self.claims_overrides = {}
        self.token_requests = 0


class FakeOIDCHandler(BaseHTTPRequestHandler):
    def send_data(self, status, payload=None, *, location=None):
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        issuer = self.server.issuer
        if url.path == "/realm/.well-known/openid-configuration":
            self.send_data(
                200,
                {
                    "issuer": issuer,
                    "authorization_endpoint": issuer + "/authorize",
                    "token_endpoint": issuer + "/token",
                    "jwks_uri": issuer + "/jwks",
                    "end_session_endpoint": issuer + "/logout",
                },
            )
        elif url.path == "/realm/jwks":
            self.send_data(200, {"keys": [self.server.signing_key.as_dict()]})
        elif url.path == "/realm/authorize":
            params = {
                name: data[0] for name, data in parse_qs(url.query).items()
            }
            code = token_urlsafe(24)
            self.server.codes[code] = params
            query = urlencode(
                {"code": code, "state": params["state"], "iss": issuer}
            )
            self.send_data(302, location=params["redirect_uri"] + "?" + query)
        elif url.path == "/realm/logout":
            params = parse_qs(url.query)
            self.send_data(302, location=params["post_logout_redirect_uri"][0])
        else:
            self.send_data(404)

    def do_POST(self):
        self.server.token_requests += 1
        params = parse_qs(
            self.rfile.read(int(self.headers["Content-Length"])).decode()
        )
        code = params.get("code", [""])[0]
        request = self.server.codes.pop(code, {})
        verifier = params.get("code_verifier", [""])[0]
        challenge = (
            urlsafe_b64encode(sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        credentials = b64encode(
            f"{CLIENT_ID}:{CLIENT_SECRET}".encode()
        ).decode()
        if (
            self.path != "/realm/token"
            or self.headers.get("Authorization") != f"Basic {credentials}"
            or params.get("grant_type") != ["authorization_code"]
            or not verifier
            or challenge != request.get("code_challenge")
            or params.get("redirect_uri") != [request.get("redirect_uri")]
        ):
            self.send_data(400, {"error": "invalid_grant"})
            return
        claims = {
            "iss": self.server.issuer,
            "sub": "stable-subject",
            "name": "Тестовый технолог",
            "engineer_helper_roles": ["engineer", "unknown"],
            "aud": CLIENT_ID,
            "iat": int(time()),
            "exp": int(time()) + 600,
            "nonce": request["nonce"],
            **self.server.claims_overrides,
        }
        signer = self.server.signing_key
        if claims.pop("wrong_signature", False):
            signer = RSAKey.generate_key(parameters={"kid": "test-key"})
        id_token = jwt.encode(
            {"alg": "RS256", "kid": "test-key"}, claims, signer
        )
        self.send_data(
            200,
            {
                "id_token": id_token,
                "access_token": "only-on-server",
                "token_type": "Bearer",
                "refresh_token": "also-only-on-server",
            },
        )

    def log_message(self, _format, *_args):
        pass


class AuthenticationTest(unittest.TestCase):
    def start_server(self, server):
        worker = Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}
        )
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)

    def setUp(self):
        self.provider = FakeOIDC()
        self.start_server(self.provider)
        settings = SimpleNamespace(client_dir=ROOT / "client")
        self.server = AnalysisServer(("127.0.0.1", 0), settings)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.now = 0
        self.auth = Authentication(
            AuthSettings(
                self.origin, self.provider.issuer, CLIENT_ID, CLIENT_SECRET
            ),
            clock=lambda: self.now,
        )
        self.server.authentication = self.auth
        self.start_server(self.server)
        self.browser = self.new_browser()
        self.addCleanup(self.browser.close)

    def new_browser(self):
        browser = requests.Session()
        browser.trust_env = False
        return browser

    def request(self, method, path, *, browser=None, **options):
        return (browser or self.browser).request(
            method,
            self.origin + path,
            allow_redirects=False,
            timeout=5,
            **options,
        )

    def start_login(self, browser=None, *, path="/auth/login"):
        browser = browser or self.browser
        login = self.request("GET", path, browser=browser)
        self.assertEqual(login.status_code, 303)
        self.assertIn("HttpOnly", login.headers["Set-Cookie"])
        self.assertIn("SameSite=Lax", login.headers["Set-Cookie"])
        self.assertIn("Max-Age=300", login.headers["Set-Cookie"])
        self.assertNotIn("Secure", login.headers["Set-Cookie"])
        location = login.headers["Location"]
        params = parse_qs(urlsplit(location).query)
        self.assertEqual(params["response_type"], ["code"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertEqual(
            params["redirect_uri"], [self.origin + "/auth/callback"]
        )
        self.assertTrue(params["nonce"][0])
        self.assertNotIn("code_verifier", params)
        callback = browser.get(location, allow_redirects=False, timeout=5)
        self.assertEqual(callback.status_code, 302)
        return callback.headers["Location"].removeprefix(self.origin)

    def authenticate(self):
        response = self.request("GET", self.start_login())
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], "/")
        cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Max-Age=3600", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("only-on-server", cookie)
        response = self.request("GET", "/api/session")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json()

    def test_review_login_returns_to_original_proposal(self):
        review_id = "ab12" * 8
        path = f"/auth/login?review={review_id}"
        destination = f"/cowork-review.html?id={review_id}"
        callback = self.start_login(path=path)
        response = self.request("GET", callback + "&review=" + "c" * 32)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["Location"], destination)
        self.assertEqual(self.request("GET", destination).status_code, 200)
        self.assertEqual(
            self.request("GET", path).headers["Location"], destination
        )

    def test_invalid_or_duplicate_review_falls_back_to_home(self):
        path = "/auth/login?review="
        callback = self.start_login(path=path + "//example.org")
        self.assertEqual(self.request("GET", callback).headers["Location"], "/")
        duplicate = path + "a" * 32 + "&review=" + "b" * 32
        self.assertEqual(self.request("GET", duplicate).headers["Location"], "/")

    def test_api_and_source_links_require_a_session(self):
        for path in ("/", "/app.js", "/draft.js"):
            self.assertEqual(self.request("GET", path).status_code, 200)
        for method, paths in (
            (
                "GET",
                (
                    "session",
                    "status",
                    "plant-document?id=sample",
                    "plant-inventory?id=sample",
                ),
            ),
            ("HEAD", ("plant-document", "plant-inventory")),
            (
                "POST",
                (
                    "analyze",
                    "preview",
                    "checks",
                    "pdf-geometry",
                    "operation-resources",
                    "operation-draft",
                    "plant-resources",
                    "process-draft",
                    "process-revision",
                    "process-time",
                    "route-time",
                    "time-decision",
                    "experience",
                    "knowledge",
                    "knowledge-upload",
                    "work",
                    "logout",
                ),
            ),
        ):
            for path in paths:
                with self.subTest(method=method, path=path):
                    self.assertEqual(
                        self.request(method, f"/api/{path}").status_code, 401
                    )
        self.assertEqual(
            self.request(
                "GET", "/", headers={"Host": "other.example"}
            ).status_code,
            400,
        )

    def test_login_csrf_and_logout(self):
        session = self.authenticate()
        self.assertEqual(session["issuer"], self.provider.issuer)
        self.assertEqual(session["sub"], "stable-subject")
        self.assertEqual(session["display_name"], "Тестовый технолог")
        self.assertEqual(
            set(session),
            {
                "issuer",
                "sub",
                "display_name",
                "csrf_token",
                "expires_in",
                "roles",
            },
        )
        self.assertEqual(self.request("GET", "/api/session").json(), session)
        for headers in (
            {},
            {"X-CSRF-Token": "wrong"},
            {"X-CSRF-Token": session["csrf_token"]},
            {
                "X-CSRF-Token": session["csrf_token"],
                "Origin": "http://wrong.example",
            },
        ):
            with self.subTest(headers=headers):
                self.assertEqual(
                    self.request(
                        "POST", "/api/logout", headers=headers
                    ).status_code,
                    403,
                )
        headers = {
            "X-CSRF-Token": session["csrf_token"],
            "Origin": self.origin,
        }
        payload = {
            "dimension": {"raw": "M5-6H", "feature": "Thread", "region": ""}
        }
        self.assertEqual(
            self.request(
                "POST",
                "/api/operation-resources",
                headers=headers,
                json=payload,
            ).status_code,
            200,
        )
        old_cookie = self.browser.cookies.get(self.auth.session_cookie)
        response = self.request("POST", "/api/logout", headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Max-Age=0", response.headers["Set-Cookie"])
        logout = response.json()["logout_url"]
        self.assertEqual(
            parse_qs(urlsplit(logout).query),
            {
                "client_id": [CLIENT_ID],
                "post_logout_redirect_uri": [self.origin + "/"],
            },
        )
        self.assertEqual(
            self.browser.get(logout, allow_redirects=False, timeout=5).headers[
                "Location"
            ],
            self.origin + "/",
        )
        self.assertEqual(self.request("GET", "/api/session").status_code, 401)
        self.assertEqual(
            self.request(
                "GET",
                "/api/session",
                headers={"Cookie": f"{self.auth.session_cookie}={old_cookie}"},
            ).status_code,
            401,
        )

    def test_expired_sessions_and_login_attempts(self):
        path = self.start_login()
        self.now += 301
        self.assertEqual(self.request("GET", path).status_code, 400)
        self.assertEqual(self.provider.token_requests, 0)
        self.authenticate()
        self.now += 3600
        self.assertEqual(self.request("GET", "/api/session").status_code, 401)
        self.assertEqual(self.request("GET", "/auth/login").status_code, 303)

    def test_callback_requires_browser_binding_and_consumes_state_once(self):
        path = self.start_login()
        parsed = urlsplit(path)
        params = {
            key: values[0] for key, values in parse_qs(parsed.query).items()
        }
        identity = self.browser.cookies.get(self.auth.login_cookie)
        wrong = parsed.path + "?" + urlencode({**params, "state": "неверный"})
        self.assertEqual(self.request("GET", wrong).status_code, 400)
        with self.new_browser() as another:
            self.assertEqual(
                self.request("GET", path, browser=another).status_code, 400
            )
            self.assertEqual(self.provider.token_requests, 0)
            self.assertEqual(self.request("GET", path).status_code, 303)
            self.assertEqual(self.provider.token_requests, 1)
            replay = self.request(
                "GET",
                path,
                browser=another,
                headers={"Cookie": f"{self.auth.login_cookie}={identity}"},
            )
            self.assertEqual(replay.status_code, 400)
            self.assertEqual(self.provider.token_requests, 1)

    def test_invalid_id_token_claims_and_signature(self):
        for claims in (
            {"nonce": "wrong", "nonce_supported": False},
            {"iss": "http://localhost:9000/untrusted"},
            {"aud": "wrong"},
            {"exp": int(time()) - 1},
            {"sub": ""},
            {"wrong_signature": True},
        ):
            with self.subTest(claims=claims), self.new_browser() as browser:
                self.provider.claims_overrides = claims
                callback = self.start_login(browser)
                self.assertEqual(
                    self.request("GET", callback, browser=browser).status_code,
                    400,
                )
                self.assertEqual(
                    self.request(
                        "GET", "/api/session", browser=browser
                    ).status_code,
                    401,
                )

    def test_https_cookie_policy_and_loopback_http(self):
        with self.assertRaises(ValueError):
            AuthSettings(
                "http://192.168.10.10",
                self.provider.issuer,
                CLIENT_ID,
                CLIENT_SECRET,
            )
        with self.assertRaises(ValueError):
            AuthSettings(
                self.origin, "http://example.test", CLIENT_ID, CLIENT_SECRET
            )
        https = Authentication(
            AuthSettings(
                "https://127.0.0.1:443",
                self.provider.issuer,
                CLIENT_ID,
                CLIENT_SECRET,
            )
        )
        identity, _ = https.create_session(
            Account(self.provider.issuer, "sub", "Test"),
            self.provider.issuer + "/logout",
        )
        cookie = https.cookie(
            https.session_cookie, identity, https.settings.session_seconds
        )
        self.assertTrue(cookie.startswith("__Host-"))
        self.assertIn("; Secure", cookie)
        self.assertIn("Path=/", cookie)
        self.assertEqual(
            https.settings.callback, "https://127.0.0.1/auth/callback"
        )
