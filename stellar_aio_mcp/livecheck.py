"""Check the connector against your own Stellar instance, through the server itself.

    stellar-aio-mcp-check                       every reading tool: does it answer, is the answer safe to hand a model
    stellar-aio-mcp-check --write --sites A,B   also: one stopped task per mode of those sites, read back, edited, deleted
    stellar-aio-mcp-check --write --all-sites   the same for every site of the instance
    stellar-aio-mcp-check --cleanup             delete scratch groups a run that died left behind

It starts the server the way an MCP client does and calls its tools, so it checks what a model
would get. NOTHING IS EVER STARTED: tasks are created stopped and deleted again.

What `--write` touches: one task group per site, named `zz-mcp-check` (`--name` changes it), made
here and deleted here. It refuses to run while a group of that name exists. The ids of the groups
it makes are kept in a state file beside the results, so `--cleanup` can remove them after a run
that died. It never touches a task group of yours, a tag group, a backup, cookies or updates.

Where a mode needs a profile, a proxy group or an account, one from the instance is referenced; a
stopped task does nothing with it. Product ids, links and texts are made up.

It prints sites, modes, field names and counts: never a key, an email or a name from the instance.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import fields

SCRATCH = "zz-mcp-check"
TOO_LARGE = 100_000         # characters; an answer above this is more than a model can usefully read
_SECRET_KEY = re.compile(r"webhook|passw|cookie|cvv|cvc|token|secret|api_?key|card", re.IGNORECASE)
# Names that say "cookie" and hold none: counts of saved sessions, and two settings of a Shape
# harvester (how many cookies it makes for a task, and for how many milliseconds one is good).
_COUNTS = {"hasCookies", "withCookies", "cookiesPerTask", "cookieExpiration"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")

Caller = Callable[..., Awaitable[Any]]


class Refused(Exception):
    """A tool answered with an error: the connector's own refusal, or the app's."""


def exposed(node: Any, found: set[str] | None = None) -> set[str]:
    """Keys in an answer whose name says secret and whose value is not hidden, empty, a count or a switch."""
    found = set() if found is None else found
    if isinstance(node, dict):
        for key, value in node.items():
            plain = isinstance(value, bool | int | float) or value in ("", None, "<hidden>", [], {})
            if _SECRET_KEY.search(str(key)) and key not in _COUNTS and not plain:
                found.add(str(key))
            exposed(value, found)
    elif isinstance(node, list):
        for value in node:
            exposed(value, found)
    return found


def made_up(field: dict[str, Any], account: str | None = None) -> Any:
    """A harmless value for a field, or None to leave it out (the connector fills in a default).
    A made-up text that the field's own pattern refuses is left out too."""
    value = _made_up(field, account)
    return None if isinstance(value, str) and fields.refused_by_pattern(field, value) else value


def _made_up(field: dict[str, Any], account: str | None) -> Any:
    kind, low = field.get("type"), str(field.get("name")).lower()
    if "defaultValue" in field:
        return None
    if kind == "input":
        if "url" in low or "link" in low:
            return "https://example.invalid/zz-mcp-check"
        if "zip" in low or "postal" in low:
            return "00000"
        if "email" in low:
            return "zz-mcp-check@example.invalid"
        if low in ("sku", "pid", "productid", "offerid", "tcin", "variant", "keywords"):
            return "00000001"
        return "zz-mcp-check"
    if kind == "number":
        return 3000 if "delay" in low else 1
    if kind in ("confirm", "mattel-rlc-confirm"):
        return True
    if kind in ("list", "segmented"):
        choices = [c.get("name") if isinstance(c, dict) else c for c in field.get("choices") or []]
        return choices[0] if choices else None
    if kind == "multilist":
        choices = field.get("choices") or []
        return [choices[0]] if choices else None
    if kind == "tags":
        return ["00000001"]
    if kind == "multi-item":
        row: dict[str, Any] = {}
        for col in field.get("columns") or []:
            if col.get("type") == "text" and col.get("required"):
                row[col["key"]] = "00000001"
            elif col.get("type") == "number":
                row[col["key"]] = 1
            elif col.get("type") == "multiselect" and col.get("required"):
                row[col["key"]] = [(col.get("choices") or ["Random"])[0]]
        return [row]
    if kind == "account":
        return account          # no account for the site: left out
    if kind == "shopify-sites":
        return "zz-mcp-check.example.invalid"
    if kind == "check-input":
        return "zz-mcp-check"
    if kind == "daytime":
        return ["Monday 09:00:00 AM"] if "start" in low else ["Monday 05:00:00 PM"]
    if kind == "datetime":
        return "01/01/2030 12:00:00 AM" if "start" in low else "01/02/2030 12:00:00 AM"
    if kind == "time":
        return 1893456000       # 2030-01-01 00:00:00 UTC, as epoch seconds
    # A CSV list is not a setting, and a kind whose form is not verified is not sent. Nor is the
    # switch of one Shopify store ("Use Rakuten?", `stanley-cashback-confirm`): true is its verified
    # form, seen on a task for that store. This check makes tasks for a made-up store, and whether
    # the app keeps the switch there was not tried.
    return None


