import json
import subprocess

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from stellar_aio_mcp import server

from .conftest import INST, TEST_KEY, fail, instance, ok

GROUPS = {"groups": [
    {"id": "g1", "name": "Target restocks", "site": "target", "taskCount": 40, "created": 1, "isFavorite": False,
     "webhooks": {"success": "https://discord.com/api/webhooks/1/secret-token"}},
    {"id": "g2", "name": "Walmart", "site": "walmart", "taskCount": 3, "webhooks": None},
]}
TAGS = [{"id": "tg1", "name": "Restock SKUs", "site": "target", "productCount": 2}]

PROFILES = [{"id": "pg", "name": "Main cards", "profiles": [{"id": "p1", "name": "Anna 1"}, {"id": "p2", "name": "Anna 2"}, {"id": "p3", "name": "Ben"}]},
            {"id": "pg2", "name": "Spare", "profiles": [{"id": "p9", "name": "Anna spare", "card": "never passed on"}]}]
PROXIES = [{"id": "px1", "name": "Resi A"}, {"id": "px2", "name": "ISP B"}]
ACCOUNTS = [{"id": "ag1", "name": "Target main", "site": "target", "accounts": [
                {"id": "a1", "name": "anna", "email": "anna@example.invalid", "ready": True, "status": "Ready", "hasCookies": True, "password": "never passed on"},
                {"id": "a2", "name": "ben", "email": "ben@example.invalid", "ready": False, "status": "Locked", "hasCookies": False}]},
            {"id": "ag2", "name": "Walmart", "site": "walmart", "accounts": [
                {"id": "w1", "name": "cara", "email": "cara@example.invalid", "ready": True, "status": "Ready", "hasCookies": False}]}]
ACCOUNT_SCHEMA = {"site": "target", "modes": {"shipping": {"taskParams": [
    {"name": "sku", "type": "input", "required": True}, {"name": "accountId", "type": "account"}]}}}


def references(api, schema=None):
    """The lists a task's profile, account and proxy groups are checked against."""
    groups(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok(schema or ACCOUNT_SCHEMA))
    return (api.get(f"/instances/{INST}/profile-groups").mock(return_value=ok(PROFILES)),
            api.get(f"/instances/{INST}/account-groups").mock(return_value=ok(ACCOUNTS)),
            api.get(f"/instances/{INST}/proxy-groups").mock(return_value=ok(PROXIES)),
            api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201)))


DESTRUCTIVE = {"delete_task_group", "delete_tasks", "replace_tag_products", "delete_tag_products",
               "clear_account_cookies", "install_update"}
WRITES = {"create_task_group", "rename_task_group", "create_tasks", "edit_tasks", "start_tasks", "stop_tasks",
          "restart_tasks", "create_tag_group", "add_tag_products", "create_backup"}


def groups(api):
    return api.get(f"/instances/{INST}/task-groups").mock(return_value=ok(GROUPS))


# ---- the tool list ---------------------------------------------------------------------------
async def test_every_tool_is_marked_read_only_write_or_destructive():
    listed = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert DESTRUCTIVE <= set(listed) and WRITES <= set(listed)
    for name, tool in listed.items():
        hints = tool.annotations
        if name in DESTRUCTIVE:
            assert hints.destructive_hint and not hints.read_only_hint, name
            assert "confirm" in tool.input_schema["properties"], name
        elif name in WRITES:
            assert not hints.read_only_hint and not hints.destructive_hint, name
        else:
            assert hints.read_only_hint, f"{name} is neither listed as a write nor read-only"
        assert tool.description, name


async def test_no_tool_takes_the_key_as_an_argument():
    for tool in await server.mcp.list_tools():
        assert not {"key", "api_key", "token"} & set(tool.input_schema["properties"]), tool.name


# ---- choosing the instance -------------------------------------------------------------------
async def test_the_only_online_instance_is_used_when_none_is_named(tools, api):
    groups(api)
    result = await tools.list_task_groups()
    assert result["instance"] == INST and result["count"] == 2


async def test_two_online_instances_need_a_name(tools, api, monkeypatch):
    api.get("/instances").mock(return_value=ok([instance("a"), instance("b")]))
    monkeypatch.setenv("STELLAR_INSTANCES", "office=a, server=b")
    with pytest.raises(ToolError, match="office, server"):
        await tools.list_task_groups()


async def test_an_instance_can_be_named_by_alias_or_id(tools, api, monkeypatch):
    api.get("/instances").mock(return_value=ok([instance("a"), instance("b")]))
    monkeypatch.setenv("STELLAR_INSTANCES", "office=a,server=b")
    route = api.get("/instances/b/task-groups").mock(return_value=ok(GROUPS))
    assert (await tools.list_task_groups(instance="SERVER"))["instance"] == "b"
    assert (await tools.list_task_groups(instance="b"))["instance"] == "b"
    assert route.call_count == 2


async def test_an_offline_instance_is_reported_without_calling_it(tools, api, monkeypatch):
    monkeypatch.setenv("STELLAR_INSTANCES", "server=gone")
    with pytest.raises(ToolError, match="not online"):
        await tools.list_task_groups(instance="server")


async def test_an_instance_with_the_api_switched_off_is_reported(tools, api):
    api.get("/instances").mock(return_value=ok([instance(api=False)]))
    with pytest.raises(ToolError, match="Allow Public API"):
        await tools.list_task_groups()
    with pytest.raises(ToolError, match="Allow Public API is off"):
        await tools.list_task_groups(instance=INST)


async def test_list_instances_adds_names_and_local_time(tools, monkeypatch):
    monkeypatch.setenv("STELLAR_INSTANCES", f"office={INST}")
    row = (await tools.list_instances())["instances"][0]
    assert row["name"] == "office" and row["connectedAtLocal"].endswith(("EST", "EDT"))


# ---- groups ----------------------------------------------------------------------------------
async def test_webhook_urls_never_leave_list_task_groups(tools, api):
    groups(api)
    text = json.dumps(await tools.list_task_groups())
    assert "webhook" not in text and "secret-token" not in text


async def test_a_group_is_found_by_name_whatever_the_case(tools, api):
    groups(api)
    route = api.get(f"/instances/{INST}/task-groups/g1/tasks").mock(
        return_value=ok({"group": GROUPS["groups"][0], "tasks": [{"id": "t1"}], "nextCursor": None, "total": 1}))
    result = await tools.list_tasks("target restocks", q="box")
    assert result["total"] == 1 and "webhooks" not in result["group"]
    assert route.calls.last.request.url.params["q"] == "box"


async def test_an_unknown_group_lists_the_names_there(tools, api):
    groups(api)
    with pytest.raises(ToolError, match="Target restocks, Walmart"):
        await tools.list_tasks("Best Buy")


async def test_two_groups_with_one_name_ask_for_an_id_or_site_and_name(tools, api):
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [
        {"id": "x1", "name": "monitor", "site": "Bandai"}, {"id": "x2", "name": "Monitor", "site": "Crunchyroll"}]}))
    with pytest.raises(ToolError, match=r"x1 \(Bandai\), x2 \(Crunchyroll\)"):
        await tools.list_tasks("monitor")
    route = api.get(f"/instances/{INST}/task-groups/x2/tasks").mock(return_value=ok({"tasks": [], "total": 0}))
    await tools.list_tasks("crunchyroll/monitor")
    assert route.call_count == 1


async def test_a_group_name_with_a_slash_still_matches_as_a_name(tools, api):
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [
        {"id": "x1", "name": "abc/box", "site": "Target"}]}))
    route = api.get(f"/instances/{INST}/task-groups/x1/tasks").mock(return_value=ok({"tasks": [], "total": 0}))
    await tools.list_tasks("ABC/BOX")
    assert route.call_count == 1


async def test_task_groups_can_be_kept_to_one_site(tools, api):
    groups(api)
    result = await tools.list_task_groups(site="WALMART")
    assert [g["id"] for g in result["groups"]] == ["g2"] and result["count"] == 1


async def test_statuses_are_counted_and_capped(tools, api):
    groups(api)
    rows = [{"taskId": f"t{i}", "groupId": "g1", "isRunning": i < 3, "type": "info",
             "message": "Waiting for restock" if i < 3 else "Stopped"} for i in range(8)]
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(rows))
    result = await tools.group_statuses("g1", limit=2)
    assert result["withStatus"] == 8 and result["running"] == 3 and result["more"] == 6
    assert result["byMessage"][0] == {"type": "info", "message": "Stopped", "tasks": 5}
    only = await tools.group_statuses("g1", only_running=True)
    assert len(only["tasks"]) == 3
    assert "hints" not in result


