"""Sign in through the local browser and exercise the real MCP client."""

import argparse
import asyncio
import secrets
import webbrowser
from getpass import getpass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

from authlib.integrations.requests_client import OAuth2Session
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from engineer_helper.auth import checked_url


def login(issuer):
    callback = "http://127.0.0.1:8767/callback"
    verifier = secrets.token_urlsafe(48)
    with OAuth2Session(
        "gigacowork",
        getpass("Секрет клиента gigacowork: "),
        scope="openid",
        redirect_uri=callback,
        code_challenge_method="S256",
    ) as client:
        url, state = client.create_authorization_url(
            issuer + "/protocol/openid-connect/auth", code_verifier=verifier
        )

        class Callback(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if urlsplit(self.path).path != "/callback":
                    self.send_error(404)
                    return
                self.server.response = (
                    callback + "?" + urlsplit(self.path).query
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Return to PowerShell.")

        with HTTPServer(("127.0.0.1", 8767), Callback) as server:
            server.timeout = 120
            server.response = None
            webbrowser.open(url)
            server.handle_request()
            if not server.response:
                raise RuntimeError("Время ожидания входа истекло.")
            tokens = client.fetch_token(
                issuer + "/protocol/openid-connect/token",
                authorization_response=server.response,
                state=state,
                code_verifier=verifier,
            )
            return tokens["access_token"]


async def check(url, token):
    async with streamablehttp_client(
        url, headers={"Authorization": "Bearer " + token}
    ) as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            print([tool.name for tool in (await client.list_tools()).tools])
            result = await client.call_tool(
                "search_document", {"query": "2Н135"}
            )
            if result.isError or not result.content:
                raise RuntimeError("Поиск не вернул фрагменты.")
            for item in result.content:
                print(item.text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8766/mcp")
    parser.add_argument(
        "--issuer", default="http://localhost:8080/realms/engineer-helper"
    )
    args = parser.parse_args()
    checked_url(args.url)
    checked_url(args.issuer)
    asyncio.run(check(args.url, login(args.issuer)))
