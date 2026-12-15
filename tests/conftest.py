import httpx
import pytest
import respx

from stellar_aio.client import BASE_URL, StellarClient
from stellar_aio_mcp import server

TEST_KEY = "test-key-0123456789abcdef-never-a-real-one"
INST = "inst-one"


def ok(data, status=200):
    return httpx.Response(status, json={"data": data})


def fail(status, code, message="", headers=None):
    return httpx.Response(status, json={"error": {"code": code, "message": message}}, headers=headers or {})


def instance(ident=INST, api=True, **extra):
    return {"id": ident, "license": "S-••••-1", "online": True, "apiEnabled": api, "appVersion": "4.0.0",
            "engineVersion": "9.0.0", "platform": "win32", "runningTasks": 0, "runningGroups": 0,
            "connectedAt": 1790000000000, "updateAvailable": False, **extra}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Retries wait; tests should not."""
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr("stellar_aio.client.asyncio.sleep", fake_sleep)
    return waits


@pytest.fixture
def api():
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def stellar(api):
    client = StellarClient(TEST_KEY)
    yield client
    await client.aclose()


@pytest.fixture
async def tools(api, monkeypatch):
    """The MCP server module wired to the mocked API, with one online instance by default."""
    client = StellarClient(TEST_KEY)
    monkeypatch.setattr(server, "_client", client)
    monkeypatch.setattr(server, "_instances_cache", None)
    monkeypatch.setattr(server, "_schema_cache", {})
    monkeypatch.setattr(server, "_refs_cache", {})
    monkeypatch.setattr(server, "_shape_sites_cache", {})
    monkeypatch.setattr(server, "_harvester_seen", {})
    monkeypatch.setattr(server, "_harvester_spent", [])
    monkeypatch.setattr(server, "_key", None)
    monkeypatch.delenv("STELLAR_INSTANCES", raising=False)
    monkeypatch.setenv("STELLAR_TIMEZONE", "America/New_York")
    api.get("/instances").mock(return_value=ok([instance()]))
    yield server
    await client.aclose()