async def test_a_status_says_which_account_the_task_is_using(tools, api):
    """A task made without an account gets one from the app, by its profile's email, and only its
    status says which (`runtimeAccountId`). Seen on a real instance three seconds after a start."""
    groups(api)
    rows = [{"taskId": "a", "isRunning": True, "type": "INFO", "message": "Submitting Shipping", "runtimeAccountId": "a1", "runtimeProfileId": ""},
            {"taskId": "b", "isRunning": True, "type": "INFO", "message": "Monitoring Product", "runtimeAccountId": ""},
            {"taskId": "c", "isRunning": False, "type": "STOP", "message": "Stopped", "runtimeAccountId": "gone"}]
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(rows))
    accounts = api.get(f"/instances/{INST}/account-groups").mock(return_value=ok(ACCOUNTS))
    result = await tools.group_statuses("g1")
    first, second, third = result["tasks"]
    assert first["account"] == {"id": "a1", "name": "anna", "email": "anna@example.invalid", "group": "Target main"}
    assert "account" not in second and "runtimeAccountId" not in first and "runtimeProfileId" not in first
    assert third["account"] == {"id": "gone"}                 # an id the account list does not have
    assert "never passed on" not in json.dumps(result)        # nothing else of the account comes along
    assert accounts.call_count == 1
    # The list is kept for a minute. An id it does not have gets a fresh look, in case the account
    # is new, but only when the kept copy is more than ten seconds old: an account that was deleted
    # must not cost a read of every account at each call.
    await tools.group_statuses("g1")
    assert accounts.call_count == 1
    at, kept = server._refs_cache[(INST, "account_groups")]
    server._refs_cache[(INST, "account_groups")] = (at - 30, kept)
    await tools.group_statuses("g1")
    assert accounts.call_count == 2


async def test_statuses_read_no_accounts_when_no_task_uses_one(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok([{"taskId": "a", "isRunning": True, "type": "INFO", "message": "Monitoring Product"}]))
    accounts = api.get(f"/instances/{INST}/account-groups").mock(return_value=ok(ACCOUNTS))
    assert "account" not in (await tools.group_statuses("g1"))["tasks"][0] and accounts.call_count == 0


async def test_a_key_that_may_not_list_accounts_still_gets_the_statuses(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok([{"taskId": "a", "isRunning": True, "type": "INFO", "message": "Logged In", "runtimeAccountId": "a1"}]))
    api.get(f"/instances/{INST}/account-groups").mock(return_value=fail(403, "missing_scope", "The key lacks the scope the endpoint needs"))
    assert (await tools.group_statuses("g1"))["tasks"][0]["account"] == {"id": "a1"}


async def test_statuses_say_when_tasks_wait_for_a_harvester(tools, api):
    """A task that needs a harvester waits, and its status means nothing to someone who has not
    read the app's guide. A Shape harvester is a task the tools can list and start; a captcha
    harvester is not in the API."""
    groups(api)
    rows = [{"taskId": "a", "isRunning": True, "type": "ERROR", "message": "Waiting for Shape Cookies (Init OTP Login)"},
            {"taskId": "b", "isRunning": True, "type": "ERROR", "message": "Waiting for Shape Cookie"},
            {"taskId": "c", "isRunning": True, "type": "INFO", "message": "Waiting For Captcha"},
            {"taskId": "d", "isRunning": False, "type": "STOP", "message": "Waiting for Shape Cookies"},
            {"taskId": "e", "isRunning": True, "type": "INFO", "message": "Waiting for restock"}]
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(rows))
    hints = (await tools.group_statuses("g1"))["hints"]
    assert len(hints) == 2
    assert hints[0].startswith("2 running tasks wait for Shape cookies.") and "list_harvesters" in hints[0] and "start_tasks" in hints[0]
    assert hints[1].startswith("1 running task waits for a captcha.") and "can neither see nor open one" in hints[1]


async def test_statuses_say_when_tasks_are_refused_by_shape(tools, api):
    """Seen on a real instance: a task that had its cookies went round and round between "Init OTP
    Login" and "Shape Ban", several times a minute, until someone stopped it."""
    groups(api)
    rows = [{"taskId": "a", "isRunning": True, "type": "ERROR", "message": "Shape Ban (Init OTP Login) - retrying in 9s"},
            {"taskId": "b", "isRunning": True, "type": "ERROR", "message": "Init OTP Login : shape ban"},
            {"taskId": "c", "isRunning": True, "type": "INFO", "message": "Init OTP Login"}]
    route = api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(rows))
    hints = (await tools.group_statuses("g1"))["hints"]
    assert len(hints) == 1 and hints[0].startswith("2 running tasks are refused by the site's Shape protection")
    assert "stop the tasks" in hints[0] and "list_harvesters" in hints[0] and "edit_tasks" in hints[0]
    route.mock(return_value=ok(rows[:1]))
    assert (await tools.group_statuses("g1"))["hints"][0].startswith("1 running task is refused by")


async def test_what_is_running_says_when_a_group_waits_for_a_harvester(tools, api):
    api.get("/instances").mock(return_value=ok([instance(runningTasks=3, runningGroups=1)]))
    groups(api)
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(
        return_value=ok(running(3, "Waiting for Shape Cookies (Init OTP Login)")))
    api.get(f"/instances/{INST}/task-groups/g2/statuses").mock(return_value=ok(STOPPED))
    group = (await tools.list_task_groups(only_running=True))["groups"][0]
    assert group["hints"] == [h for h in group["hints"] if h.startswith("3 running tasks wait for Shape cookies.")] and len(group["hints"]) == 1


HARVESTER_GROUPS = {"groups": GROUPS["groups"] + [
    {"id": "h1", "name": "target", "site": "ShapeV2", "taskCount": 1, "webhooks": {"success": "https://discord.com/api/webhooks/1/secret-token"}},
    {"id": "h2", "name": "bandai", "site": "ShapeV2", "taskCount": 1},
    {"id": "h3", "name": "empty", "site": "ShapeV2", "taskCount": 0},
]}


def harvesters(api):
    """Two Shape harvesters as the API shows them: task groups of a site the list of sites leaves out."""
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok(HARVESTER_GROUPS))
    for group, task, site, browser, proxy in (("h1", "t1", "Target", "Firefox", "ISP B"), ("h2", "t2", "Bandai", "Chrome", "")):
        api.get(f"/instances/{INST}/task-groups/{group}/tasks").mock(return_value=ok({"tasks": [{"id": task, "mode": "gen-experimental"}]}))
        api.get(f"/instances/{INST}/tasks/{task}").mock(return_value=ok({
            "id": task, "name": group, "mode": "gen-experimental", "site": "ShapeV2", "checkoutSet": proxy,
            "details": {"siteName": site, "cookieExpiration": "300000", "cookiesPerTask": "3", "shapeBrowser": browser}}))
    api.get(f"/instances/{INST}/task-groups/h1/statuses").mock(return_value=ok(
        [{"taskId": "t1", "isRunning": True, "type": "INFO", "message": "Sufficient cookies available, waiting..."}]))
    return api.get(f"/instances/{INST}/task-groups/h2/statuses").mock(return_value=ok([]))


async def test_the_shape_harvesters_are_listed_with_what_they_are_set_to_and_what_they_say(tools, api):
    """Seen on a real instance: every Shape harvester of the app's Harvesters tab is a task group of
    the site ShapeV2 that holds one task."""
    harvesters(api)
    out = await tools.list_harvesters()
    assert out["count"] == 2 and out["running"] == 1
    assert out["bySite"] == {"Target": {"harvesters": 1, "running": 1}, "Bandai": {"harvesters": 1, "running": 0}}
    assert out["harvesters"][0] == {
        "task": "t1", "name": "h1", "group": "h1", "groupName": "target", "mode": "gen-experimental", "site": "Target",
        "browser": "Firefox", "cookiesPerTask": "3", "cookieExpiration": "300000", "proxyGroup": "ISP B", "running": True,
        "type": "INFO", "message": "Sufficient cookies available, waiting..."}
    stopped = out["harvesters"][1]
    assert stopped["site"] == "Bandai" and stopped["running"] is False and stopped["proxyGroup"] is None and "message" not in stopped
    assert "secret-token" not in json.dumps(out)


async def test_the_harvesters_of_one_site(tools, api):
    harvesters(api)
    out = await tools.list_harvesters(site="target")
    assert [h["task"] for h in out["harvesters"]] == ["t1"] and out["bySite"] == {"Target": {"harvesters": 1, "running": 1}}
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok(GROUPS))
    assert await tools.list_harvesters() == {"instance": INST, "harvesters": [], "count": 0, "running": 0, "bySite": {}}


async def test_statuses_can_wait_a_few_seconds_first(tools, api, no_sleep):
    """Right after a start the tasks say little. The model has no way to wait; the tool has."""
    groups(api)
    route = api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok([]))
    await tools.group_statuses("g1", wait_seconds=10)
    assert no_sleep == [10] and route.call_count == 1
    for wrong in (31, -1):
        with pytest.raises(ToolError, match="0 to 30"):
            await tools.group_statuses("g1", wait_seconds=wrong)
    with pytest.raises(ToolError, match="No task group"):  # a wrong name is found out before the wait
        await tools.group_statuses("nope", wait_seconds=10)
    assert no_sleep == [10] and route.call_count == 1


# ---- what is running --------------------------------------------------------------------------
def running(n, message="Waiting for restock"):
    return [{"taskId": f"t{i}", "isRunning": True, "type": "info", "message": message} for i in range(n)]


STOPPED = [{"taskId": "s1", "isRunning": False, "type": "stop", "message": "Stopped"}]