def settings_for(spec: dict[str, Any], account: str | None = None) -> dict[str, Any]:
    """Made-up settings for one mode, without the fields the app's form would hide for them."""
    params = spec.get("taskParams") or []
    starting = {f["name"]: f["defaultValue"] for f in params if "defaultValue" in f}
    details = {f["name"]: value for f in params if (value := made_up(f, account)) is not None}
    for _ in range(3):
        gone = [f["name"] for f in params if f["name"] in details and fields.hidden(f, {**starting, **details})]
        if not gone:
            break
        for name in gone:
            del details[name]
    return details


def verdict(sent: Any, stored: Any) -> str:
    """How a stored value compares with the one sent. Upper case means: not as sent."""
    if stored == sent and type(stored) is type(sent):
        return "same"
    if stored == "<hidden>":
        return "hidden by the connector"
    if isinstance(sent, list) and isinstance(stored, list) and len(sent) == len(stored) and all(
            isinstance(s, dict) and s.get("value") == e for e, s in zip(sent, stored, strict=True)):
        return "the app's form of a product list"
    return "DROPPED" if stored is None else "CHANGED"


def _one_edit(params: list[dict[str, Any]]) -> tuple[str, Any, Any] | None:
    """One change to try on a task of this mode: (field, the value as written, the value expected back)."""
    names = {f["name"]: f.get("type") for f in params}
    if names.get("delay") == "number":
        return "delay", "3500", 3500
    for kind, written, expected in (("confirm", "false", False), ("input", "zz-mcp-check-edited", "zz-mcp-check-edited")):
        name = next((n for n, k in names.items() if k == kind), None)
        if name:
            return name, written, expected
    return None


class Run:
    """Calls tools, paces the writes, and keeps what was checked."""

    def __init__(self, caller: Caller, *, instance: str | None = None, pace: float = 1.1,
                 say: Callable[[str], None] | None = None) -> None:
        self.caller, self.instance, self.pace = caller, instance, pace
        self.say = say or (lambda line: print(line, flush=True))        # flushed: a long run shows where it is
        self.checks: list[dict[str, Any]] = []
        self.sizes: dict[str, int] = {}
        self.exposed: dict[str, list[str]] = {}
        self._last_write = 0.0

    async def call(self, tool: str, write: bool = False, **args: Any) -> Any:
        if self.instance and tool != "list_instances":
            args.setdefault("instance", self.instance)
        if write and self.pace:
            wait = self.pace - (time.monotonic() - self._last_write)
            if wait > 0:
                await asyncio.sleep(wait)
        try:
            data = await self.caller(tool, **{k: v for k, v in args.items() if v is not None})
        finally:
            if write:
                self._last_write = time.monotonic()
        self.sizes[tool] = max(self.sizes.get(tool, 0), len(json.dumps(data, default=str)))
        keys = exposed(data)
        if keys:
            self.exposed[tool] = sorted(set(self.exposed.get(tool, [])) | keys)
        return data

    async def refusal(self, tool: str, write: bool = False, **args: Any) -> str | None:
        """The text of the refusal, or None when the call went through."""
        try:
            await self.call(tool, write=write, **args)
        except Refused as exc:
            return str(exc)
        return None

    def check(self, name: str, ok: bool, detail: Any = "") -> bool:
        text = _EMAIL.sub("<email>", str(detail))[:240]
        self.checks.append({"check": name, "ok": bool(ok), "detail": text})
        self.say(("  ok    " if ok else "  FAIL  ") + name + (f" :: {text}" if text and not ok else ""))
        return bool(ok)

    async def read(self, tool: str, what: str, test: Callable[[Any], bool] = lambda data: True, **args: Any) -> Any:
        """Call a reading tool and note whether it answered as expected. None when it did not answer."""
        try:
            data = await self.call(tool, **args)
        except Refused as exc:
            self.check(f"{tool}: {what}", False, exc)
            return None
        try:
            passed = bool(test(data))
        except (AttributeError, KeyError, IndexError, TypeError) as exc:
            passed = False
            self.say(f"        ({type(exc).__name__} while looking at the answer of {tool})")
        self.check(f"{tool}: {what}", passed)
        return data

    @property
    def failed(self) -> int:
        return sum(1 for c in self.checks if not c["ok"])


