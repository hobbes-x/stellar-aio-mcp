import httpx
import pytest

from stellar_aio.client import StellarError

from .conftest import INST, TEST_KEY, fail, ok


async def test_read_returns_data_and_sends_the_key_as_bearer(api, stellar):
    route = api.get("/instances").mock(return_value=ok([{"id": INST}]))
    assert await stellar.instances() == [{"id": INST}]
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer " + TEST_KEY
    assert "Idempotency-Key" not in request.headers


async def test_requests_name_the_client_and_its_version(api, stellar):
    from importlib.metadata import version

    route = api.get("/instances").mock(return_value=ok([]))
    await stellar.instances()
    assert route.calls.last.request.headers["User-Agent"] == "stellar-aio-mcp/" + version("stellar-aio-mcp")


async def test_task_groups_unwraps_the_groups_list(api, stellar):
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [{"id": "g1"}]}))
    assert await stellar.task_groups(INST) == [{"id": "g1"}]


async def test_empty_query_values_are_left_out(api, stellar):
    route = api.get(f"/instances/{INST}/orders").mock(return_value=ok({"orders": []}))
    await stellar.orders(INST, limit=5, since=None)
    assert dict(route.calls.last.request.url.params) == {"limit": "5"}


async def test_rate_limit_waits_for_retry_after_then_succeeds(api, stellar, no_sleep):
    route = api.get("/instances").mock(side_effect=[fail(429, "rate_limited", headers={"Retry-After": "3"}), ok([])])
    assert await stellar.instances() == []
    assert route.call_count == 2
    assert no_sleep == [3.0]


async def test_rate_limit_longer_than_the_cap_is_raised_not_slept(api, stellar, no_sleep):
    api.get("/instances").mock(return_value=fail(429, "rate_limited", headers={"Retry-After": "55"}))
    with pytest.raises(StellarError) as caught:
        await stellar.instances()
    assert caught.value.code == "rate_limited" and caught.value.retry_after == 55.0
    assert no_sleep == []


async def test_a_write_carries_one_idempotency_key_across_its_retries(api, stellar):
    route = api.post(f"/instances/{INST}/task-groups/g1/start").mock(
        side_effect=[fail(503, "unavailable"), ok({"ok": True})]
    )
    assert await stellar.run_group(INST, "g1", "start") == {"ok": True}
    keys = [call.request.headers["Idempotency-Key"] for call in route.calls]
    assert len(keys) == 2 and keys[0] == keys[1] and 8 <= len(keys[0]) <= 128


async def test_two_separate_writes_get_different_idempotency_keys(api, stellar):
    route = api.post(f"/instances/{INST}/task-groups/g1/start").mock(return_value=ok({"ok": True}))
    await stellar.run_group(INST, "g1", "start")
    await stellar.run_group(INST, "g1", "start")
    first, second = (call.request.headers["Idempotency-Key"] for call in route.calls)
    assert first != second


async def test_a_write_is_not_repeated_after_instance_timeout(api, stellar):
    route = api.post(f"/instances/{INST}/task-groups/g1/start").mock(return_value=fail(504, "instance_timeout"))
    with pytest.raises(StellarError) as caught:
        await stellar.run_group(INST, "g1", "start")
    assert route.call_count == 1
    assert "read the current state" in caught.value.hint


async def test_a_read_is_tried_once_more_after_instance_timeout(api, stellar):
    route = api.get(f"/instances/{INST}/task-groups").mock(side_effect=[fail(504, "instance_timeout"), ok({"groups": []})])
    assert await stellar.task_groups(INST) == []
    assert route.call_count == 2


async def test_instance_rejected_is_raised_with_the_apps_reason(api, stellar):
    api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=fail(422, "instance_rejected", "Product is required"))
    with pytest.raises(StellarError) as caught:
        await stellar.create_tasks(INST, "g1", {"mode": "normal"})
    assert caught.value.code == "instance_rejected" and caught.value.message == "Product is required"
    assert caught.value.status == 422


async def test_start_with_no_options_sends_no_body_and_with_options_sends_them(api, stellar):
    route = api.post(f"/instances/{INST}/task-groups/g1/start").mock(return_value=ok({"ok": True}))
    await stellar.run_group(INST, "g1", "start")
    assert route.calls.last.request.content == b""
    await stellar.run_group(INST, "g1", "start", task_ids=["t1"], stagger_batch_size=10, stagger_delay_ms=2500)
    assert route.calls.last.request.content == b'{"taskIds":["t1"],"staggerBatchSize":10,"staggerDelayMs":2500}'


