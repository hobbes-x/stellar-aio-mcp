"""Async client for the Stellar AIO Public API (https://api.stellaraio.com/v1).

The API relays every request to a running desktop app ("instance"), so calls can fail
because the app is closed, went away or was slow. This client:

- never puts the API key in an exception, a log line or a repr;
- sends an ``Idempotency-Key`` with every write, so a retry cannot run a change twice;
- waits and retries on ``rate_limited`` (the request was not run) and ``unavailable``;
- does NOT retry a write after ``instance_timeout``: the write may have gone through, and the
  caller has to read the current state first.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from importlib.metadata import PackageNotFoundError, version
from typing import Any, AsyncIterator, Callable

import httpx

BASE_URL = "https://api.stellaraio.com/v1"
try:
    USER_AGENT = f"stellar-aio-mcp/{version('stellar-aio-mcp')}"
except PackageNotFoundError:  # run from a copy that was never installed
    USER_AGENT = "stellar-aio-mcp"
WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}

# What to tell the caller for each error code the API documents.
HINTS = {
    "unauthorized": "The API key is missing, malformed or was removed in the Stellar app.",
    "missing_scope": "The API key lacks the scope this call needs. Create a key with that scope in the app.",
    "api_disabled": "Allow Public API is switched off on that instance (Settings, Account, Public API).",
    "not_found": "No such online instance, group, task or site. A closed app is not listed.",
    "instance_offline": "The app went offline during the request.",
    "instance_timeout": "The app did not answer in time. A write may still have gone through: "
                        "read the current state before trying again.",
    "instance_failed": "The app could not complete the request.",
    "instance_rejected": "The app refused the change; the message is its reason.",
    "request_in_progress": "The same request is still running.",
    "rate_limited": "Too many requests for this key (300 reads, 60 writes a minute).",
    "unavailable": "Too many requests in flight at Stellar. Try again shortly.",
    "bad_request": "A parameter or the body is wrong; the message names the field.",
}


class StellarError(Exception):
    """An error answer from the API, or a network failure (``code == "network"``)."""

    def __init__(self, code: str, message: str, status: int | None = None, retry_after: float | None = None):
        self.code = code
        self.message = message
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"{code}: {message}")

    @property
    def hint(self) -> str:
        return HINTS.get(self.code, "")

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.status is not None:
            out["status"] = self.status
        if self.hint:
            out["hint"] = self.hint
        return out


class StellarClient:
    """One client per API key. ``api_key`` may be a string or a function that returns it."""

    def __init__(
        self,
        api_key: str | Callable[[], str],
        *,
        base_url: str = BASE_URL,
        timeout: float = 60.0,
        max_wait: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._key = api_key
        self._max_wait = max_wait
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def __repr__(self) -> str:  # never show the key
        return "StellarClient(<key hidden>)"

    async def aclose(self) -> None:
        await self._http.aclose()

    def _auth(self) -> dict[str, str]:
        key = self._key() if callable(self._key) else self._key
        return {"Authorization": "Bearer " + key}

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        idempotency_key: str | None = None,
    ) -> Any:
        """Send one request and return what is under ``data``. Raises :class:`StellarError`."""
        method = method.upper()
        write = method in WRITE_METHODS
        headers: dict[str, str] = {}
        if write:
            headers["Idempotency-Key"] = idempotency_key or uuid.uuid4().hex
        if params:
            params = {k: v for k, v in params.items() if v is not None}
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await self._http.request(
                    method, path, params=params or None, json=body, headers={**headers, **self._auth()}
                )
            except httpx.HTTPError as exc:
                # The message of an httpx error can hold the URL, never the headers; keep only its type.
                if attempts < 2 and not write:
                    await asyncio.sleep(0.5)
                    continue
                raise StellarError("network", type(exc).__name__) from None
            if response.status_code < 400:
                return _data(response)
            error = _error(response)
            retry = False
            wait = 1.0
            if error.code == "rate_limited" and attempts <= 2:
                wait = error.retry_after if error.retry_after is not None else 2.0
                retry = wait <= self._max_wait
            elif error.code in ("unavailable", "request_in_progress") and attempts <= 3:
                wait, retry = 1.0 * attempts, True
            elif error.code == "instance_timeout" and not write and attempts < 2:
                retry = True
            if not retry:
                raise error
            await asyncio.sleep(wait)

    # ---- instances -------------------------------------------------------------------------
    async def instances(self) -> list[dict[str, Any]]:
        return await self.request("GET", "/instances")

    # ---- task groups and tasks -------------------------------------------------------------
    async def task_groups(self, instance: str) -> list[dict[str, Any]]:
        data = await self.request("GET", f"/instances/{instance}/task-groups")
        return data.get("groups", []) if isinstance(data, dict) else data

    async def create_task_group(self, instance: str, name: str, site: str, **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/task-groups", body={"name": name, "site": site}, **kw)

    async def rename_task_group(self, instance: str, group: str, name: str, **kw: Any) -> dict[str, Any]:
        return await self.request("PATCH", f"/instances/{instance}/task-groups/{group}", body={"name": name}, **kw)

    async def delete_task_group(self, instance: str, group: str, **kw: Any) -> dict[str, Any]:
        return await self.request("DELETE", f"/instances/{instance}/task-groups/{group}", **kw)

    async def tasks(self, instance: str, group: str, *, q: str | None = None, limit: int | None = None,
                    cursor: str | None = None) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/task-groups/{group}/tasks",
                                  params={"q": q, "limit": limit, "cursor": cursor})

    async def all_task_ids(self, instance: str, group: str) -> list[str]:
        ids: list[str] = []
        cursor = None
        while True:
            page = await self.tasks(instance, group, limit=500, cursor=cursor)
            ids += [t["id"] for t in page.get("tasks", [])]
            cursor = page.get("nextCursor")
            if not cursor:
                return ids

    async def task(self, instance: str, task: str) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/tasks/{task}")

    async def create_tasks(self, instance: str, group: str, body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/task-groups/{group}/tasks", body=body, **kw)

    async def edit_task(self, instance: str, task: str, patch: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return await self.request("PATCH", f"/instances/{instance}/tasks/{task}", body=patch, **kw)

    async def bulk_edit(self, instance: str, task_ids: list[str], patch: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/tasks/bulk-edit",
                                  body={"taskIds": task_ids, "patch": patch}, **kw)

    async def bulk_delete(self, instance: str, group: str, task_ids: list[str], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/task-groups/{group}/tasks/bulk-delete",
                                  body={"taskIds": task_ids}, **kw)

    # ---- run -------------------------------------------------------------------------------
    async def run_group(self, instance: str, group: str, action: str, *, task_ids: list[str] | None = None,
                        stagger_batch_size: int | None = None, stagger_delay_ms: int | None = None,
                        **kw: Any) -> dict[str, Any]:
        """``action`` is start, stop or restart. With no ``task_ids`` the whole group is meant."""
        _check_action(action)
        body = {k: v for k, v in {"taskIds": task_ids, "staggerBatchSize": stagger_batch_size,
                                  "staggerDelayMs": stagger_delay_ms}.items() if v is not None}
        return await self.request("POST", f"/instances/{instance}/task-groups/{group}/{action}", body=body or None, **kw)

    async def run_task(self, instance: str, task: str, action: str, **kw: Any) -> dict[str, Any]:
        _check_action(action)
        return await self.request("POST", f"/instances/{instance}/tasks/{task}/{action}", **kw)

    # ---- statuses and logs -----------------------------------------------------------------
    async def statuses(self, instance: str, group: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/task-groups/{group}/statuses")

    async def task_log(self, instance: str, task: str, *, limit: int | None = None,
                       before: int | None = None) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/tasks/{task}/logs",
                                  params={"limit": limit, "before": before})

    async def group_log_summary(self, instance: str, group: str, *, since: int | None = None,
                                until: int | None = None, top_n: int | None = None) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/task-groups/{group}/logs",
                                  params={"since": since, "until": until, "topN": top_n})

    # ---- schema, proxies, profiles, accounts -----------------------------------------------
    async def sites(self, instance: str) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/schema")

    async def site_schema(self, instance: str, site: str) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/schema/{site}")

    async def proxy_groups(self, instance: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/proxy-groups")

    async def profile_groups(self, instance: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/profile-groups")

    async def account_groups(self, instance: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/account-groups")

    async def clear_cookies(self, instance: str, account_ids: list[str], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/accounts/clear-cookies",
                                  body={"accountIds": account_ids}, **kw)

    async def clear_group_cookies(self, instance: str, group: str, **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/account-groups/{group}/clear-cookies", **kw)

    # ---- checkouts and declines ------------------------------------------------------------
    async def orders(self, instance: str, *, limit: int | None = None, cursor: str | None = None,
                     before: int | None = None, since: int | None = None) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/orders",
                                  params={"limit": limit, "cursor": cursor, "before": before, "since": since})

    async def orders_summary(self, instance: str) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/orders/summary")

    async def declines(self, instance: str, *, limit: int | None = None, cursor: str | None = None,
                       before: int | None = None, since: int | None = None) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/declines",
                                  params={"limit": limit, "cursor": cursor, "before": before, "since": since})

    async def events(self, instance: str, *, quiet_seconds: float = 90.0) -> AsyncIterator[tuple[str, Any]]:
        """Yield ``(event, data)`` from an instance's event stream until the stream closes.

        Events are ``ready``, ``checkout``, ``decline``, ``threeds``, ``stock`` and ``end``. Nothing
        is replayed after a dropped connection: read what was missed from :meth:`orders` and
        :meth:`declines` with ``since``. Stellar sends a keep-alive every 20 seconds; a stream
        that stays silent for ``quiet_seconds`` counts as broken. Raises :class:`StellarError`
        when the stream cannot be opened or breaks. A key can hold 5 streams open at a time.
        """
        try:
            async with self._http.stream(
                "GET", f"/instances/{instance}/events",
                headers={**self._auth(), "Accept": "text/event-stream"},
                timeout=httpx.Timeout(15.0, read=quiet_seconds),
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise _error(response)
                event, data = "message", []
                async for line in response.aiter_lines():
                    if not line:                      # a blank line ends one event
                        if data:
                            yield event, _event_data("\n".join(data))
                        event, data = "message", []
                    elif line.startswith(":"):        # keep-alive
                        continue
                    elif line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].removeprefix(" "))
        except httpx.HTTPError as exc:
            raise StellarError("network", type(exc).__name__) from None

    # ---- tags ------------------------------------------------------------------------------
    async def tag_groups(self, instance: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/tag-groups")

    async def create_tag_group(self, instance: str, name: str, site: str | None = None, **kw: Any) -> dict[str, Any]:
        body = {"name": name} | ({"site": site} if site else {})
        return await self.request("POST", f"/instances/{instance}/tag-groups", body=body, **kw)

    async def tag_products(self, instance: str, group: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/tag-groups/{group}/products")

    async def add_tag_products(self, instance: str, group: str, products: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/tag-groups/{group}/products",
                                  body={"products": products}, **kw)

    async def replace_tag_products(self, instance: str, group: str, products: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/tag-groups/{group}/products/replace",
                                  body={"products": products}, **kw)

    async def delete_tag_products(self, instance: str, group: str, product_ids: list[str], **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/tag-groups/{group}/products/delete",
                                  body={"productIds": product_ids}, **kw)

    # ---- backups and updates ---------------------------------------------------------------
    async def backups(self, instance: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/instances/{instance}/backups")

    async def create_backup(self, instance: str, **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/backups", **kw)

    async def update_status(self, instance: str) -> dict[str, Any]:
        return await self.request("GET", f"/instances/{instance}/update")

    async def install_update(self, instance: str, force: bool = False, **kw: Any) -> dict[str, Any]:
        return await self.request("POST", f"/instances/{instance}/update", body={"force": True} if force else None, **kw)


def _check_action(action: str) -> None:
    if action not in ("start", "stop", "restart"):
        raise ValueError("action must be start, stop or restart")


def _event_data(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return {"raw": text}


def _data(response: httpx.Response) -> Any:
    try:
        payload = response.json()
    except ValueError:
        raise StellarError("bad_response", "the API answered without JSON", response.status_code) from None
    return payload.get("data") if isinstance(payload, dict) and "data" in payload else payload


def _error(response: httpx.Response) -> StellarError:
    code, message = f"http_{response.status_code}", ""
    try:
        err = response.json().get("error") or {}
        code = str(err.get("code") or code)
        message = str(err.get("message") or "")
    except (ValueError, AttributeError):
        pass
    retry_after: float | None = None
    try:
        retry_after = float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        pass
    return StellarError(code, message, response.status_code, retry_after)
