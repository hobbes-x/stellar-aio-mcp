"""The live check's own logic, against a small stand-in for the server's tools. No network."""
import json

import pytest

from stellar_aio_mcp import fields, livecheck
from stellar_aio_mcp.livecheck import Refused, Run, exposed, made_up, settings_for, verdict

MONITOR = {"uiParams": {"profile": {"required": False}, "checkoutSet": {"required": False}}, "taskParams": [
    {"type": "input", "name": "sku", "required": True},
    {"type": "number", "name": "maxPrice", "required": False},
    {"type": "confirm", "name": "useApp", "required": False},
    {"type": "number", "name": "delay", "required": True, "defaultValue": "3000"},
    {"type": "list", "name": "region", "required": False, "choices": ["US", "CA"]},
    {"type": "daytime", "name": "startTime", "required": False},
]}
CHECKOUT = {"uiParams": {"profile": {"required": True}, "checkoutSet": {"required": True}}, "taskParams": [
    {"type": "tags", "name": "inputList", "required": True},
    {"type": "confirm", "name": "isWatchTask", "required": False},
    {"type": "number", "name": "maxPrice", "required": False, "hideWhen": {"isWatchTask": True}},
    {"type": "account", "name": "accountId", "required": False},
]}
SITES = {"Macys": {"monitor": MONITOR, "checkout": CHECKOUT}}


