"""Параллельное чтение индекса и оригинала из 30 разных сессий на временной установке."""
import asyncio

import httpx
import pytest

from test_ui_browser import live

ROOT = "/api/knowledge"
WORK = ROOT + "/work"


@pytest.mark.integration
def test_thirty_parallel_briefings(live):
    async def run():
        async def auth(client, login):
            result = await client.post("/login", data={"login": login, "password": "password-123"})
            assert result.status_code == 303
            cookie = "; ".join(f"{key}={value}" for key, value in result.cookies.items())
            headers = {"Cookie": cookie}
            headers["x-studio-csrf"] = (await client.get("/api/me", headers=headers)).json()["csrf"]
            return headers

        async with httpx.AsyncClient(base_url=live.url, timeout=20, trust_env=False) as client:
            owner = await auth(client, "owner")
            prefix = "/api/admin/knowledge/bases"
            kb = (await client.post(prefix, headers=owner, json={"name": "Plans"})).json()["id"]
            original = b"Minutes 2026-03-01\nCedar bridge inspection"
            upload = await client.post(prefix + "/" + kb + "/documents", headers=owner | {
                "x-studio-name": "minutes.txt", "content-type": "text/plain"}, content=original)
            assert upload.status_code == 201
            url = ROOT + "/documents/" + upload.json()["id"] + "/original"
            requests = []
            for n in range(30):
                login = f"work-user-{n}"
                live.add_user(login)
                headers = await auth(client, login)
                item = await client.post(WORK + "/items", headers=headers,
                                         json={"note": {"kind": "meeting", "title": "Cedar"}})
                assert item.status_code == 201
                requests.append((headers, WORK + "/items/" + item.json()["id"] + "/brief"))

            async def read(headers, path):
                reply = await client.post(path, headers=headers, json={"bases": [kb]})
                assert reply.status_code == 200, reply.text
                assert "inspection" in reply.json()["sources"]["matches"][0]["text"]
                assert (await client.get(url, headers=headers)).content == original
            await asyncio.gather(*(read(*request) for request in requests))

    asyncio.run(run())