async def test_what_is_running_reads_no_statuses_when_the_instance_says_nothing_runs(tools, api):
    groups(api)
    statuses = api.get(url__regex=r".*/statuses$").mock(return_value=ok(running(1)))
    result = await tools.list_task_groups(only_running=True)
    assert result["groups"] == [] and result["count"] == 0 and result["runningGroups"] == 0
    assert statuses.call_count == 0


async def test_what_is_running_stops_reading_once_every_running_group_is_found(tools, api, monkeypatch):
    monkeypatch.setattr(server, "STATUS_BATCH", 1)
    api.get("/instances").mock(return_value=ok([instance(runningTasks=3, runningGroups=1)]))
    groups(api)
    first = api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(running(3) + STOPPED))
    second = api.get(f"/instances/{INST}/task-groups/g2/statuses").mock(return_value=ok(STOPPED))
    result = await tools.list_task_groups(only_running=True)
    assert result["count"] == 1 and result["runningTasks"] == 3 and result["groupsRead"] == 1
    assert result["groups"] == [{"id": "g1", "name": "Target restocks", "site": "target", "taskCount": 40, "running": 3,
                                 "byMessage": [{"type": "info", "message": "Waiting for restock", "tasks": 3}]}]
    assert first.call_count == 1 and second.call_count == 0
    assert "groupsNotRead" not in result and "secret-token" not in json.dumps(result)


async def test_what_is_running_reads_five_groups_at_a_time(tools, api):
    """A status read takes the app about a second, so they are not made one by one. The search still
    stops with the batch in which the last running group is found."""
    api.get("/instances").mock(return_value=ok([instance(runningTasks=1, runningGroups=1)]))
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [
        {"id": f"g{i}", "name": f"group {i}", "site": "target", "taskCount": 1} for i in range(12)]}))
    read = [api.get(f"/instances/{INST}/task-groups/g{i}/statuses").mock(return_value=ok(running(1) if i == 6 else STOPPED))
            for i in range(12)]
    result = await tools.list_task_groups(only_running=True)
    assert [g["id"] for g in result["groups"]] == ["g6"] and result["groupsRead"] == 10
    assert [r.call_count for r in read] == [1] * 10 + [0, 0] and "groupsNotRead" not in result


async def test_what_is_running_keeps_the_groups_after_a_refused_read_for_the_next_call(tools, api):
    """Within a batch a later read can succeed after an earlier one was refused for the limit. Only
    the groups before the refused one count as read, so that `after` leaves none out."""
    api.get("/instances").mock(return_value=ok([instance(runningTasks=3, runningGroups=3)]))
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [
        {"id": f"g{i}", "name": f"group {i}", "site": "target", "taskCount": 1} for i in range(4)]}))
    for i in range(4):
        api.get(f"/instances/{INST}/task-groups/g{i}/statuses").mock(
            return_value=fail(429, "rate_limited", headers={"Retry-After": "45"}) if i == 1 else ok(running(1)))
    result = await tools.list_task_groups(only_running=True)
    assert [g["id"] for g in result["groups"]] == ["g0"] and result["groupsRead"] == 1
    assert result["groupsNotRead"] == 3 and result["after"] == "g0"


async def test_what_is_running_reads_every_group_of_a_site(tools, api):
    """The instance counts the running groups of all sites, so within one site there is no telling
    when the last one is found."""
    api.get("/instances").mock(return_value=ok([instance(runningTasks=5, runningGroups=1)]))
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [
        {"id": "g1", "name": "A", "site": "target", "taskCount": 2},
        {"id": "g2", "name": "B", "site": "target", "taskCount": 2},
        {"id": "g3", "name": "empty", "site": "target", "taskCount": 0},
        {"id": "g4", "name": "C", "site": "walmart", "taskCount": 2}]}))
    read = {g: api.get(f"/instances/{INST}/task-groups/{g}/statuses").mock(return_value=ok(running(5) if g == "g1" else STOPPED))
            for g in ("g1", "g2", "g3", "g4")}
    result = await tools.list_task_groups(site="Target", only_running=True)
    assert [g["id"] for g in result["groups"]] == ["g1"] and result["groupsRead"] == 2
    assert [read[g].call_count for g in ("g1", "g2", "g3", "g4")] == [1, 1, 0, 0]  # an empty group is not read


async def test_what_is_running_goes_on_where_one_call_stopped(tools, api, monkeypatch):
    monkeypatch.setattr(server, "STATUS_READS", 1)  # and so one read at a time
    api.get("/instances").mock(return_value=ok([instance(runningTasks=2, runningGroups=1)]))
    groups(api)
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(STOPPED))
    api.get(f"/instances/{INST}/task-groups/g2/statuses").mock(return_value=ok(running(2)))
    part = await tools.list_task_groups(only_running=True)
    assert part["groups"] == [] and part["groupsRead"] == 1 and part["groupsNotRead"] == 1 and part["after"] == "g1"
    assert "after='g1'" in part["next"] and "at most 1 groups" in part["next"]
    rest = await tools.list_task_groups(only_running=True, after="g1")
    assert [g["id"] for g in rest["groups"]] == ["g2"] and "groupsNotRead" not in rest
    with pytest.raises(ToolError, match="No task group 'gone'"):
        await tools.list_task_groups(only_running=True, after="gone")
    with pytest.raises(ToolError, match="only_running=true"):
        await tools.list_task_groups(after="g1")


async def test_what_is_running_says_so_when_the_api_limit_stops_it(tools, api, monkeypatch):
    monkeypatch.setattr(server, "STATUS_BATCH", 1)
    api.get("/instances").mock(return_value=ok([instance(runningTasks=2, runningGroups=2)]))
    groups(api)
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=ok(running(1)))
    api.get(f"/instances/{INST}/task-groups/g2/statuses").mock(
        return_value=fail(429, "rate_limited", headers={"Retry-After": "45"}))
    result = await tools.list_task_groups(only_running=True)
    assert [g["id"] for g in result["groups"]] == ["g1"] and result["groupsNotRead"] == 1 and result["after"] == "g1"
    assert "60 status reads a minute" in result["next"] and "in a minute" in result["next"]


async def test_what_is_running_skips_a_group_deleted_meanwhile(tools, api):
    api.get("/instances").mock(return_value=ok([instance(runningTasks=1, runningGroups=1)]))
    groups(api)
    api.get(f"/instances/{INST}/task-groups/g1/statuses").mock(return_value=fail(404, "not_found"))
    api.get(f"/instances/{INST}/task-groups/g2/statuses").mock(return_value=ok(running(1)))
    result = await tools.list_task_groups(only_running=True)
    assert [g["id"] for g in result["groups"]] == ["g2"] and result["groupsRead"] == 2


async def test_task_log_lines_are_given_in_the_configured_zone(tools, api):
    api.get(f"/instances/{INST}/tasks/t1/logs").mock(return_value=ok(
        {"entries": [{"date": 1790000000000, "level": "info", "message": "Monitoring"}], "hasMore": False, "before": None}))
    line = (await tools.task_log("t1"))["lines"][0]
    assert line.endswith("[info] Monitoring") and ("EST" in line or "EDT" in line)


async def test_site_schema_is_summarised_until_a_mode_is_named(tools, api):
    fields = [{"name": "product", "type": "text", "required": True}, {"name": "delay", "type": "number", "required": False}]
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok(
        {"version": "9", "site": "Target", "modes": {"Normal": {"uiParams": {"profile": True}, "taskParams": fields}}}))
    summary = await tools.site_schema("target")
    assert summary["modes"]["Normal"] == {"uiParams": {"profile": True}, "fields": 2, "required": ["product"]}
    full = await tools.site_schema("target", mode="normal")
    assert full["mode"] == "Normal" and [f["name"] for f in full["taskParams"]] == ["product", "delay"]
    # Each field says how to write its value; a kind of field nobody has checked says so.
    assert full["taskParams"][1] == {**fields[1], "sendAs": "a number"}
    assert full["taskParams"][0]["sendAs"].startswith("not verified")
    with pytest.raises(ToolError, match="Modes: Normal"):
        await tools.site_schema("target", mode="fast")


async def test_the_site_list_also_names_sites_that_task_groups_use_and_the_list_leaves_out(tools, api):
    api.get(f"/instances/{INST}/schema").mock(return_value=ok({"version": "9", "sites": ["Macys", "Target"]}))
    groups = api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [
        {"id": "a", "name": "One", "site": "macys"}, {"id": "b", "name": "Two", "site": "ShapeV2"}]}))
    assert await tools.site_schema() == {"version": "9", "sites": ["Macys", "Target"], "unlisted": ["ShapeV2"]}
    groups.mock(return_value=ok({"groups": [{"id": "a", "name": "One", "site": "Macys"}]}))
    assert await tools.site_schema() == {"version": "9", "sites": ["Macys", "Target"]}
    groups.mock(return_value=fail(504, "instance_timeout"))
    assert await tools.site_schema() == {"version": "9", "sites": ["Macys", "Target"]}


