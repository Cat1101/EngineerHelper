"""Authenticated MCP tools for the GigaCowork skills."""

import argparse
import asyncio
from pathlib import Path

import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from .auth import Account, checked_url
from .plant_catalog import Catalog
from .plant_documents import PlantDocuments
from .work import WorkStore


class Verifier:
    def __init__(self, issuer, audience):
        self.issuer = issuer
        self.audience = audience
        self.keys = jwt.PyJWKClient(issuer + "/protocol/openid-connect/certs")

    async def verify_token(self, token):
        try:
            key = await asyncio.to_thread(
                self.keys.get_signing_key_from_jwt, token
            )
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.audience,
                options={"require": ["exp", "sub", "iat"]},
            )
            roles = claims.get("engineer_helper_roles")
            if (
                claims.get("typ") != "Bearer"
                or claims.get("azp") != "gigacowork"
                or not isinstance(roles, list)
                or not any(r in ("engineer", "senior_engineer") for r in roles)
            ):
                return None
            return AccessToken(
                token=token,
                client_id="gigacowork",
                subject=claims["sub"],
                resource=self.audience,
                scopes=[],
                claims=claims,
                expires_at=claims["exp"],
            )
        except (jwt.PyJWTError, ValueError):
            return None


def account():
    claims = get_access_token().claims
    return Account(
        claims["iss"],
        claims["sub"],
        claims.get("preferred_username") or claims["sub"],
        tuple(claims["engineer_helper_roles"]),
    )


def build(store, docs, catalog, origin, issuer, resource, verifier, port):
    from .cowork import register

    server = FastMCP(
        "EngineerHelper",
        host="127.0.0.1",
        port=port,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[checked_url(resource).netloc, f"127.0.0.1:{port}"],
            allowed_origins=[resource.rsplit("/mcp", 1)[0]],
        ),
        stateless_http=True,
        json_response=True,
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=issuer,
            resource_server_url=resource,
            validate_token_resource=True,
        ),
    )

    @server.tool(
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    )
    def search_document(query: str) -> list:
        """Найти фрагменты PDF оборудования с номером страницы и ссылкой."""
        return [
            {
                **row,
                "url": f"{origin}/api/plant-document?id={row['source_id']}#page={row['page']}",
            }
            for row in docs.search(query)
        ]

    register(server, account, store, docs, catalog, origin)
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument(
        "--issuer", default="http://localhost:8080/realms/engineer-helper"
    )
    parser.add_argument("--resource", default="http://127.0.0.1:8766/mcp")
    parser.add_argument("--app-origin", default="http://127.0.0.1:8765")
    parser.add_argument("--work-dir", type=Path, default=Path(".local/works"))
    parser.add_argument(
        "--plant-pdf", type=Path, action="append", required=True
    )
    parser.add_argument("--machine-catalog", type=Path)
    parser.add_argument("--tool-inventory", type=Path)
    args = parser.parse_args()
    for url in (args.issuer, args.resource, args.app_origin):
        checked_url(url)
    store = WorkStore(args.work_dir)
    docs = PlantDocuments(args.work_dir / "mcp-index.sqlite3", args.plant_pdf)
    build(
        store,
        docs,
        Catalog.from_paths(args.machine_catalog, args.tool_inventory),
        args.app_origin,
        args.issuer,
        args.resource,
        Verifier(args.issuer, args.resource),
        args.port,
    ).run(transport="streamable-http")


if __name__ == "__main__":
    main()