async def read_pass(run: Run) -> None:
    """Every reading tool, once. Changes nothing."""
    await run.read("list_instances", "an instance is online", lambda d: bool(d.get("instances")))
    said = await run.refusal("list_instances", no_such_argument=True)
    run.check("an argument a tool does not have is refused, not dropped", "has no argument" in (said or ""),
              said or "the call went through")
    listing = await run.read("list_task_groups", "the task groups, without their webhooks",
                             lambda d: isinstance(d.get("groups"), list))
    await run.read("list_task_groups", "what is running, in one call",
                   lambda d: isinstance(d.get("groups"), list) and "runningGroups" in d, only_running=True)
    await run.read("list_harvesters", "the Shape harvesters, if the instance has any",
                   lambda d: isinstance(d.get("harvesters"), list) and "bySite" in d)
    groups = (listing or {}).get("groups") or []
    busy = next((g for g in groups if g.get("taskCount")), None)
    if busy:
        page = await run.read("list_tasks", "a page of summary rows, no settings in them",
                              lambda d: not any("details" in t for t in d.get("tasks") or []), group=busy["id"], limit=5)
        tasks = (page or {}).get("tasks") or []
        if tasks:
            await run.read("get_task", "the full settings of one task", lambda d: isinstance(d.get("details"), dict),
                           task_id=tasks[0]["id"])
            await run.read("task_log", "the last lines of one task", lambda d: isinstance(d.get("lines"), list),
                           task_id=tasks[0]["id"], limit=5)
        await run.read("group_statuses", "totals and a capped list", lambda d: "running" in d, group=busy["id"], limit=5)
        await run.read("group_log_summary", "a summary of the group's logs", lambda d: isinstance(d, dict), group=busy["id"])
    else:
        run.say("        (no task group with tasks: list_tasks, get_task, task_log, group_statuses, group_log_summary not called)")
    sites = await run.read("site_schema", "the sites of the instance", lambda d: bool(d.get("sites")))
    first = ((sites or {}).get("sites") or [None])[0]
    if first:
        summary = await run.read("site_schema", "one site: its modes, summarised",
                                 lambda d: bool(d.get("modes")) and "taskParams" not in json.dumps(d), site=first)
        mode = next(iter((summary or {}).get("modes") or {}), None)
        if mode:
            await run.read("site_schema", "one mode: every field says how to write it",
                           lambda d: all(f.get("sendAs") for f in d["taskParams"]), site=first, mode=mode)
    await run.read("list_proxy_groups", "ids and names", lambda d: isinstance(d.get("proxyGroups"), list))
    profiles = await run.read("list_profile_groups", "the groups, with counts in place of the profiles",
                              lambda d: all(isinstance(g.get("profiles"), int) for g in d["profileGroups"]))
    pool = next((g for g in (profiles or {}).get("profileGroups") or [] if g.get("profiles")), None)
    if pool:
        await run.read("list_profile_groups", "one group, a page at a time, each profile with its ref",
                       lambda d: len(d["profiles"]) <= 5 and all(p.get("ref") for p in d["profiles"]), group=pool["id"], limit=5)
    accounts = await run.read("list_account_groups", "the groups, with counts in place of the accounts",
                              lambda d: all(isinstance(g.get("accounts"), int) for g in d["accountGroups"]))
    pool = next((g for g in (accounts or {}).get("accountGroups") or [] if g.get("accounts")), None)
    if pool:
        await run.read("list_account_groups", "one group, a page at a time", lambda d: len(d["accounts"]) <= 5,
                       group=pool["id"], limit=5)
    tags = await run.read("list_tag_groups", "the tag groups", lambda d: isinstance(d, dict))
    tag_group = next((g for value in (tags or {}).values() if isinstance(value, list) for g in value
                      if isinstance(g, dict) and g.get("id")), None)
    if tag_group:
        await run.read("tag_group_products", "the products of one tag group", lambda d: isinstance(d, dict), group=tag_group["id"])
    await run.read("list_orders", "a page of checkouts", lambda d: isinstance(d, dict), limit=5)
    await run.read("orders_summary", "checkout and decline totals", lambda d: isinstance(d, dict))
    await run.read("list_declines", "a page of declines", lambda d: isinstance(d, dict), limit=5)
    await run.read("list_backups", "the backups", lambda d: isinstance(d, dict))
    await run.read("check_update", "whether an update waits", lambda d: isinstance(d, dict))
    largest = max(run.sizes.items(), key=lambda kv: kv[1], default=("", 0))
    run.check(f"no answer is larger than a model can read ({TOO_LARGE:,} characters)", largest[1] < TOO_LARGE,
              f"{largest[0]}: {largest[1]:,} characters")
    run.check("no answer shows a webhook, a password, a cookie, a card or a token", not run.exposed,
              "; ".join(f"{tool}: {', '.join(keys)}" for tool, keys in run.exposed.items()))