class FakeServer:
    """Answers like the connector's tools do, from memory. `drops` names settings its app loses."""

    def __init__(self, sites=SITES, groups=(), drops=(), broken=(), lenient=False):
        self.sites, self.groups, self.drops, self.broken = sites, [dict(g) for g in groups], set(drops), set(broken)
        self.lenient = lenient          # a server that drops an argument it does not know
        self.tasks: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.counter = 0

    async def __call__(self, tool, **args):
        self.calls.append((tool, args))
        if "no_such_argument" in args:
            if not self.lenient:
                raise Refused(f"{tool} has no argument 'no_such_argument'. Nothing was done.")
            del args["no_such_argument"]
        if tool in self.broken:
            raise Refused(f"instance_timeout: {tool} did not answer")
        return getattr(self, tool)(**args)

    def wrote(self, tool):
        return [args for name, args in self.calls if name == tool]

    # ---- reading
    def list_instances(self):
        return {"instances": [{"id": "inst-one", "online": True, "runningTasks": 0}]}

    def list_harvesters(self, site=None):
        return {"instance": "inst-one", "harvesters": [], "count": 0, "running": 0, "bySite": {}}

    def list_task_groups(self, site=None, only_running=False):
        if only_running:
            return {"instance": "inst-one", "runningTasks": 0, "runningGroups": 0, "groups": [], "count": 0, "groupsRead": 0}
        rows = [{k: g[k] for k in ("id", "name", "site", "taskCount")} for g in self.groups if site in (None, g["site"])]
        return {"instance": "inst-one", "groups": rows, "count": len(rows)}

    def list_tasks(self, group, limit=50):
        rows = [{"id": t["id"], "name": t.get("name"), "mode": t["mode"]} for t in self.tasks.values() if t["group"] == group]
        return {"group": {"id": group}, "total": len(rows), "tasks": rows[:limit], "nextCursor": None}

    def get_task(self, task_id):
        task = self.tasks[task_id]
        return {"id": task_id, "mode": task["mode"], "details": dict(task["details"])}

    def task_log(self, task_id, limit=100):
        return {"lines": []}

    def group_statuses(self, group, limit=50):
        return {"withStatus": 0, "running": 0, "tasks": []}

    def group_log_summary(self, group):
        return {"lines": 0}

    def site_schema(self, site=None, mode=None):
        if site is None:
            return {"version": "1", "sites": list(self.sites)}
        modes = self.sites[site]
        if mode is None:
            return {"site": site, "modes": {m: {"uiParams": s["uiParams"], "fields": len(s["taskParams"])} for m, s in modes.items()}}
        spec = modes[mode]
        return {"site": site, "mode": mode, **spec, "taskParams": [{**f, "sendAs": fields.send_as(f)} for f in spec["taskParams"]]}

    def list_proxy_groups(self):
        return {"proxyGroups": [{"id": "px1", "name": "Proxies"}]}

    def list_profile_groups(self, group=None, limit=50):
        if group is None:
            return {"profileGroups": [{"id": "pg", "name": "Cards", "profiles": 2}]}
        return {"profiles": [{"id": "p1", "name": "One", "ref": "pg:p1"}][:limit], "more": 1}

    def list_account_groups(self, group=None, limit=50):
        if group is None:
            return {"accountGroups": [{"id": "ag", "name": "Accounts", "site": "Macys", "accounts": 1}]}
        return {"accounts": [{"id": "acc1", "ready": True}][:limit]}

    def list_tag_groups(self):
        return {"tagGroups": [{"id": "tg", "name": "Tags", "site": "Macys"}]}

    def tag_group_products(self, group):
        return {"products": []}

    def list_orders(self, limit=25):
        return {"orders": []}

    def orders_summary(self):
        return {"checkouts": 0, "declines": 0}

    def list_declines(self, limit=25):
        return {"declines": []}

    def list_backups(self):
        return {"backups": []}

    def check_update(self):
        return {"updateAvailable": False}

    # ---- writing
    def create_task_group(self, name, site):
        self.counter += 1
        self.groups.append({"id": f"g{self.counter}", "name": name, "site": site, "taskCount": 0})
        return {"ok": True}

    def create_tasks(self, group, mode, details=None, profile_ids=None, checkout_set_id=None, monitor_set_id=None):
        site = next(g["site"] for g in self.groups if g["id"] == group)
        try:
            shaped, notes = fields.shape(self.sites[site][mode], details, where=f"{site}/{mode}")
        except fields.FieldProblems as exc:
            raise Refused("Nothing was sent. " + " | ".join(exc.problems)) from None
        if profile_ids and profile_ids != ["pg:p1"]:
            raise Refused("Nothing was sent. No such profile on the instance")
        if checkout_set_id not in (None, "px1"):
            raise Refused("Nothing was sent. checkout_set_id: No proxy group")
        if self.sites[site][mode]["uiParams"]["profile"]["required"] and not profile_ids:
            raise Refused("instance_rejected: This mode requires a profile.")
        self.counter += 1
        task = f"t{self.counter}"
        stored = {k: v for k, v in shaped.items() if k not in self.drops}
        self.tasks[task] = {"id": task, "group": group, "mode": mode, "details": stored}
        return {"ok": True, "created": 1, "ids": [task], "notes": notes}

    def edit_tasks(self, task_ids, details):
        for task in task_ids:
            spec = next(s[self.tasks[task]["mode"]] for s in self.sites.values() if self.tasks[task]["mode"] in s)
            shaped, _ = fields.shape(spec, details, fill_defaults=False)
            self.tasks[task]["details"].update({k: v for k, v in shaped.items() if k not in self.drops})
        return {"ok": True, "updated": len(task_ids)}

    def delete_tasks(self, group, task_ids, confirm=False):
        if not confirm:
            return {"confirm_required": True, "would": f"delete {len(task_ids)} task(s)"}
        for task in task_ids:
            del self.tasks[task]
        return {"ok": True, "deleted": len(task_ids)}

    def delete_task_group(self, group, confirm=False):
        if not confirm:
            return {"confirm_required": True}
        self.groups = [g for g in self.groups if g["id"] != group]
        self.tasks = {k: t for k, t in self.tasks.items() if t["group"] != group}
        return {"ok": True}


def quiet(server, **kw):
    lines: list[str] = []
    return Run(server, pace=0, say=lines.append, **kw), lines


def failed(run):
    return [c["check"] for c in run.checks if not c["ok"]]


