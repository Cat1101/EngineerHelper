"""Exercise the actual HTTP MCP client alongside the authenticated web API."""

import asyncio
import json
import socket
import time
import unittest
from contextlib import asynccontextmanager
from importlib.util import find_spec
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import test_work
from engineer_helper.plant_catalog import Catalog, tap_record


@unittest.skipUnless(find_spec("mcp"), "Установите extra mcp")
class CoworkTest(unittest.TestCase):
    def test_access_token_contract(self):
        from unittest.mock import Mock

        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        from engineer_helper.mcp_server import Verifier

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        verifier = Verifier(test_work.ISSUER, "https://mcp.example/mcp")
        verifier.keys = Mock()
        verifier.keys.get_signing_key_from_jwt.return_value.key = (
            key.public_key()
        )
        claims = {
            "iss": test_work.ISSUER,
            "aud": verifier.audience,
            "sub": "engineer",
            "azp": "gigacowork",
            "typ": "Bearer",
            "iat": int(time.time()),
            "exp": int(time.time()) + 120,
            "engineer_helper_roles": ["engineer"],
        }

        def verify(changes):
            token = jwt.encode({**claims, **changes}, key, algorithm="RS256")
            return asyncio.run(verifier.verify_token(token))

        self.assertIsNotNone(verify({}))
        for invalid in [
            {"aud": "web"},
            {"iss": "other"},
            {"exp": 0},
            {"typ": "ID"},
            {"engineer_helper_roles": []},
            {"azp": "other"},
        ]:
            with self.subTest(invalid=invalid):
                self.assertIsNone(verify(invalid))

    def test_individual_connector_and_web_confirmation(self):
        import uvicorn
        from engineer_helper.mcp_server import build
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        from mcp.server.auth.provider import AccessToken

        web = test_work.WorkApiTest()
        self.addCleanup(web.doCleanups)
        web.setUp()
        work = web.created(
            web.engineer, draft=test_work.snapshot("2 отв. M8-6Н")
        )
        users = {a.sub: a for a in (web.engineer, web.senior, web.other)}

        class Fixture:
            async def verify_token(self, token):
                if token in users:
                    a = users[token]
                    return AccessToken(
                        token=token,
                        client_id="test",
                        resource=url,
                        scopes=[],
                        claims={
                            "iss": a.issuer,
                            "sub": a.sub,
                            "engineer_helper_roles": list(a.roles),
                        },
                    )

        machine = {
            "model": "Training",
            "inventory_number": "demo-1",
            "shop": "Demo",
            "operations": ["drilling"],
            "source": {"document": "test.pdf", "page": 5},
            "id": "m",
        }
        tap = tap_record(
            "Метчик M8 6Н, шт",
            4,
            {
                "file_id": "xlsx",
                "row": 4,
                "sheet": "Sheet",
                "date": "2026-01-01",
            },
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}/mcp"
        server = build(
            web.server.works,
            SimpleNamespace(paths={"pdf": Path("test.pdf")}),
            Catalog((machine,), (tap,)),
            web.origin,
            test_work.ISSUER,
            url,
            Fixture(),
            port,
        )
        http = uvicorn.Server(
            uvicorn.Config(server.streamable_http_app(), log_level="error")
        )
        thread = Thread(
            target=http.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        self.addCleanup(sock.close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(setattr, http, "should_exit", True)
        for _ in range(100):
            if http.started:
                break
            time.sleep(0.02)

        @asynccontextmanager
        async def connect(actor):
            async with (
                streamablehttp_client(
                    url, headers={"Authorization": "Bearer " + actor.sub}
                ) as (r, w, _),
                ClientSession(r, w) as c,
            ):
                await c.initialize()
                yield c

        async def run():
            async with (
                connect(web.engineer) as eng,
                connect(web.senior) as senior,
                connect(web.other) as other,
            ):

                async def call(client, name, **args):
                    result = await client.call_tool(name, args)
                    self.assertFalse(result.isError, result.content)
                    return [json.loads(i.text) for i in result.content]

                self.assertIn(
                    "find_resources",
                    [t.name for t in (await eng.list_tools()).tools],
                )
                self.assertEqual(
                    await call(other, "find_works", title="Корпус"), []
                )
                w = (await call(eng, "find_works", title="Корпус"))[0]
                args = {"work_id": w["id"], "version": w["version"]}
                self.assertTrue(
                    (await other.call_tool("read_callouts", args)).isError
                )
                self.assertEqual(
                    (await call(eng, "read_callouts", **args))[0][
                        "dimensions"
                    ][0]["region"],
                    "d1",
                )
                self.assertTrue(
                    (await call(eng, "readiness", **args))[0]["findings"]
                )
                res = (await call(eng, "find_resources", **args, region="d1"))[
                    0
                ]
                asset = res["machines"][0]["asset"]
                self.assertEqual(res["tools"][0]["source"]["row"], 4)
                self.assertEqual(
                    (await call(senior, "affected_works", asset=asset))[0][
                        "selected"
                    ],
                    [],
                )
                write = {
                    "work_id": work["id"],
                    "region": "d1",
                    "revision": 1,
                    "request_id": "req",
                    "asset": asset,
                    "proposal": "Проверить глубину.",
                }
                saved = await call(eng, "save_operation", **write)
                self.assertEqual(
                    await call(eng, "save_operation", **write), saved
                )
                self.assertTrue(
                    (
                        await eng.call_tool(
                            "save_operation", {**write, "request_id": "stale"}
                        )
                    ).isError
                )
                change = {
                    "asset": asset,
                    "revision": 0,
                    "field": "availability",
                    "value": "repair",
                    "source": "Demo ticket",
                    "basis": "Учебный ремонт",
                    "request_id": "repair",
                }
                self.assertTrue(
                    (await eng.call_tool("prepare_change", change)).isError
                )
                prepared = (await call(senior, "prepare_change", **change))[0]
                duplicate = (await call(senior, "prepare_change", **change))[0]
                self.assertEqual(prepared["id"], duplicate["id"])
                conflicting = (
                    await call(
                        senior,
                        "prepare_change",
                        **{
                            **change,
                            "field": "characteristic",
                            "value": "Диаметр 20 мм",
                            "request_id": "passport",
                        },
                    )
                )[0]
                path = "/api/work/catalog/" + prepared["id"]
                self.assertEqual(
                    web.request(web.engineer, "POST", path).status_code, 403
                )
                for _ in range(2):
                    self.assertEqual(
                        web.request(web.senior, "POST", path).status_code, 200
                    )
                self.assertEqual(
                    web.request(
                        web.senior,
                        "POST",
                        "/api/work/catalog/" + conflicting["id"],
                    ).status_code,
                    409,
                )
                fresh = (
                    await call(
                        senior,
                        "prepare_change",
                        **{
                            **change,
                            "field": "characteristic",
                            "revision": 1,
                            "value": "Диаметр 20 мм",
                            "request_id": "passport-updated",
                        },
                    )
                )[0]
                self.assertEqual(
                    web.request(
                        web.senior, "POST", "/api/work/catalog/" + fresh["id"]
                    ).status_code,
                    200,
                )
                after = (
                    await call(
                        eng,
                        "find_resources",
                        work_id=w["id"],
                        version=2,
                        region="d1",
                    )
                )[0]
                self.assertEqual(
                    after["machines"][0]["availability"], "repair"
                )
                self.assertEqual(after["saved"]["proposal"], write["proposal"])
                self.assertEqual(
                    after["machines"][0]["characteristic"], "Диаметр 20 мм"
                )
                self.assertEqual(
                    (await call(senior, "affected_works", asset=asset))[0][
                        "selected"
                    ][0]["id"],
                    w["id"],
                )

                store = web.server.works
                snapshot = store.get(web.engineer, w["id"])["snapshot"]
                manual = snapshot["card"]["dimensions"][0].copy()
                manual["region"] = ""
                snapshot["card"]["dimensions"].append(manual)
                snapshot["review_state"]["note"] = "Проверены источники."
                response = web.change(
                    web.engineer, w, "save", snapshot=snapshot, revision=2
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("d1", response.json()["cowork_operations"])
                self.assertIn(
                    "d1", store.get(web.engineer, w["id"])["cowork_operations"]
                )
                snapshot["card"]["dimensions"][0]["raw"] = "M10"
                response = web.change(
                    web.engineer, w, "save", snapshot=snapshot, revision=3
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn("d1", response.json()["cowork_operations"])
                self.assertEqual(
                    (await call(senior, "affected_works", asset=asset))[0][
                        "selected"
                    ],
                    [],
                )
                self.assertIn(
                    "d1",
                    store.get(web.engineer, w["id"], 2)["cowork_operations"],
                )
                snapshot["card"]["dimensions"][0]["raw"] = "2 отв. M8-6Н"
                store.change(
                    web.engineer,
                    w["id"],
                    "save",
                    {"snapshot": snapshot, "revision": 4},
                )
                self.assertNotIn(
                    "d1", store.get(web.engineer, w["id"])["cowork_operations"]
                )

        asyncio.run(run())