async def _references(run: Run) -> tuple[str | None, str | None, dict[str, str]]:
    """A profile, a proxy group and one account per site to reference from scratch tasks."""
    groups = (await run.call("list_profile_groups")).get("profileGroups") or []
    pool = next((g for g in groups if g.get("profiles")), None)
    profile = (await run.call("list_profile_groups", group=pool["id"], limit=1))["profiles"][0]["ref"] if pool else None
    proxies = (await run.call("list_proxy_groups")).get("proxyGroups") or []
    accounts: dict[str, str] = {}
    for g in (await run.call("list_account_groups")).get("accountGroups") or []:
        if g.get("accounts") and g.get("site") not in accounts:
            accounts[g["site"]] = (await run.call("list_account_groups", group=g["id"], limit=1))["accounts"][0]["id"]
    return profile, (proxies[0]["id"] if proxies else None), accounts


async def cleanup(run: Run, name: str, state: Path) -> int:
    """Delete the scratch groups a run left behind: only ones named `name` whose id the run wrote down."""
    kept = json.loads(state.read_text()).get("groups", []) if state.exists() else []
    there = {g["id"]: g for g in (await run.call("list_task_groups")).get("groups") or []}
    gone = 0
    for gid in kept:
        if there.get(gid, {}).get("name") == name:
            await run.call("delete_task_group", write=True, group=gid, confirm=True)
            gone += 1
    state.write_text(json.dumps({"groups": []}))
    run.say(f"deleted {gone} scratch group(s) left behind")
    return gone