# ---- the small parts ----------------------------------------------------------------------------
def test_made_up_values_fit_the_kind_of_field_and_leave_defaults_to_the_connector():
    assert made_up({"type": "input", "name": "sku"}) == "00000001"
    assert made_up({"type": "input", "name": "productUrl"}).startswith("https://example.invalid/")
    assert made_up({"type": "number", "name": "monitorDelay"}) == 3000 and made_up({"type": "number", "name": "qty"}) == 1
    assert made_up({"type": "list", "name": "region", "choices": [{"name": "US"}, {"name": "CA"}]}) == "US"
    assert made_up({"type": "tags", "name": "inputList"}) == ["00000001"]
    assert made_up({"type": "number", "name": "delay", "defaultValue": "3000"}) is None
    assert made_up({"type": "account", "name": "accountId"}) is None and made_up({"type": "account", "name": "accountId"}, "acc1") == "acc1"
    assert made_up({"type": "daytime", "name": "startTime"}) == ["Monday 09:00:00 AM"] and made_up({"type": "daytime", "name": "endTime"}) == ["Monday 05:00:00 PM"]
    assert made_up({"type": "datetime", "name": "startDate"}) == "01/01/2030 12:00:00 AM" and made_up({"type": "datetime", "name": "endDate"}) == "01/02/2030 12:00:00 AM"
    assert made_up({"type": "time", "name": "cartSchedulerStart"}) == 1893456000 and made_up({"type": "check-input", "name": "discount"}) == "zz-mcp-check"
    assert made_up({"type": "bulk-csv", "name": "csvList", "required": True}) is None      # not a setting of a task
    assert made_up({"type": "mattel-rlc-confirm", "name": "addMattelMembership"}) is True
    assert made_up({"type": "stanley-cashback-confirm", "name": "isRakuten"}) is None      # tried for its own store only
    assert made_up({"type": "some-later-kind", "name": "x"}) is None                       # a kind whose form is not verified
    # A made-up text is left out when the field's own pattern refuses it. The one pattern seen so
    # far comes empty from the API, and then the text is sent as before.
    assert made_up({"type": "check-input", "name": "priceCheck", "pattern": r"^\d+-\d+$"}) is None
    assert made_up({"type": "check-input", "name": "priceCheck", "pattern": {}, "patternError": "Must be a price range like 100-500"}) == "zz-mcp-check"
    assert made_up({"type": "input", "name": "sku", "pattern": r"^\d+$"}) == "00000001"
    # Every made-up value is one the connector itself takes as it is.
    for kind, name in (("daytime", "startTime"), ("daytime", "endTime"), ("datetime", "startDate"), ("time", "cartSchedulerStart"), ("check-input", "discount")):
        field = {"type": kind, "name": name}
        assert fields.shape({"taskParams": [field]}, {name: made_up(field)}) == ({name: made_up(field)}, [])
    row = made_up({"type": "multi-item", "name": "items", "columns": [
        {"key": "input", "type": "text", "required": True}, {"key": "qty", "type": "number"}]})
    assert row == [{"input": "00000001", "qty": 1}]


def test_settings_leave_out_what_the_apps_form_would_hide():
    details = settings_for(CHECKOUT, "acc1")
    assert details == {"inputList": ["00000001"], "isWatchTask": True, "accountId": "acc1"}     # no maxPrice: hidden while watching


def test_a_stored_value_is_compared_by_value_and_type():
    assert verdict(3000, 3000) == "same" and verdict(3000, "3000") == "CHANGED" and verdict(True, None) == "DROPPED"
    assert verdict("secret", "<hidden>") == "hidden by the connector"
    assert verdict(["1"], [{"label": "1", "value": "1", "__isNew__": True}]) == "the app's form of a product list"


def test_only_a_shown_secret_counts_as_exposed():
    assert exposed({"groups": [{"webhooks": {"success": "https://example.invalid/hook"}}]}) == {"webhooks"}
    assert exposed({"details": {"password": "<hidden>", "resetInvalidPassword": True, "otpToken": ""}, "hasCookies": 3, "withCookies": 2}) == set()
    # A Shape harvester's settings name cookies and hold none: a count and a number of milliseconds.
    assert exposed({"harvesters": [{"cookiesPerTask": "3", "cookieExpiration": "300000"}]}) == set()
    assert exposed({"harvesters": [{"cookies": "abc"}]}) == {"cookies"}
    assert exposed([{"accounts": [{"sessionCookie": "abc"}]}]) == {"sessionCookie"}