# ---- running ---------------------------------------------------------------------------------
async def test_start_a_group_by_name_with_stagger(tools, api):
    groups(api)
    route = api.post(f"/instances/{INST}/task-groups/g1/start").mock(return_value=ok({"ok": True}))
    result = await tools.start_tasks(group="Target restocks", stagger_batch_size=10, stagger_delay_ms=2500)
    assert result["ok"] and result["tasks"] == "all" and result["action"] == "start"
    assert json.loads(route.calls.last.request.content) == {"staggerBatchSize": 10, "staggerDelayMs": 2500}


async def test_stop_single_tasks_reports_each_failure(tools, api):
    api.post(f"/instances/{INST}/tasks/t1/stop").mock(return_value=ok({"ok": True}))
    api.post(f"/instances/{INST}/tasks/t2/stop").mock(return_value=fail(404, "not_found", "No such task"))
    result = await tools.stop_tasks(task_ids=["t1", "t2"])
    assert result["done"] == ["t1"] and result["ok"] is False
    assert result["failed"][0]["taskId"] == "t2" and result["failed"][0]["code"] == "not_found"


async def test_more_than_ten_single_tasks_need_their_group(tools, api):
    with pytest.raises(ToolError, match="also give their group"):
        await tools.start_tasks(task_ids=[f"t{i}" for i in range(11)])
    with pytest.raises(ToolError, match="Give a group"):
        await tools.start_tasks()


# ---- editing and creating --------------------------------------------------------------------
async def test_create_tasks_sends_only_what_was_given(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok({"site": "target", "modes": {"normal": {"taskParams": [
        {"name": "product", "type": "input", "required": True}]}}}))
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 2, "ids": ["a", "b"]}, 201))
    api.get(f"/instances/{INST}/profile-groups").mock(return_value=ok(PROFILES))
    result = await tools.create_tasks("g1", "normal", details={"product": "A-123"}, profile_ids=["pg:p1", "pg:p2"])
    assert result["created"] == 2
    assert json.loads(route.calls.last.request.content) == {
        "mode": "normal", "details": {"product": "A-123"}, "profileIds": ["pg:p1", "pg:p2"]}


async def test_edit_one_task_patches_it_and_many_use_bulk_edit(tools, api):
    one = api.patch(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"ok": True}))
    many = api.post(f"/instances/{INST}/tasks/bulk-edit").mock(return_value=ok({"ok": True, "updated": 2}))
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "site": "Target", "mode": "monitor"}))
    api.get(f"/instances/{INST}/schema/Target").mock(return_value=ok(TAGS_SCHEMA))
    result = await tools.edit_tasks(["t1"], details={"delay": "2500"}, identifier="A-9")
    assert result["updated"] == 1 and result["notes"] == ["delay: put in the app's form"]
    assert json.loads(one.calls.last.request.content) == {"details": {"delay": 2500}, "identifier": "A-9"}
    assert (await tools.edit_tasks(["t1", "t2"], clear_details=["note"]))["updated"] == 2
    assert json.loads(many.calls.last.request.content) == {"taskIds": ["t1", "t2"], "patch": {"clearDetails": ["note"]}}


async def test_edit_refuses_an_empty_change_and_mode_on_many(tools, api):
    with pytest.raises(ToolError, match="Nothing to change"):
        await tools.edit_tasks(["t1"])
    with pytest.raises(ToolError, match="one task at a time"):
        await tools.edit_tasks(["t1", "t2"], mode="fast")


async def test_add_tag_products_by_group_name(tools, api):
    api.get(f"/instances/{INST}/tag-groups").mock(return_value=ok(TAGS))
    route = api.post(f"/instances/{INST}/tag-groups/tg1/products").mock(return_value=ok({"added": 1}))
    result = await tools.add_tag_products("restock skus", [{"sku": "A-123", "maxPrice": 60}])
    assert result["added"] == 1 and result["group"]["id"] == "tg1"
    assert json.loads(route.calls.last.request.content) == {"products": [{"sku": "A-123", "maxPrice": 60}]}


async def test_a_product_without_sku_is_refused_before_any_request(tools, api):
    with pytest.raises(ToolError, match="needs a sku"):
        await tools.add_tag_products("tg1", [{"title": "no sku"}])
    assert not [c for c in api.calls if c.request.method == "POST"]


# ---- destructive tools: nothing happens without confirm --------------------------------------
async def test_delete_group_previews_then_deletes_on_confirm(tools, api):
    groups(api)
    route = api.delete(f"/instances/{INST}/task-groups/g1").mock(return_value=ok({"ok": True}))
    preview = await tools.delete_task_group("Target restocks")
    assert preview["confirm_required"] and preview["done"] is False and "40 tasks" in preview["would"]
    assert route.call_count == 0
    done = await tools.delete_task_group("Target restocks", confirm=True)
    assert done["done"] and route.call_count == 1


async def test_delete_tasks_previews_then_bulk_deletes(tools, api):
    groups(api)
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks/bulk-delete").mock(return_value=ok({"ok": True, "deleted": 2}))
    assert (await tools.delete_tasks("g1", ["t1", "t2"]))["confirm_required"]
    assert route.call_count == 0
    assert (await tools.delete_tasks("g1", ["t1", "t2"], confirm=True))["deleted"] == 2


async def test_replace_and_delete_tag_products_preview_first(tools, api):
    api.get(f"/instances/{INST}/tag-groups").mock(return_value=ok(TAGS))
    api.get(f"/instances/{INST}/tag-groups/tg1/products").mock(return_value=ok(
        [{"id": "p1", "sku": "A-1", "title": "One"}, {"id": "p2", "sku": "A-2", "title": "Two"}]))
    replace = api.post(f"/instances/{INST}/tag-groups/tg1/products/replace").mock(return_value=ok({"replaced": 1}))
    delete = api.post(f"/instances/{INST}/tag-groups/tg1/products/delete").mock(return_value=ok({"deleted": 1}))
    assert "replace the 2 products" in (await tools.replace_tag_products("tg1", [{"sku": "B-1"}]))["would"]
    preview = await tools.delete_tag_products("tg1", ["p2", "nope"])
    assert preview["products"] == [{"id": "p2", "sku": "A-2", "title": "Two"}] and preview["unknownIds"] == 1
    assert replace.call_count == 0 and delete.call_count == 0
    assert (await tools.replace_tag_products("tg1", [{"sku": "B-1"}], confirm=True))["replaced"] == 1
    assert (await tools.delete_tag_products("tg1", ["p2"], confirm=True))["deleted"] == 1


async def test_clear_cookies_previews_and_needs_exactly_one_target(tools, api):
    api.get(f"/instances/{INST}/account-groups").mock(return_value=ok([
        {"id": "ag1", "name": "Target accts", "site": "target",
         "accounts": [{"id": "a1", "name": "one", "hasCookies": True}, {"id": "a2", "name": "two", "hasCookies": False}]}]))
    by_group = api.post(f"/instances/{INST}/account-groups/ag1/clear-cookies").mock(return_value=ok({"cleared": 2}))
    by_ids = api.post(f"/instances/{INST}/accounts/clear-cookies").mock(return_value=ok({"cleared": 1}))
    with pytest.raises(ToolError, match="one of the two"):
        await tools.clear_account_cookies()
    with pytest.raises(ToolError, match="one of the two"):
        await tools.clear_account_cookies(account_ids=["a1"], account_group="ag1")
    preview = await tools.clear_account_cookies(account_group="target accts")
    assert preview["withCookies"] == 1 and by_group.call_count == 0
    assert (await tools.clear_account_cookies(account_ids=["a1"]))["accounts"][0]["name"] == "one"
    assert by_ids.call_count == 0
    assert (await tools.clear_account_cookies(account_group="ag1", confirm=True))["cleared"] == 2
    assert (await tools.clear_account_cookies(account_ids=["a1"], confirm=True))["cleared"] == 1


async def test_install_update_previews_what_would_be_installed(tools, api):
    api.get(f"/instances/{INST}/update").mock(return_value=ok(
        {"state": "idle", "installed": {"app": "4.0.0"}, "available": [{"name": "engine"}], "runningTasks": 4}))
    route = api.post(f"/instances/{INST}/update").mock(return_value=ok({"started": True, "state": "downloading"}))
    preview = await tools.install_update()
    assert preview["confirm_required"] and preview["runningTasks"] == 4 and route.call_count == 0
    assert (await tools.install_update(force=True, confirm=True))["started"] is True
    assert json.loads(route.calls.last.request.content) == {"force": True}


# ---- errors and the key ----------------------------------------------------------------------
async def test_an_api_error_becomes_a_short_message_with_a_hint_and_no_key(tools, api):
    api.get(f"/instances/{INST}/task-groups").mock(return_value=fail(403, "missing_scope", "Needs scope read"))
    with pytest.raises(ToolError) as caught:
        await tools.list_task_groups()
    text = str(caught.value)
    assert text.startswith("missing_scope: Needs scope read.") and "Create a key with that scope" in text
    assert TEST_KEY not in text