async def write_pass(run: Run, sites: list[str] | None, name: str, state: Path) -> dict[str, Any]:
    """Per site a scratch group; per mode one stopped task: created, read back, edited, read back. Then
    one task deleted, then the group. `sites=None` means every site of the instance."""
    groups = (await run.call("list_task_groups")).get("groups") or []
    if any(g.get("name") == name for g in groups):
        raise SystemExit(f"A task group named {name} already exists: nothing was changed. Run with --cleanup if a "
                         "run of this check left it behind, or pick another --name.")
    listed = (await run.call("site_schema")).get("sites") or []
    chosen = listed if sites is None else [next((s for s in listed if s.lower() == want.lower()), want) for want in sites]
    profile, proxy, accounts = await _references(run)
    run.say(f"sites: {len(chosen)} | a profile to reference: {bool(profile)} | a proxy group: {bool(proxy)} | "
            f"sites with an account: {len(accounts)}")
    results: dict[str, Any] = {}
    made: list[str] = []
    refusals_checked = False
    for number, site in enumerate(chosen, 1):
        gid = None
        try:
            modes = (await run.call("site_schema", site=site))["modes"]
            await run.call("create_task_group", write=True, name=name, site=site)
            gid = next(g["id"] for g in (await run.call("list_task_groups", site=site))["groups"] if g.get("name") == name)
            made.append(gid)
            state.write_text(json.dumps({"groups": made}))
            first_task = None
            for mode in modes:
                row = results.setdefault(f"{site}/{mode}", {})
                spec = await run.call("site_schema", site=site, mode=mode)
                params, ui = spec.get("taskParams") or [], spec.get("uiParams") or {}
                details = settings_for(spec, accounts.get(site))
                needs = {key for key, value in ui.items() if (value or {}).get("required")}
                given = dict(group=gid, mode=mode, details=details,
                             profile_ids=[profile] if "profile" in needs and profile else None,
                             checkout_set_id=proxy if "checkoutSet" in needs else None,
                             monitor_set_id=proxy if "monitorSet" in needs else None)
                try:
                    expected, _ = fields.shape({"taskParams": params}, details)
                    try:
                        created = await run.call("create_tasks", write=True, **given)
                    except Refused as exc:      # some modes want a profile although their schema does not say so
                        if not (profile and given["profile_ids"] is None and "requires a profile" in str(exc)):
                            raise
                        created = await run.call("create_tasks", write=True, **{**given, "profile_ids": [profile]})
                except (Refused, fields.FieldProblems) as exc:
                    row.update(created=False, reason=_EMAIL.sub("<email>", str(exc))[:300])
                    continue
                ids = created.get("ids") or []
                row["created"] = bool(ids)
                if not ids:
                    row["reason"] = "created, but the answer holds no id"
                    continue
                first_task = first_task or ids[0]
                stored = (await run.call("get_task", task_id=ids[0])).get("details") or {}
                row["fields"] = {key: verdict(value, stored.get(key)) for key, value in expected.items()}
                change = _one_edit(params)
                if change:
                    try:
                        await run.call("edit_tasks", write=True, task_ids=[ids[0]], details={change[0]: change[1]})
                        after = (await run.call("get_task", task_id=ids[0])).get("details") or {}
                        row["edit"] = "held" if verdict(change[2], after.get(change[0])) == "same" else "NOT HELD"
                    except Refused as exc:
                        row["edit"] = "REFUSED " + _EMAIL.sub("<email>", str(exc))[:200]
                if not refusals_checked:
                    refusals_checked = True
                    text = await run.refusal("create_tasks", write=True, group=gid, mode=mode,
                                             details={**details, "zzNoSuchField": 1})
                    run.check("a field name the mode does not have is refused before anything is sent",
                              bool(text) and "Nothing was sent" in text, text or "it went through")
                    text = await run.refusal("create_tasks", write=True, group=gid, mode=mode, details=details,
                                             profile_ids=["zz-no-such-group:zz-no-such-profile"])
                    run.check("a profile that is not on the instance is refused before anything is sent",
                              bool(text) and "Nothing was sent" in text, text or "it went through")
                    text = await run.refusal("create_tasks", write=True, group=gid, mode=mode, details=details,
                                             checkout_set_id="zz-no-such-proxy-group")
                    run.check("a proxy group that is not on the instance is refused before anything is sent",
                              bool(text) and "Nothing was sent" in text, text or "it went through")
            if first_task:
                preview = await run.call("delete_tasks", group=gid, task_ids=[first_task])
                await run.call("delete_tasks", write=True, group=gid, task_ids=[first_task], confirm=True)
                left = [t["id"] for t in (await run.call("list_tasks", group=gid, limit=500)).get("tasks") or []]
                results.setdefault(f"{site}/*", {})["delete"] = (
                    "previewed, then gone" if preview.get("confirm_required") and first_task not in left else "NOT AS EXPECTED")
        except Refused as exc:
            results.setdefault(f"{site}/*", {})["reason"] = _EMAIL.sub("<email>", str(exc))[:300]
        finally:
            if gid:
                try:
                    await run.call("delete_task_group", write=True, group=gid, confirm=True)
                    made.remove(gid)
                    state.write_text(json.dumps({"groups": made}))
                except Refused as exc:
                    results.setdefault(f"{site}/*", {})["cleanup"] = "FAILED " + str(exc)[:200]
            done = [r for key, r in results.items() if key.startswith(f"{site}/") and not key.endswith("/*")]
            run.say(f"[{number}/{len(chosen)}] {site}: {sum(1 for r in done if r.get('created'))} of {len(done)} modes created")
    left = [g["id"] for g in (await run.call("list_task_groups")).get("groups") or [] if g.get("name") == name]
    run.check("no scratch group is left on the instance", not left, f"{len(left)} left: run with --cleanup")
    summarise(run, results)
    return results