# ---- reading --------------------------------------------------------------------------------------
async def test_the_read_pass_calls_every_reading_tool_and_changes_nothing():
    server = FakeServer(groups=[{"id": "mine", "name": "My tasks", "site": "Macys", "taskCount": 1}])
    server.tasks["t0"] = {"id": "t0", "group": "mine", "mode": "monitor", "details": {"sku": "1"}}
    run, _ = quiet(server)
    await livecheck.read_pass(run)
    assert failed(run) == []
    called = {tool for tool, _ in server.calls}
    assert called == {"list_instances", "list_task_groups", "list_harvesters", "list_tasks", "get_task", "task_log", "group_statuses",
                      "group_log_summary", "site_schema", "list_proxy_groups", "list_profile_groups", "list_account_groups",
                      "list_tag_groups", "tag_group_products", "list_orders", "orders_summary", "list_declines",
                      "list_backups", "check_update"}


async def test_the_read_pass_flags_a_server_that_drops_an_argument_it_does_not_know():
    run, _ = quiet(FakeServer(lenient=True))
    await livecheck.read_pass(run)
    assert failed(run) == ["an argument a tool does not have is refused, not dropped"]


async def test_the_read_pass_names_a_tool_that_does_not_answer_and_carries_on():
    run, _ = quiet(FakeServer(broken={"list_orders"}))
    await livecheck.read_pass(run)
    assert failed(run) == ["list_orders: a page of checkouts"]
    assert any(c["check"].startswith("check_update") and c["ok"] for c in run.checks)


async def test_the_read_pass_flags_a_shown_secret_and_an_answer_too_large_to_read():
    server = FakeServer()
    server.list_proxy_groups = lambda: {"proxyGroups": [{"id": "px1", "name": "x" * livecheck.TOO_LARGE}]}
    server.list_backups = lambda: {"backups": [{"id": "b1", "apiToken": "abc"}]}
    run, _ = quiet(server)
    await livecheck.read_pass(run)
    assert len(failed(run)) == 2 and all("no answer" in name for name in failed(run))
    assert "list_backups: apiToken" in run.checks[-1]["detail"]


async def test_an_instance_given_by_name_goes_with_every_call_but_the_list_of_instances():
    seen = []

    async def caller(tool, **args):
        seen.append((tool, args.get("instance")))
        return {}

    run = Run(caller, instance="office", pace=0, say=lambda line: None)
    await run.call("list_instances")
    await run.call("list_task_groups")
    assert seen == [("list_instances", None), ("list_task_groups", "office")]


# ---- writing --------------------------------------------------------------------------------------
async def test_the_write_pass_makes_reads_back_edits_and_deletes_one_stopped_task_per_mode(tmp_path):
    server = FakeServer()
    run, lines = quiet(server)
    results = await livecheck.write_pass(run, ["macys"], "zz-mcp-check", tmp_path / "check.state.json")
    assert failed(run) == []
    assert results["Macys/monitor"] == {"created": True, "edit": "held", "fields": {
        "sku": "same", "maxPrice": "same", "useApp": "same", "region": "same", "startTime": "same", "delay": "same"}}
    assert results["Macys/checkout"]["fields"] == {"inputList": "same", "isWatchTask": "same", "accountId": "same"}
    assert results["Macys/*"] == {"delete": "previewed, then gone"}
    # The mode that needs a profile and a proxy group got them; the other did not.
    by_mode: dict[str, dict] = {}
    for args in server.wrote("create_tasks"):
        by_mode.setdefault(args["mode"], args)          # the first call per mode is the real one; refusals follow
    assert by_mode["checkout"]["profile_ids"] == ["pg:p1"] and by_mode["checkout"]["checkout_set_id"] == "px1"
    assert "profile_ids" not in by_mode["monitor"] and "checkout_set_id" not in by_mode["monitor"]
    # Nothing is left, nothing was ever started, and the state file holds no group.
    assert server.groups == [] and server.tasks == {}
    assert not {tool for tool, _ in server.calls} & {"start_tasks", "restart_tasks", "stop_tasks"}
    assert json.loads((tmp_path / "check.state.json").read_text()) == {"groups": []}
    assert any("1/1] Macys: 2 of 2 modes created" in line for line in lines)


async def test_the_three_refusals_are_asked_for_once_and_nothing_of_them_is_created(tmp_path):
    server = FakeServer()
    run, _ = quiet(server)
    await livecheck.write_pass(run, None, "zz-mcp-check", tmp_path / "s.json")
    names = [c["check"] for c in run.checks]
    assert sum("is refused before anything is sent" in name for name in names) == 3
    assert server.counter == 3            # one group and two tasks: the three refused calls made nothing