async def test_times_accept_milliseconds_and_iso_in_the_configured_zone(tools):
    assert server._ms(1790000000000) == 1790000000000
    assert server._ms("1790000000000") == 1790000000000
    assert server._ms("2027-01-15T09:30") == server._ms("2027-01-15T09:30:00-05:00") == server._ms("2027-01-15T14:30:00+00:00")
    assert server._ms(None) is None
    with pytest.raises(ToolError, match="not a time"):
        server._ms("yesterday")


async def test_orders_pass_since_and_add_local_time(tools, api):
    route = api.get(f"/instances/{INST}/orders").mock(return_value=ok(
        {"orders": [{"id": "o1", "timestamp": 1790000000000}], "hasMore": False, "cursor": None}))
    result = await tools.list_orders(since="2027-01-01T00:00", limit=5)
    assert result["orders"][0]["timestampLocal"]
    assert route.calls.last.request.url.params["since"] == str(server._ms("2027-01-01T00:00"))


# ---- reading the key from 1Password ----------------------------------------------------------
def test_the_key_comes_from_op_once_and_is_cached(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=TEST_KEY + "\n", stderr="")

    monkeypatch.setattr(server, "_key", None)
    monkeypatch.delenv("STELLAR_API_KEY", raising=False)
    monkeypatch.setenv("STELLAR_API_KEY_REF", "op://Vault/item/credential")
    monkeypatch.setattr(server.subprocess, "run", fake_run)
    assert server._load_key() == TEST_KEY and server._load_key() == TEST_KEY
    assert calls == [["op", "read", "-n", "op://Vault/item/credential"]]


def test_a_failed_op_read_says_so_without_its_output(monkeypatch):
    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="[ERROR] something with op://Vault/item/credential")

    monkeypatch.setattr(server, "_key", None)
    monkeypatch.delenv("STELLAR_API_KEY", raising=False)
    monkeypatch.setenv("STELLAR_API_KEY_REF", "op://Vault/item/credential")
    monkeypatch.setattr(server.subprocess, "run", fake_run)
    with pytest.raises(ToolError) as caught:
        server._load_key()
    assert "op exit 1" in str(caught.value) and "[ERROR]" not in str(caught.value)


def test_no_key_and_no_reference_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(server, "_key", None)
    monkeypatch.delenv("STELLAR_API_KEY", raising=False)
    monkeypatch.delenv("STELLAR_API_KEY_REF", raising=False)
    with pytest.raises(ToolError, match="STELLAR_API_KEY_REF"):
        server._load_key()


def test_the_environment_key_wins_over_1password(monkeypatch):
    monkeypatch.setattr(server, "_key", None)
    monkeypatch.setenv("STELLAR_API_KEY", " " + TEST_KEY + " ")
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: pytest.fail("op must not be called"))
    assert server._load_key() == TEST_KEY


async def test_without_a_configured_zone_times_use_the_computers_own(tools, monkeypatch):
    monkeypatch.delenv("STELLAR_TIMEZONE")
    assert server._ms("2027-01-15T12:00:00+00:00") == 1800014400000
    assert server._when(1800014400000)  # formats without a named zone
    naive = server._ms("2027-01-15T12:00")
    assert abs(naive - 1800014400000) <= 14 * 3600 * 1000


async def test_a_wrong_zone_name_is_a_clear_error(tools, monkeypatch):
    monkeypatch.setenv("STELLAR_TIMEZONE", "Mars/Olympus")
    with pytest.raises(ToolError, match="not a time zone name"):
        server._when(1800014400000)


# ---- secrets in task settings, field shapes, the env file ------------------------------------
async def test_a_password_kept_in_a_tasks_settings_is_hidden(tools, api):
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "mode": "account-gen", "details": {
        "password": "hunter2-not-real", "sessionId": "abc", "iMapSessionId": "All", "delay": 3000, "discount": ""}}))
    task = await tools.get_task("t1")
    assert task["details"] == {"password": "<hidden>", "sessionId": "<hidden>", "iMapSessionId": "All", "delay": 3000, "discount": ""}
    assert "hunter2" not in json.dumps(task)


async def test_a_yes_or_no_switch_is_shown_whatever_its_name(tools, api):
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "details": {
        "resetInvalidPassword": True, "usePasswordPage": False, "password": "hunter2"}}))
    task = await tools.get_task("t1")
    assert task["details"] == {"resetInvalidPassword": True, "usePasswordPage": False, "password": "<hidden>"}


async def test_an_empty_password_field_stays_empty(tools, api):
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "details": {"password": "", "token": None}}))
    assert (await tools.get_task("t1"))["details"] == {"password": "", "token": None}


def OPTION(text):       # an entry of a `tags` field as the app's own form stores it
    return {"label": text, "value": text, "__isNew__": True}


async def test_create_tasks_wraps_a_bare_string_for_a_tags_field(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok({"site": "target", "modes": {"monitor": {"taskParams": [
        {"name": "inputList", "type": "tags", "required": True}, {"name": "delay", "type": "number", "required": True}]}}}))
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201))
    await tools.create_tasks("g1", "Monitor", details={"inputList": "12345678", "delay": "3000"})
    sent = json.loads(route.calls.last.request.content)
    assert sent["details"] == {"inputList": [OPTION("12345678")], "delay": 3000}
    assert sent["mode"] == "monitor"        # as the schema spells it
    await tools.create_tasks("g1", "monitor", details={"inputList": ["1", "2"], "delay": "3000"})
    assert json.loads(route.calls.last.request.content)["details"]["inputList"] == [OPTION("1"), OPTION("2")]


TAGS_SCHEMA = {"site": "target", "modes": {"monitor": {"taskParams": [
    {"name": "inputList", "type": "tags", "required": True}, {"name": "delay", "type": "number", "required": True}]}}}


async def test_create_tasks_turns_a_tag_group_name_into_a_reference_to_it(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok(TAGS_SCHEMA))
    api.get(f"/instances/{INST}/tag-groups").mock(return_value=ok([{"id": "tg9", "name": "Consoles", "site": "Target"}]))
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201))
    await tools.create_tasks(group="g1", mode="monitor", details={"inputList": ["tag:Consoles", "12345678"], "delay": "3000"})
    sent = json.loads(route.calls.last.request.content)["details"]
    assert sent == {"inputList": [{"label": "Consoles", "value": "tag:tg9"}, OPTION("12345678")], "delay": 3000}
    # By id, and given as a bare string, it comes out the same.
    await tools.create_tasks(group="g1", mode="monitor", details={"inputList": "tag:tg9", "delay": "3000"})
    assert json.loads(route.calls.last.request.content)["details"]["inputList"] == [{"label": "Consoles", "value": "tag:tg9"}]


async def test_create_tasks_stops_when_the_tag_group_named_does_not_exist(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok(TAGS_SCHEMA))
    api.get(f"/instances/{INST}/tag-groups").mock(return_value=ok([{"id": "tg9", "name": "Consoles", "site": "Target"}]))
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201))
    with pytest.raises(ToolError, match="tag group"):
        await tools.create_tasks(group="g1", mode="monitor", details={"inputList": ["tag:Missing"], "delay": "3000"})
    assert route.call_count == 0


async def test_create_tasks_leaves_what_is_already_right_alone_and_reads_the_schema_once(tools, api):
    groups(api)
    schema = api.get(f"/instances/{INST}/schema/target").mock(return_value=ok(TAGS_SCHEMA))
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201))
    for _ in range(3):
        result = await tools.create_tasks(group="g1", mode="monitor", details={"inputList": ["12345678"], "delay": 3000})
        assert json.loads(route.calls.last.request.content)["details"] == {"inputList": [OPTION("12345678")], "delay": 3000}
        assert "notes" not in result
    assert schema.call_count == 1


async def test_create_tasks_still_works_when_the_schema_cannot_be_read(tools, api):
    groups(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=fail(404, "not_found"))
    route = api.post(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201))
    result = await tools.create_tasks("g1", "monitor", details={"sku": "123"})
    assert json.loads(route.calls.last.request.content)["details"] == {"sku": "123"}
    assert "nothing was checked" in result["notes"][0]


# ---- what the API lets through, and the connector does not -----------------------------------
MACYS = {"site": "Macys", "modes": {"monitor": {"uiParams": {"profile": {"required": False, "enabled": False}}, "taskParams": [
    {"type": "input", "name": "sku", "message": "Product SKU", "required": True},
    {"type": "number", "name": "maxPrice", "message": "Max Price", "required": False},
    {"type": "confirm", "name": "useApp", "message": "Use App?", "required": False},
    {"type": "number", "name": "delay", "message": "Monitoring Delay", "required": True, "defaultValue": "3000"},
    {"type": "list", "name": "region", "message": "Region", "required": False, "choices": ["US", "CA"]},
    {"type": "daytime", "name": "startTime", "message": "Start Time", "required": False},
]}}}
MACYS_GROUPS = {"groups": [{"id": "m1", "name": "Macys", "site": "Macys", "taskCount": 0}]}


def macys(api):
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok(MACYS_GROUPS))
    api.get(f"/instances/{INST}/schema/Macys").mock(return_value=ok(MACYS))
    return api.post(f"/instances/{INST}/task-groups/m1/tasks").mock(return_value=ok({"ok": True, "created": 1, "ids": ["a"]}, 201))