async def test_unknown_action_is_refused_before_any_request(api, stellar):
    with pytest.raises(ValueError):
        await stellar.run_group(INST, "g1", "explode")
    assert not api.calls


async def test_network_failure_names_only_the_error_type(api, stellar):
    api.get("/instances").mock(side_effect=httpx.ConnectError("boom https://api.stellaraio.com/v1/instances"))
    with pytest.raises(StellarError) as caught:
        await stellar.instances()
    assert caught.value.code == "network"
    assert str(caught.value) == "network: ConnectError"


async def test_a_write_is_not_repeated_after_a_network_failure(api, stellar):
    route = api.post(f"/instances/{INST}/task-groups/g1/start").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(StellarError):
        await stellar.run_group(INST, "g1", "start")
    assert route.call_count == 1


async def test_the_key_is_in_no_error_and_no_repr(api, stellar):
    api.get("/instances").mock(return_value=fail(401, "unauthorized", "Invalid API key"))
    with pytest.raises(StellarError) as caught:
        await stellar.instances()
    for text in (str(caught.value), repr(caught.value), repr(stellar), str(caught.value.as_dict())):
        assert TEST_KEY not in text


async def test_an_error_without_json_still_gives_a_code(api, stellar):
    api.get("/instances").mock(return_value=httpx.Response(502, text="Bad Gateway"))
    with pytest.raises(StellarError) as caught:
        await stellar.instances()
    assert caught.value.code == "http_502"


async def test_all_task_ids_follows_the_cursor(api, stellar):
    route = api.get(f"/instances/{INST}/task-groups/g1/tasks").mock(side_effect=[
        ok({"tasks": [{"id": "a"}, {"id": "b"}], "nextCursor": "c2"}),
        ok({"tasks": [{"id": "c"}], "nextCursor": None}),
    ])
    assert await stellar.all_task_ids(INST, "g1") == ["a", "b", "c"]
    assert route.calls.last.request.url.params["cursor"] == "c2"


# ---- event stream -----------------------------------------------------------------------------
STREAM = (b"event: ready\ndata: {}\n\n"
          b": ping\n\n"
          b"event: checkout\ndata: {\"id\":\"o1\",\"site\":\"Argos\",\"price\":479.99}\n\n"
          b"event: decline\ndata:{\"taskId\":\"t1\",\n"
          b"data: \"message\":\"Card declined\"}\n\n"
          b"event: end\ndata: {\"code\":\"instance_offline\",\"message\":\"bye\"}\n\n")


async def test_events_are_read_from_the_stream_until_it_closes(api, stellar):
    route = api.get(f"/instances/{INST}/events").mock(return_value=httpx.Response(
        200, content=STREAM, headers={"Content-Type": "text/event-stream"}))
    seen = [item async for item in stellar.events(INST)]
    assert seen == [("ready", {}),
                    ("checkout", {"id": "o1", "site": "Argos", "price": 479.99}),
                    ("decline", {"taskId": "t1", "message": "Card declined"}),
                    ("end", {"code": "instance_offline", "message": "bye"})]
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer " + TEST_KEY
    assert request.headers["Accept"] == "text/event-stream"


async def test_a_stream_that_cannot_be_opened_raises_the_api_error(api, stellar):
    api.get(f"/instances/{INST}/events").mock(return_value=fail(403, "missing_scope", "orders"))
    with pytest.raises(StellarError) as caught:
        [item async for item in stellar.events(INST)]
    assert caught.value.code == "missing_scope"


async def test_a_broken_stream_raises_without_the_key_or_url(api, stellar):
    api.get(f"/instances/{INST}/events").mock(side_effect=httpx.ReadTimeout("quiet " + TEST_KEY))
    with pytest.raises(StellarError) as caught:
        [item async for item in stellar.events(INST)]
    assert caught.value.code == "network" and TEST_KEY not in str(caught.value) and "ReadTimeout" in str(caught.value)


async def test_event_data_that_is_not_json_is_kept_as_text(api, stellar):
    api.get(f"/instances/{INST}/events").mock(return_value=httpx.Response(200, content=b"event: odd\ndata: hello\n\n"))
    assert [item async for item in stellar.events(INST)] == [("odd", {"raw": "hello"})]