async def test_a_value_the_app_loses_fails_the_check_and_is_named(tmp_path):
    run, _ = quiet(FakeServer(drops={"maxPrice"}))
    results = await livecheck.write_pass(run, ["Macys"], "zz-mcp-check", tmp_path / "s.json")
    assert results["Macys/monitor"]["fields"]["maxPrice"] == "DROPPED"
    lost = next(c for c in run.checks if c["check"].startswith("every value comes back as sent"))
    assert not lost["ok"] and "Macys/monitor.maxPrice DROPPED" in lost["detail"]


async def test_an_edit_the_app_does_not_keep_fails_the_check(tmp_path):
    run, _ = quiet(FakeServer(sites={"Macys": {"monitor": MONITOR}}, drops={"delay"}))
    results = await livecheck.write_pass(run, ["Macys"], "zz-mcp-check", tmp_path / "s.json")
    assert results["Macys/monitor"]["edit"] == "NOT HELD"
    assert any(c["check"].startswith("every edit is held") and not c["ok"] for c in run.checks)


async def test_it_does_not_run_while_a_group_of_the_scratch_name_exists(tmp_path):
    server = FakeServer(groups=[{"id": "old", "name": "zz-mcp-check", "site": "Macys", "taskCount": 3}])
    run, _ = quiet(server)
    with pytest.raises(SystemExit, match="already exists"):
        await livecheck.write_pass(run, ["Macys"], "zz-mcp-check", tmp_path / "s.json")
    assert [tool for tool, _ in server.calls] == ["list_task_groups"]


async def test_the_scratch_group_is_deleted_even_when_a_step_fails(tmp_path):
    server = FakeServer(broken={"get_task"})
    run, _ = quiet(server)
    results = await livecheck.write_pass(run, ["Macys"], "zz-mcp-check", tmp_path / "s.json")
    assert "instance_timeout" in results["Macys/*"]["reason"]
    assert server.groups == [] and json.loads((tmp_path / "s.json").read_text()) == {"groups": []}


async def test_a_mode_the_app_refuses_is_listed_as_not_checked_and_is_not_a_failure(tmp_path):
    server = FakeServer()
    server.list_profile_groups = lambda group=None, limit=50: {"profileGroups": []}        # no profile to reference
    run, lines = quiet(server)
    results = await livecheck.write_pass(run, ["Macys"], "zz-mcp-check", tmp_path / "s.json")
    assert results["Macys/checkout"]["created"] is False and "requires a profile" in results["Macys/checkout"]["reason"]
    assert failed(run) == []
    assert any("not checked, because the app or the connector refused (1)" in line for line in lines)


async def test_cleanup_deletes_only_groups_of_the_scratch_name_that_the_run_wrote_down(tmp_path):
    server = FakeServer(groups=[
        {"id": "left", "name": "zz-mcp-check", "site": "Macys", "taskCount": 1},
        {"id": "renamed", "name": "My tasks", "site": "Macys", "taskCount": 9},
        {"id": "other", "name": "zz-mcp-check", "site": "Macys", "taskCount": 2}])
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"groups": ["left", "renamed", "gone-already"]}))
    run, _ = quiet(server)
    assert await livecheck.cleanup(run, "zz-mcp-check", state) == 1
    assert [g["id"] for g in server.groups] == ["renamed", "other"]
    assert json.loads(state.read_text()) == {"groups": []}


async def test_a_mode_that_wants_a_profile_its_schema_does_not_name_is_tried_again_with_one(tmp_path):
    server = FakeServer(sites={"Macys": {"monitor": MONITOR}})
    plain = server.create_tasks

    def picky(group, mode, details=None, profile_ids=None, **rest):
        if not profile_ids:
            raise Refused("instance_rejected: This mode requires a profile or an account!")
        return plain(group, mode, details=details, profile_ids=profile_ids, **rest)

    server.create_tasks = picky
    run, _ = quiet(server)
    results = await livecheck.write_pass(run, ["Macys"], "zz-mcp-check", tmp_path / "s.json")
    assert results["Macys/monitor"]["created"] is True
    assert [args.get("profile_ids") for args in server.wrote("create_tasks")][:2] == [None, ["pg:p1"]]