async def test_a_misspelt_field_name_is_refused_with_the_nearest_name_and_nothing_is_sent(tools, api):
    route = macys(api)
    with pytest.raises(ToolError) as caught:
        await tools.create_tasks("m1", "monitor", details={"sku": "1", "maxPrise": 10})
    text = str(caught.value)
    assert "Nothing was sent" in text and "no field 'maxPrise'" in text and "Did you mean maxPrice?" in text
    assert "Macys/monitor" in text and route.call_count == 0


async def test_every_problem_is_named_in_one_answer(tools, api):
    route = macys(api)
    with pytest.raises(ToolError) as caught:
        await tools.create_tasks("m1", "monitor", details={"sku": "1", "delay": "soon", "useApp": "maybe", "region": "Mars"})
    text = str(caught.value)
    assert "delay: must be a number" in text and "useApp: must be true or false" in text
    assert "region: 'Mars' is not one of its choices: US, CA" in text
    assert route.call_count == 0


async def test_values_are_sent_in_the_form_the_app_stores_and_the_answer_says_what_changed(tools, api):
    route = macys(api)
    result = await tools.create_tasks("m1", "monitor", details={
        "sku": 12345, "maxPrice": "49.99", "useApp": "false", "delay": "2500", "region": "ca", "startTime": "tuesday 9:00 am"})
    assert json.loads(route.calls.last.request.content)["details"] == {
        "sku": "12345", "maxPrice": 49.99, "useApp": False, "delay": 2500, "region": "CA", "startTime": ["Tuesday 09:00:00 AM"]}
    assert result["created"] == 1
    assert "startTime: put in the app's form" in result["notes"]


async def test_a_start_time_in_another_form_is_refused_and_nothing_is_sent(tools, api):
    route = macys(api)
    with pytest.raises(ToolError) as caught:
        await tools.create_tasks("m1", "monitor", details={"sku": "1", "startTime": "2030-01-01T09:00"})
    assert "Nothing was sent" in str(caught.value) and '"Tuesday 12:00:00 AM"' in str(caught.value) and route.call_count == 0


AMAZON = {"site": "Amazon", "modes": {
    "monitor": {"uiParams": {}, "taskParams": [
        {"type": "bulk-csv", "name": "csvList", "message": "Use Bulk CSV List", "required": True,
         "choices": ["dynamic.sku", "name", "dynamic.maxPrice", "dynamic.offerId"]},
        {"type": "input", "name": "sku", "required": True},
        {"type": "list", "name": "region", "required": True, "choices": ["USA", "CA"]},
        {"type": "time", "name": "cartSchedulerStart", "required": False},
    ]},
    "fast": {"uiParams": {}, "taskParams": [{"type": "input", "name": "sku", "required": True}]},
}}


def amazon(api):
    api.get(f"/instances/{INST}/task-groups").mock(return_value=ok({"groups": [{"id": "a1", "name": "Amazon", "site": "Amazon", "taskCount": 0}]}))
    api.get(f"/instances/{INST}/schema/Amazon").mock(return_value=ok(AMAZON))
    return api.post(f"/instances/{INST}/task-groups/a1/tasks").mock(return_value=ok({"ok": True, "created": 2, "ids": ["a", "b"]}, 201))


async def test_a_csv_list_goes_beside_the_settings_and_the_answer_names_its_columns(tools, api):
    route = amazon(api)
    lines = "12345;name;123;offer1\n123456;name;1234;offer2"
    result = await tools.create_tasks("a1", "monitor", details={"region": "usa"}, csv_list=lines)
    sent = json.loads(route.calls.last.request.content)
    assert sent["csvList"] == lines and sent["details"] == {"region": "USA"} and "csvSeparator" not in sent
    assert result["created"] == 2
    assert any(note.startswith("csv_list: one task per line, made by the app from the columns sku;name;maxPrice;offerId") for note in result["notes"])


async def test_a_csv_list_inside_the_settings_is_refused(tools, api):
    route = amazon(api)
    with pytest.raises(ToolError) as caught:
        await tools.create_tasks("a1", "monitor", details={"region": "USA", "csvList": "12345;name;123;offer1"})
    assert "csvList: not a setting of a task" in str(caught.value) and "`csv_list`" in str(caught.value) and route.call_count == 0


async def test_a_csv_list_for_a_mode_that_has_none_is_refused(tools, api):
    # Tested on a real instance: the API makes one identical task per line and uses nothing of the lines.
    route = amazon(api)
    with pytest.raises(ToolError) as caught:
        await tools.create_tasks("a1", "fast", details={"sku": "1"}, csv_list="1;a\n2;b")
    assert "has no CSV list" in str(caught.value) and route.call_count == 0
    result = await tools.create_tasks("a1", "fast", details={"sku": "1"}, csv_list="1;a\n2;b", strict=False)
    assert json.loads(route.calls.last.request.content)["csvList"] == "1;a\n2;b"
    assert "csv_list: this mode has no CSV list; the app makes one identical task per line" in result["notes"]


async def test_a_moment_written_without_a_zone_is_read_in_the_zone_of_the_connector(tools, api, monkeypatch):
    route = amazon(api)
    monkeypatch.setenv("STELLAR_TIMEZONE", "America/New_York")
    await tools.create_tasks("a1", "monitor", details={"sku": "1", "region": "USA", "cartSchedulerStart": "2027-01-15T09:30"})
    assert json.loads(route.calls.last.request.content)["details"]["cartSchedulerStart"] == 1800023400


async def test_a_field_left_out_gets_the_value_the_apps_form_starts_with(tools, api):
    route = macys(api)
    result = await tools.create_tasks("m1", "monitor", details={"sku": "1"})
    assert json.loads(route.calls.last.request.content)["details"] == {"sku": "1", "delay": 3000}
    assert result["notes"] == ["delay: left out, filled with the form's starting value 3000"]


async def test_an_empty_value_is_left_out_of_a_new_task(tools, api):
    route = macys(api)
    await tools.create_tasks("m1", "monitor", details={"sku": "1", "maxPrice": "", "useApp": None, "delay": 3000})
    assert json.loads(route.calls.last.request.content)["details"] == {"sku": "1", "delay": 3000}


async def test_strict_off_sends_unknown_names_choices_and_modes_as_given(tools, api):
    route = macys(api)
    result = await tools.create_tasks("m1", "monitor", details={"sku": "1", "delay": 3000, "newThing": "x", "region": "Mars"}, strict=False)
    assert json.loads(route.calls.last.request.content)["details"] == {"sku": "1", "delay": 3000, "newThing": "x", "region": "Mars"}
    assert "newThing: not in the schema, sent as given" in result["notes"]
    result = await tools.create_tasks("m1", "brand-new-mode", details={"anything": 1}, strict=False)
    assert json.loads(route.calls.last.request.content) == {"mode": "brand-new-mode", "details": {"anything": 1}}
    assert "not in the schema" in result["notes"][0]


async def test_a_mode_the_site_does_not_have_is_refused_with_the_modes_there(tools, api):
    route = macys(api)
    with pytest.raises(ToolError, match="has no mode 'checkout'. Modes: monitor"):
        await tools.create_tasks("m1", "checkout", details={"sku": "1"})
    assert route.call_count == 0


async def test_an_edit_is_checked_against_the_tasks_mode_and_fills_nothing_in(tools, api):
    macys(api)
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "site": "Macys", "mode": "monitor"}))
    one = api.patch(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"ok": True}))
    await tools.edit_tasks(["t1"], details={"useApp": "yes"})
    assert json.loads(one.calls.last.request.content) == {"details": {"useApp": True}}      # no delay added
    with pytest.raises(ToolError, match="no field 'usApp'"):
        await tools.edit_tasks(["t1"], details={"usApp": True})
    assert one.call_count == 1
    await tools.edit_tasks(["t1"], details={"maxPrice": ""})        # the app's own way to write "not set"
    assert json.loads(one.calls.last.request.content) == {"details": {"maxPrice": ""}}


async def test_tasks_of_different_modes_are_edited_together_only_when_the_change_reads_the_same(tools, api):
    macys(api)
    api.get(f"/instances/{INST}/schema/target").mock(return_value=ok({"site": "target", "modes": {"monitor": {"taskParams": [
        {"name": "delay", "type": "number"}, {"name": "useApp", "type": "input"}]}}}))
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "site": "Macys", "mode": "monitor"}))
    api.get(f"/instances/{INST}/tasks/t2").mock(return_value=ok({"id": "t2", "site": "target", "mode": "monitor"}))
    many = api.post(f"/instances/{INST}/tasks/bulk-edit").mock(return_value=ok({"ok": True, "updated": 2}))
    assert (await tools.edit_tasks(["t1", "t2"], details={"delay": "4000"}))["updated"] == 2
    assert json.loads(many.calls.last.request.content) == {"taskIds": ["t1", "t2"], "patch": {"details": {"delay": 4000}}}
    with pytest.raises(ToolError, match="different modes"):
        await tools.edit_tasks(["t1", "t2"], details={"useApp": "true"})     # yes/no in one, text in the other
    assert many.call_count == 1