def summarise(run: Run, results: dict[str, Any]) -> None:
    rows = {key: r for key, r in results.items() if not key.endswith("/*")}
    made = [r for r in rows.values() if r.get("created")]
    values = [v for r in made for v in (r.get("fields") or {}).values()]
    edits = [r["edit"] for r in made if "edit" in r]
    wrong = sorted(f"{key}.{name} {v}" for key, r in rows.items() for name, v in (r.get("fields") or {}).items() if v.isupper())
    run.check(f"every value comes back as sent ({len(values)} values over {len(made)} modes)", not wrong, "; ".join(wrong[:12]))
    lost = sorted(f"{key}: {r['edit']}" for key, r in rows.items() if r.get("edit", "held") != "held")
    run.check(f"every edit is held ({len(edits)} edits)", not lost, "; ".join(lost[:12]))
    odd = sorted(key for key, r in results.items() if key.endswith("/*") and (r.get("delete", "previewed, then gone") != "previewed, then gone" or "cleanup" in r))
    run.check("deleting previews first and then deletes", not odd, ", ".join(odd[:12]))
    refused = {key: r.get("reason", "") for key, r in results.items() if r.get("created") is False or (key.endswith("/*") and "reason" in r)}
    if refused:
        run.say(f"not checked, because the app or the connector refused ({len(refused)}):")
        for key, reason in sorted(refused.items()):
            run.say(f"        {key}: {reason[:160]}")


def _stdio_caller(session: Any) -> Caller:
    async def caller(tool: str, **args: Any) -> Any:
        result = await session.call_tool(tool, args, read_timeout_seconds=90)
        text = "".join(getattr(part, "text", "") for part in (result.content or []))
        if getattr(result, "is_error", None) or getattr(result, "isError", None):     # the SDK's name, and the wire's
            raise Refused(text[:500])
        data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
        if data is None:
            try:
                data = json.loads(text) if text else {}
            except ValueError:
                raise Refused(f"the answer of {tool} was not JSON") from None
        return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data
    return caller


async def _main(args: argparse.Namespace) -> int:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    results_file = Path(args.results)
    state = results_file.with_suffix(".state.json")
    server = StdioServerParameters(command=sys.executable, args=["-c", "from stellar_aio_mcp.server import main; main()"],
                                   env=dict(os.environ))
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        run = Run(_stdio_caller(session), instance=args.instance)
        if args.cleanup:
            await cleanup(run, args.name, state)
            return 0
        unmarked = [t.name for t in tools if not any(
            getattr(t.annotations, hint, None) is not None for hint in ("read_only_hint", "readOnlyHint", "destructive_hint", "destructiveHint"))]
        run.check(f"every one of the {len(tools)} tools says whether it reads, writes or deletes", not unmarked, ", ".join(unmarked))
        await read_pass(run)
        results: dict[str, Any] = {}
        if args.write:
            results = await write_pass(run, None if args.all_sites else args.sites.split(","), args.name, state)
        results_file.write_text(json.dumps({"checks": run.checks, "modes": results, "largestAnswer": run.sizes}, indent=1))
        print(f"\n{len(run.checks)} checks, {run.failed} failed. Details: {results_file}")
        return 1 if run.failed else 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="stellar-aio-mcp-check", description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="also create, read back, edit and delete stopped scratch tasks")
    parser.add_argument("--sites", help="with --write: the sites to go through, comma separated")
    parser.add_argument("--all-sites", action="store_true", help="with --write: every site of the instance")
    parser.add_argument("--name", default=SCRATCH, help=f"name of the scratch task groups (default {SCRATCH})")
    parser.add_argument("--instance", help="instance id or alias, when more than one is online")
    parser.add_argument("--results", default="stellar-aio-mcp-check.json", help="where the details are written")
    parser.add_argument("--cleanup", action="store_true", help="delete scratch groups a run that died left behind")
    args = parser.parse_args()
    if args.write and not (args.sites or args.all_sites):
        parser.error("--write needs --sites A,B or --all-sites")
    try:
        raise SystemExit(asyncio.run(_main(args)))
    except Refused as exc:      # a tool the check cannot go on without did not answer
        raise SystemExit(f"Stopped: {_EMAIL.sub('<email>', str(exc))[:300]}") from None


if __name__ == "__main__":
    main()
