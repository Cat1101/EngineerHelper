from urllib.request import build_opener

from engineer_helper.auth import Account, Authentication, AuthSettings


def authenticate_test_server(server):
    origin = f"http://127.0.0.1:{server.server_port}"
    issuer = "http://localhost:8080/realms/test"
    auth = Authentication(AuthSettings(origin, issuer, "test", "test-secret"))
    auth.provider_endpoints = dict
    server.authentication = auth
    identity, session = auth.create_session(
        Account(
            issuer, "test-technologist", "Test Technologist", ("engineer",)
        ),
        issuer + "/logout",
    )
    opener = build_opener()
    opener.addheaders = [
        ("Cookie", f"{auth.session_cookie}={identity}"),
        ("Origin", origin),
        ("X-CSRF-Token", session.csrf_token),
    ]
    return opener.open