async def test_tasks_of_a_mode_the_schema_no_longer_lists_are_checked_against_what_there_is(tools, api):
    macys(api)
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({
        "id": "t1", "site": "Macys", "mode": "normal", "details": {"sku": "1", "oldSwitch": True, "note": ""}}))
    one = api.patch(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"ok": True}))
    # sku and region are fields of a listed mode of the site: put in the app's form and checked as it defines them.
    # oldSwitch is a setting only these tasks hold: the value has to be of the kind they hold.
    result = await tools.edit_tasks(["t1"], details={"sku": 123, "region": "ca", "oldSwitch": False})
    assert json.loads(one.calls.last.request.content) == {"details": {"sku": "123", "region": "CA", "oldSwitch": False}}
    assert result["notes"][0] == ("mode 'normal' of these tasks is not in the schema of Macys: "
                                  "sku, region: checked as the site's listed modes define them")
    assert "oldSwitch: no listed mode has it, compared with what the tasks hold" in result["notes"]
    for wrong, said in (({"region": "Mars"}, "region"), ({"oldSwich": True}, "Did you mean oldSwitch"),
                        ({"oldSwitch": "yes"}, "hold true or false there, and text was given"),
                        ({"anyField": "x"}, "hold no setting 'anyField'")):
        with pytest.raises(ToolError, match=said) as caught:
            await tools.edit_tasks(["t1"], details=wrong)
        assert "Nothing was sent" in str(caught.value) and "strict=false sends it as given" in str(caught.value)
    assert one.call_count == 1
    # strict=false sends the change as given, and says so.
    result = await tools.edit_tasks(["t1"], details={"anyField": "x"}, strict=False)
    assert json.loads(one.calls.last.request.content) == {"details": {"anyField": "x"}}
    assert result["notes"] == ["mode 'normal' of these tasks is not in the schema of Macys: sent as given, nothing was checked"]
    # Moving a task to a mode the schema does not list is a likely misspelling: still refused.
    with pytest.raises(ToolError, match="has no mode 'normal'. Modes: monitor"):
        await tools.edit_tasks(["t1"], details={"sku": "1"}, mode="normal")
    assert one.call_count == 2


async def test_an_edit_across_a_listed_and_an_unlisted_mode_is_checked_the_same_way(tools, api):
    macys(api)
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "site": "Macys", "mode": "monitor"}))
    api.get(f"/instances/{INST}/tasks/t2").mock(return_value=ok({"id": "t2", "site": "Macys", "mode": "normal"}))
    many = api.post(f"/instances/{INST}/tasks/bulk-edit").mock(return_value=ok({"ok": True, "updated": 2}))
    result = await tools.edit_tasks(["t1", "t2"], details={"sku": "123", "delay": "4000"})
    assert json.loads(many.calls.last.request.content) == {"taskIds": ["t1", "t2"], "patch": {"details": {"sku": "123", "delay": 4000}}}
    assert ("mode 'normal' of these tasks is not in the schema of Macys: "
            "sku, delay: checked as the site's listed modes define them") in result["notes"]
    with pytest.raises(ToolError, match="hold no setting 'gone'"):       # the unlisted tasks hold nothing, no listed mode has it
        await tools.edit_tasks(["t2"], details={"gone": 1})
    assert many.call_count == 1
    assert many.call_count == 1


async def test_an_edit_without_settings_reads_no_task(tools, api):
    read = api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1"}))
    api.patch(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"ok": True}))
    await tools.edit_tasks(["t1"], name="renamed")
    assert read.call_count == 0


def test_the_key_and_settings_can_come_from_an_env_file(monkeypatch, tmp_path):
    env = tmp_path / "env"
    env.write_text(f"# comment\nexport STELLAR_API_KEY='{TEST_KEY}'\nSTELLAR_INSTANCES=office=abc\nOTHER=ignored\n")
    monkeypatch.setattr(server, "_key", None)
    for name in ("STELLAR_API_KEY", "STELLAR_API_KEY_REF", "STELLAR_INSTANCES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STELLAR_ENV_FILE", str(env))
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: pytest.fail("op must not be called"))
    try:
        assert server._load_key() == TEST_KEY
        assert server._aliases() == {"office": "abc"}
        import os
        assert "OTHER" not in os.environ
    finally:
        monkeypatch.delenv("STELLAR_API_KEY", raising=False)
        monkeypatch.delenv("STELLAR_INSTANCES", raising=False)


def test_the_environment_wins_over_the_env_file(monkeypatch, tmp_path):
    env = tmp_path / "env"
    env.write_text("STELLAR_API_KEY=from-file\n")
    monkeypatch.setattr(server, "_key", None)
    monkeypatch.setenv("STELLAR_API_KEY", TEST_KEY)
    monkeypatch.setenv("STELLAR_ENV_FILE", str(env))
    assert server._load_key() == TEST_KEY


def test_a_missing_env_file_is_a_clear_error_without_its_path(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_key", None)
    monkeypatch.delenv("STELLAR_API_KEY", raising=False)
    monkeypatch.setenv("STELLAR_ENV_FILE", str(tmp_path / "nope"))
    with pytest.raises(ToolError) as caught:
        server._load_key()
    assert "FileNotFoundError" in str(caught.value) and "nope" not in str(caught.value)


# ---- profiles and accounts by the thousand ---------------------------------------------------
async def test_profile_groups_are_listed_with_counts_and_one_group_a_page_at_a_time(tools, api):
    api.get(f"/instances/{INST}/profile-groups").mock(return_value=ok(PROFILES))
    assert await tools.list_profile_groups() == {"profileGroups": [
        {"id": "pg", "name": "Main cards", "profiles": 3}, {"id": "pg2", "name": "Spare", "profiles": 1}]}
    page = await tools.list_profile_groups(group="main cards", limit=2)
    assert page == {"group": {"id": "pg", "name": "Main cards", "profiles": 3}, "matching": 3, "offset": 0, "more": 1,
                    "profiles": [{"id": "p1", "name": "Anna 1", "ref": "pg:p1"}, {"id": "p2", "name": "Anna 2", "ref": "pg:p2"}]}
    rest = await tools.list_profile_groups(group="pg", limit=2, offset=2)
    assert rest["profiles"] == [{"id": "p3", "name": "Ben", "ref": "pg:p3"}] and rest["more"] == 0


async def test_profiles_are_found_by_name_in_one_group_or_in_all(tools, api):
    api.get(f"/instances/{INST}/profile-groups").mock(return_value=ok(PROFILES))
    one = await tools.list_profile_groups(group="pg", q="ANNA")
    assert [p["ref"] for p in one["profiles"]] == ["pg:p1", "pg:p2"] and one["matching"] == 2
    everywhere = await tools.list_profile_groups(q="anna")
    assert [(p["ref"], p["group"]) for p in everywhere["profiles"]] == [("pg:p1", "Main cards"), ("pg:p2", "Main cards"), ("pg2:p9", "Spare")]
    assert "never passed on" not in json.dumps(everywhere)      # only id, name and ref leave the connector
    with pytest.raises(ToolError, match="No profile group 'nope'"):
        await tools.list_profile_groups(group="nope")


async def test_no_answer_holds_more_than_the_page_limit(tools, api):
    many = [{"id": "big", "name": "Big", "profiles": [{"id": f"p{n}", "name": f"Profile {n}"} for n in range(20000)]}]
    api.get(f"/instances/{INST}/profile-groups").mock(return_value=ok(many))
    assert len(json.dumps(await tools.list_profile_groups())) < 200
    page = await tools.list_profile_groups(group="big", limit=100000)
    assert len(page["profiles"]) == server.PAGE_MAX and page["more"] == 20000 - server.PAGE_MAX


async def test_account_groups_are_listed_with_counts_and_one_group_a_page_at_a_time(tools, api):
    api.get(f"/instances/{INST}/account-groups").mock(return_value=ok(ACCOUNTS))
    assert (await tools.list_account_groups())["accountGroups"] == [
        {"id": "ag1", "name": "Target main", "site": "target", "accounts": 2, "ready": 1, "withCookies": 1},
        {"id": "ag2", "name": "Walmart", "site": "walmart", "accounts": 1, "ready": 1, "withCookies": 0}]
    page = await tools.list_account_groups(group="Target main", limit=1)
    assert page["group"] == {"id": "ag1", "name": "Target main", "site": "target", "accounts": 2}
    assert page["accounts"] == [{"id": "a1", "name": "anna", "email": "anna@example.invalid", "ready": True, "status": "Ready", "hasCookies": True}]
    assert page["more"] == 1 and "never passed on" not in json.dumps(page)
    assert [a["id"] for a in (await tools.list_account_groups(group="ag1", only_ready=True))["accounts"]] == ["a1"]
    found = await tools.list_account_groups(q="CARA@")
    assert found["accounts"] == [{"id": "w1", "name": "cara", "email": "cara@example.invalid", "ready": True, "status": "Ready",
                                  "hasCookies": False, "group": "Walmart", "site": "walmart"}]
    assert [a["id"] for a in (await tools.list_account_groups(only_ready=True))["accounts"]] == ["a1", "w1"]


# ---- what a task refers to: the API stores an id that does not exist --------------------------
async def test_a_profile_that_is_not_on_the_instance_is_refused_and_nothing_is_sent(tools, api):
    *_, route = references(api)
    with pytest.raises(ToolError, match="No such profile on the instance: pg:zz, nope:p1"):
        await tools.create_tasks("g1", "shipping", details={"sku": "1"}, profile_ids=["pg:p1", "pg:zz", "nope:p1"])
    with pytest.raises(ToolError, match="written <profileGroupId>:<profileId>, not p1, a:b:c"):
        await tools.create_tasks("g1", "shipping", details={"sku": "1"}, profile_ids=["p1", "a:b:c"])
    assert route.call_count == 0


async def test_a_profile_added_a_moment_ago_is_found_by_a_fresh_look(tools, api):
    profiles, *_, route = references(api)
    await tools.create_tasks("g1", "shipping", details={"sku": "1"}, profile_ids=["pg:p1"])
    await tools.create_tasks("g1", "shipping", details={"sku": "1"}, profile_ids=["pg:p2"])
    assert profiles.call_count == 1                             # kept for a minute
    profiles.mock(return_value=ok([{"id": "pg", "name": "Main cards", "profiles": [{"id": "new", "name": "New"}]}]))
    await tools.create_tasks("g1", "shipping", details={"sku": "1"}, profile_ids=["pg:new"])
    assert profiles.call_count == 2 and route.call_count == 3


async def test_a_proxy_group_is_given_by_id_or_name_and_must_exist(tools, api):
    *_, route = references(api)
    await tools.create_tasks("g1", "shipping", details={"sku": "1"}, monitor_set_id="resi a", checkout_set_id="px2")
    sent = json.loads(route.calls.last.request.content)
    assert sent["monitorSetId"] == "px1" and sent["checkoutSetId"] == "px2" and "queueSetId" not in sent
    with pytest.raises(ToolError, match="Nothing was sent. queue_set_id: No proxy group 'gone'. There: ISP B, Resi A"):
        await tools.create_tasks("g1", "shipping", details={"sku": "1"}, queue_set_id="gone")
    assert route.call_count == 1


async def test_an_account_that_is_not_on_the_instance_is_refused(tools, api):
    *_, route = references(api)
    with pytest.raises(ToolError, match="No such account on the instance: zz"):
        await tools.create_tasks("g1", "shipping", details={"sku": "1", "accountId": "zz"})
    with pytest.raises(ToolError, match="No such account on the instance: zz"):
        await tools.create_tasks("g1", "shipping", details={"sku": "1"}, account_ids=["a1", "zz"])
    assert route.call_count == 0
    result = await tools.create_tasks("g1", "shipping", details={"sku": "1", "accountId": "a1"}, account_ids=["a1", "a2"])
    assert json.loads(route.calls.last.request.content) == {"mode": "shipping", "details": {"sku": "1", "accountId": "a1"}, "accountIds": ["a1", "a2"]}
    assert "notes" not in result


async def test_an_account_kept_under_another_site_goes_through_with_a_note(tools, api):
    *_, route = references(api)
    result = await tools.create_tasks("g1", "shipping", details={"sku": "1", "accountId": "w1"})
    assert route.call_count == 1 and result["notes"] == ["an account given is kept under walmart, and the task is for target"]


async def test_a_key_that_cannot_list_accounts_sends_them_as_given_and_says_so(tools, api):
    _, accounts, _, route = references(api)
    accounts.mock(return_value=fail(403, "missing_scope", "accounts"))
    result = await tools.create_tasks("g1", "shipping", details={"sku": "1", "accountId": "anything"})
    assert route.call_count == 1 and result["notes"] == ["the accounts could not be checked (missing_scope): sent as given"]


async def test_strict_off_checks_no_reference(tools, api):
    profiles, accounts, proxies, route = references(api)
    await tools.create_tasks("g1", "shipping", details={"sku": "1", "accountId": "zz"}, profile_ids=["no:such"], account_ids=["zz"],
                             monitor_set_id="gone", strict=False)
    assert json.loads(route.calls.last.request.content) == {
        "mode": "shipping", "details": {"sku": "1", "accountId": "zz"}, "profileIds": ["no:such"], "accountIds": ["zz"], "monitorSetId": "gone"}
    assert profiles.call_count == accounts.call_count == proxies.call_count == 0


async def test_an_edit_checks_the_profile_and_the_proxy_groups_it_names(tools, api):
    references(api)
    one = api.patch(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"ok": True}))
    await tools.edit_tasks(["t1"], profile_set_id="pg", profile_id="p3", checkout_set_id="ISP B", monitor_set_id="")
    assert json.loads(one.calls.last.request.content) == {"profileSetId": "pg", "profileId": "p3", "checkoutSetId": "px2", "monitorSetId": ""}
    with pytest.raises(ToolError, match="No such profile on the instance: pg:zz"):
        await tools.edit_tasks(["t1"], profile_set_id="pg", profile_id="zz")
    with pytest.raises(ToolError, match="together with profile_id"):
        await tools.edit_tasks(["t1"], profile_id="p1")
    with pytest.raises(ToolError, match="No proxy group 'gone'"):
        await tools.edit_tasks(["t1"], queue_set_id="gone")
    assert one.call_count == 1


async def test_an_edit_checks_an_account_it_sets(tools, api):
    references(api)
    api.get(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"id": "t1", "site": "target", "mode": "shipping"}))
    one = api.patch(f"/instances/{INST}/tasks/t1").mock(return_value=ok({"ok": True}))
    await tools.edit_tasks(["t1"], details={"accountId": "a2"})
    await tools.edit_tasks(["t1"], details={"accountId": ""})        # takes the account off the task
    with pytest.raises(ToolError, match="No such account on the instance: zz"):
        await tools.edit_tasks(["t1"], details={"accountId": "zz"})
    assert one.call_count == 2


# ---- products of a tag group ------------------------------------------------------------------
async def test_tag_products_are_sent_in_the_form_the_api_takes(tools, api):
    api.get(f"/instances/{INST}/tag-groups").mock(return_value=ok(TAGS))
    route = api.post(f"/instances/{INST}/tag-groups/tg1/products").mock(return_value=ok({"added": 2}))
    await tools.add_tag_products("tg1", [{"sku": 12345678, "maxPrice": "25", "qty": "2", "title": "Box", "offerId": ""},
                                         {"sku": " A-1 ", "maxPrice": 19.99}])
    assert json.loads(route.calls.last.request.content) == {"products": [
        {"sku": "12345678", "title": "Box", "maxPrice": 25, "qty": 2}, {"sku": "A-1", "maxPrice": 19.99}]}


async def test_tag_products_that_the_api_would_refuse_are_named_together(tools, api):
    api.get(f"/instances/{INST}/tag-groups").mock(return_value=ok(TAGS))
    route = api.post(f"/instances/{INST}/tag-groups/tg1/products").mock(return_value=ok({"added": 1}))
    with pytest.raises(ToolError) as caught:
        await tools.add_tag_products("tg1", [{"sku": "1", "price": 5}, {"sku": "2", "maxPrice": 0, "qty": 1.5}, {"sku": "3", "maxPrice": "cheap"}, "4"])
    text = str(caught.value)
    assert "product 1 has no key 'price'. Its keys: sku, title, maxPrice, offerId, qty" in text
    assert "product 2: maxPrice must be more than 0, qty must be a whole number, 1 or more" in text
    assert "product 3: maxPrice must be a number" in text and "product 4 must be an object with a sku" in text
    with pytest.raises(ToolError, match="Nothing was sent"):
        await tools.replace_tag_products("tg1", [{"sku": "1", "qty": 0}], confirm=True)
    assert route.call_count == 0


async def test_an_argument_a_tool_does_not_have_is_refused_not_dropped(tools, api):
    # Seen on a real instance: list_tasks given `mode` answered with every task of the group.
    groups(api)
    route = api.get(f"/instances/{INST}/task-groups/g1/tasks").mock(return_value=ok({"tasks": [{"id": "a", "mode": "monitor"}]}))
    with pytest.raises(ToolError) as refused:
        await server.mcp.call_tool("list_tasks", {"group": "g1", "mode": "raffle"})
    assert str(refused.value) == ("list_tasks has no argument 'mode'. Its arguments: group, instance, q, limit, cursor. "
                                  "Nothing was done.")
    assert not route.called
    with pytest.raises(ToolError, match="create_tasks has no argument 'profile_id'. Did you mean profile_ids?"):
        await server.mcp.call_tool("create_tasks", {"group": "g1", "mode": "monitor", "profile_id": "p1"})
    with pytest.raises(ToolError, match="list_instances has no argument 'verbose'. It takes no arguments. Nothing was done."):
        await server.mcp.call_tool("list_instances", {"verbose": True})
    result = await server.mcp.call_tool("list_tasks", {"group": "g1"})
    assert route.called and not result.is_error


async def test_every_tool_has_its_arguments_on_record():
    listed = {tool.name: set(tool.input_schema.get("properties") or {}) for tool in await server.mcp.list_tools()}
    assert {name: set(args) for name, args in server._ARGUMENTS.items()} == listed
