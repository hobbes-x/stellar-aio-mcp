"""MCP connector for the Stellar AIO Public API.

Runs over stdio:  uvx stellar-aio-mcp   (or, from a checkout:  uv run stellar-aio-mcp)

Environment:
  STELLAR_API_KEY       The API key. Wins over the two below.
  STELLAR_ENV_FILE      A file of STELLAR_... = value lines (for example the key), read at the first tool
                        call. Keep it outside any repository and readable by you only (chmod 600).
                        Variables already set in the environment win over the file.
  STELLAR_API_KEY_REF   1Password reference of the key (op://Vault/item/credential). Read once with the
                        1Password CLI, on the first tool call, straight into memory.
  STELLAR_TIMEZONE      Optional zone for times shown and for times given without one, e.g.
                        America/New_York. Default: this computer's zone.
  STELLAR_INSTANCES     Optional names for instances: "office=<instance id>,server=<instance id>".

The key never appears in a tool result or an error. Task-group webhooks (they hold webhook URLs) are
stripped from every answer.
"""
from __future__ import annotations

import asyncio
import difflib
import functools
import inspect
import os
import re
import subprocess
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from stellar_aio.client import StellarClient, StellarError

from . import fields

INSTRUCTIONS = """Controls Stellar AIO desktop apps ("instances") through Stellar's Public API.
Every call is relayed to a running app; a closed app is not listed. Start with list_instances.
`instance` is optional when exactly one instance is online. Groups can be given by id, by exact name,
or as "Site/name" when several sites have a group of that name.
Times in arguments are epoch milliseconds or ISO 8601 (no zone = local time). Starting tasks can spend
money; deleting, replacing, clearing cookies and installing updates need confirm=true and show a
preview without it. After an instance_timeout on a write, read the state before repeating it.
A task's settings (`details`) are checked against the site's schema before they are sent: read
site_schema(site, mode) first, it says how to write each field (`sendAs`). The profiles, accounts
and proxy groups a task refers to are checked too: one that is not on the instance is refused.
An instance can hold thousands of profiles and accounts: list_profile_groups and
list_account_groups give the groups first, then one group a page at a time.
For "what is running?" call list_task_groups(only_running=true) instead of asking for the statuses
of every group. After a start, group_statuses(wait_seconds=10) shows what the tasks say by then.
Some sites need a Shape harvester (Stellar's guide names Target, Bandai and SportChekCa). The
app's Shape harvesters are tasks too: list_harvesters shows each one, the site it serves and
whether it runs; start_tasks and stop_tasks start and stop one, edit_tasks changes its browser,
cookies per task or proxy group. Before starting tasks that sign in or check out on such a site,
see that a harvester for it runs: start_tasks and restart_tasks start the tasks all the same, and
say under `hints` when none does. Without one a task waits ("Waiting for Shape Cookies"; a few
seconds of that are normal); with cookies the site refuses it retries ("Shape Ban"). The status
tools say so under `hints`. Captcha harvesters are not in the API: ask the user about those."""

_ARGUMENTS: dict[str, tuple[str, ...]] = {}      # tool name -> the arguments it has


class _Server(MCPServer):
    """Refuses an argument a tool does not have. The SDK drops it without a word, and the caller
    would believe that a filter or a setting it asked for was applied (tested: `list_tasks` given
    `mode` returned every task of the group)."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        known = _ARGUMENTS.get(name)
        unknown = [a for a in arguments or {} if a not in known] if known is not None else []
        if unknown:
            near = [m for a in unknown for m in difflib.get_close_matches(a, known, n=1, cutoff=0.6)]
            hint = f" Did you mean {', '.join(near)}?" if near else ""
            takes = f"Its arguments: {', '.join(known)}." if known else "It takes no arguments."
            raise ToolError(f"{name} has no argument {', '.join(repr(a) for a in unknown)}.{hint} {takes} Nothing was done.")
        return await super().call_tool(name, arguments, context)


mcp = _Server("stellar", instructions=INSTRUCTIONS, log_level="WARNING")

_client: StellarClient | None = None
_key: str | None = None
_instances_cache: tuple[float, list[dict[str, Any]]] | None = None
_schema_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_refs_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
EDIT_CHECK = 25        # tasks whose mode is read before an edit of their settings
REFS_FOR = 60.0        # seconds the profile, account and proxy groups are kept for checking references
PAGE_MAX = 500         # most profiles or accounts in one answer
TAG_KEYS = ("sku", "title", "maxPrice", "offerId", "qty")


# ---- key and client --------------------------------------------------------------------------
def _read_env_file() -> None:
    """Take STELLAR_* settings from the file named in STELLAR_ENV_FILE; the environment wins."""
    path = os.environ.get("STELLAR_ENV_FILE", "").strip()
    if not path:
        return
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        raise ToolError(f"Could not read STELLAR_ENV_FILE ({type(exc).__name__}).") from None
    for line in lines:
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if sep and name.startswith("STELLAR_") and name not in os.environ:
            os.environ[name] = value


def _load_key() -> str:
    global _key
    if _key:
        return _key
    _read_env_file()
    key = os.environ.get("STELLAR_API_KEY", "").strip()
    if not key:
        ref = os.environ.get("STELLAR_API_KEY_REF", "").strip()
        if not ref:
            raise ToolError("No Stellar key configured: set STELLAR_API_KEY, STELLAR_ENV_FILE, or STELLAR_API_KEY_REF "
                            "(a 1Password reference).")
        try:
            done = subprocess.run(["op", "read", "-n", ref], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ToolError(f"Could not read the Stellar key from 1Password ({type(exc).__name__}). "
                            "Approve the 1Password prompt and try again.") from None
        if done.returncode != 0 or not done.stdout.strip():
            raise ToolError(f"Could not read the Stellar key from 1Password (op exit {done.returncode}). "
                            "Unlock 1Password, approve the prompt and try again.")
        key = done.stdout.strip()
    _key = key
    return key


def client() -> StellarClient:
    global _client
    if _client is None:
        _load_key()  # now, so a missing key is reported at once and the env file is read first
        _client = StellarClient(_load_key)
    return _client


def _tool(*, read_only: bool = False, destructive: bool = False, title: str | None = None):
    """Register a tool and turn API errors into short, key-free messages."""

    def register(fn: Callable[..., Awaitable[Any]]):
        @functools.wraps(fn)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except StellarError as err:
                text = f"{err.code}: {err.message}".rstrip(": ")
                raise ToolError(f"{text}. {err.hint}".strip()) from None

        annotations = ToolAnnotations(
            title=title,
            readOnlyHint=read_only,
            destructiveHint=destructive,
            idempotentHint=read_only,
            openWorldHint=True,
        )
        mcp.tool(annotations=annotations)(wrapped)
        _ARGUMENTS[fn.__name__] = tuple(inspect.signature(fn).parameters)
        return wrapped

    return register


# ---- helpers ---------------------------------------------------------------------------------
def _aliases() -> dict[str, str]:
    out: dict[str, str] = {}
    for part in os.environ.get("STELLAR_INSTANCES", "").split(","):
        name, _, ident = part.strip().partition("=")
        if name and ident:
            out[name.strip().lower()] = ident.strip()
    return out


async def _online() -> list[dict[str, Any]]:
    global _instances_cache
    now = time.monotonic()
    if _instances_cache and now - _instances_cache[0] < 20:
        return _instances_cache[1]
    rows = await client().instances()
    _instances_cache = (now, rows)
    return rows


async def _instance(name: str | None) -> str:
    rows = await _online()
    aliases = _aliases()
    names = {ident: alias for alias, ident in aliases.items()}
    if name:
        ident = aliases.get(name.strip().lower(), name.strip())
        row = next((r for r in rows if r.get("id") == ident), None)
        if row is None:
            known = ", ".join(sorted(names.get(r["id"], r["id"]) for r in rows)) or "none"
            raise ToolError(f"Instance '{name}' is not online (the app is closed or signed out). Online now: {known}.")
        if not row.get("apiEnabled"):
            raise ToolError(f"Instance '{name}' is online but Allow Public API is off there.")
        return ident
    usable = [r for r in rows if r.get("online", True) and r.get("apiEnabled")]
    if len(usable) == 1:
        return usable[0]["id"]
    if not usable:
        raise ToolError("No instance is online with Allow Public API on. Open Stellar on a host and switch it on.")
    known = ", ".join(sorted(names.get(r["id"], r["id"]) for r in usable))
    raise ToolError(f"{len(usable)} instances are online; say which one with `instance`: {known}.")


def _pick(rows: list[dict[str, Any]], wanted: str, kind: str) -> dict[str, Any]:
    """Find a group by id, or by exact name (case does not matter)."""
    wanted = wanted.strip()
    for row in rows:
        if row.get("id") == wanted:
            return row
    def by_name(name: str, site: str | None = None) -> list[dict[str, Any]]:
        return [r for r in rows if str(r.get("name", "")).strip().lower() == name.strip().lower()
                and (site is None or str(r.get("site") or "").lower() == site.strip().lower())]

    named = by_name(wanted)
    if not named and "/" in wanted:  # "Site/name", for names that several sites use
        site, _, name = wanted.partition("/")
        named = by_name(name, site)
    if len(named) == 1:
        return named[0]
    if len(named) > 1:
        choices = ", ".join(f"{r['id']} ({r.get('site') or 'any site'})" for r in named)
        raise ToolError(f"{len(named)} {kind}s are named '{wanted}'. Use an id or \"Site/name\": {choices}.")
    names = ", ".join(sorted(str(r.get("name")) for r in rows)[:40]) or "none"
    raise ToolError(f"No {kind} '{wanted}'. There: {names}.")


async def _task_group(instance: str, group: str) -> dict[str, Any]:
    return _pick(await client().task_groups(instance), group, "task group")


async def _tag_group(instance: str, group: str) -> dict[str, Any]:
    return _pick(await client().tag_groups(instance), group, "tag group")


def _zone() -> ZoneInfo | None:
    """The zone named in STELLAR_TIMEZONE, or None for this computer's own zone."""
    name = os.environ.get("STELLAR_TIMEZONE", "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ToolError(f"STELLAR_TIMEZONE '{name}' is not a time zone name. Example: America/New_York.") from None


def _ms(value: int | str | None) -> int | None:
    """Epoch milliseconds from an int, a digit string or ISO 8601 (no zone = local time)."""
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise ToolError(f"'{value}' is not a time. Use epoch milliseconds or ISO 8601, e.g. 2027-01-15T09:30.") from None
    if moment.tzinfo is None:
        zone = _zone()
        moment = moment.replace(tzinfo=zone) if zone else moment.astimezone()
    return int(moment.timestamp() * 1000)


def _when(ms: Any) -> str | None:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone(_zone()).strftime("%Y-%m-%d %H:%M:%S %Z")


def _with_time(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    out = dict(row)
    for key in keys:
        text = _when(row.get(key))
        if text:
            out[key + "Local"] = text
    return out


def _group_row(group: dict[str, Any]) -> dict[str, Any]:
    # `webhooks` holds webhook URLs, which are credentials: never pass them on.
    return {k: group.get(k) for k in ("id", "name", "site", "taskCount") if k in group}


_SECRET_FIELD = re.compile(r"password|passcode|secret|token|cvv|cvc|^sessionid$", re.IGNORECASE)


def _mask_details(task: dict[str, Any]) -> dict[str, Any]:
    """A task's settings can hold a password (account-making modes) or a session: never pass those on.
    A yes/no switch is shown as it is, whatever its name: "Reset Invalid Password" hides nothing."""
    details = task.get("details")
    if not isinstance(details, dict):
        return task
    masked = {k: ("<hidden>" if _SECRET_FIELD.search(k) and v not in ("", None) and not isinstance(v, bool) else v)
              for k, v in details.items()}
    return {**task, "details": masked}


async def _schema(inst: str, site: str) -> dict[str, Any]:
    """A site's schema, kept for five minutes: it only changes with the app's version."""
    key = (inst, site.strip().lower())
    hit = _schema_cache.get(key)
    if hit and time.monotonic() - hit[0] < 300:
        return hit[1]
    data = await client().site_schema(inst, site)
    _schema_cache[key] = (time.monotonic(), data)
    return data


async def _listed(inst: str, what: str, *, fresh: bool = False) -> list[dict[str, Any]]:
    """The instance's profile, account or proxy groups (`what` names the client's method), kept for
    a minute: checking a reference should not fetch thousands of profiles each time."""
    hit = _refs_cache.get((inst, what))
    if hit and not fresh and time.monotonic() - hit[0] < REFS_FOR:
        return hit[1]
    rows = await getattr(client(), what)(inst)
    _refs_cache[(inst, what)] = (time.monotonic(), rows)
    return rows


async def _absent(inst: str, what: str, missing: Callable[[list[dict[str, Any]]], list[str]]) -> list[str]:
    """What `missing` still does not find after a fresh look: the kept copy can be a minute old,
    and something just added in the app must not be refused."""
    kept = (inst, what) in _refs_cache
    absent = missing(await _listed(inst, what))
    if absent and kept:
        absent = missing(await _listed(inst, what, fresh=True))
    return absent


def _some(items: list[str], most: int = 5) -> str:
    return ", ".join(items[:most]) + (f" and {len(items) - most} more" if len(items) > most else "")


async def _check_profiles(inst: str, refs: list[str]) -> None:
    """Refuse a profile that is not on the instance: the API stores any id, and the task would
    then start without the profile that was meant."""
    wrong = [str(r) for r in refs if not isinstance(r, str) or r.count(":") != 1 or not all(part.strip() for part in r.split(":"))]
    if wrong:
        raise ToolError(f"Nothing was sent. A profile is written <profileGroupId>:<profileId>, not {_some(wrong)}. "
                        "list_profile_groups(group) gives each profile's `ref` in that form.")

    def missing(groups: list[dict[str, Any]]) -> list[str]:
        index = {g.get("id"): {p.get("id") for p in g.get("profiles") or []} for g in groups}
        return [r for r in refs if r.split(":")[1] not in index.get(r.split(":")[0], ())]

    absent = await _absent(inst, "profile_groups", missing)
    if absent:
        raise ToolError(f"Nothing was sent. No such profile on the instance: {_some(absent)}. "
                        "list_profile_groups(group) gives each profile's `ref`.")


async def _proxy_group(inst: str, value: str | None, what: str) -> str | None:
    """A proxy group given by id or by exact name, as its id. None passes, and so does "", which
    takes the proxy group off a task. One that is not on the instance is refused: the API stores any id."""
    if value is None or not str(value).strip():
        return value
    try:
        return _pick(await _listed(inst, "proxy_groups"), value, "proxy group")["id"]
    except ToolError:
        try:
            return _pick(await _listed(inst, "proxy_groups", fresh=True), value, "proxy group")["id"]
        except ToolError as exc:
            raise ToolError(f"Nothing was sent. {what}: {exc}") from None


async def _check_accounts(inst: str, ids: list[Any], site: str | None) -> list[str]:
    """Refuse an account that is not on the instance; notes for what could not be checked. A key
    without the `accounts` scope cannot list accounts: the ids are then sent as given."""
    ids = [i for i in ids if isinstance(i, str) and i.strip()]
    if not ids:
        return []

    def owners(groups: list[dict[str, Any]]) -> dict[Any, dict[str, Any]]:
        return {a.get("id"): g for g in groups for a in g.get("accounts") or []}

    def missing(groups: list[dict[str, Any]]) -> list[str]:
        known = owners(groups)
        return [i for i in ids if i not in known]

    try:
        absent = await _absent(inst, "account_groups", missing)
        index = owners(await _listed(inst, "account_groups"))
    except StellarError as err:
        return [f"the accounts could not be checked ({err.code}): sent as given"]
    if absent:
        raise ToolError(f"Nothing was sent. No such account on the instance: {_some(absent)}. "
                        "list_account_groups(group) gives the ids.")
    elsewhere = sorted({str(index[i].get("site")) for i in ids if site and str(index[i].get("site") or "").lower() != site.lower()})
    return [f"an account given is kept under {_some(elsewhere)}, and the task is for {site}"] if elsewhere else []


def _price(value: Any) -> int | float:
    number = fields._number(value)
    if number <= 0:
        raise ValueError("must be more than 0")
    return number


def _quantity(value: Any) -> int:
    number = fields._number(value)
    if number != int(number) or number < 1:
        raise ValueError("must be a whole number, 1 or more")
    return int(number)


def _tag_products(products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Products of a tag group as the API takes them: `sku` as text, `maxPrice` and `qty` as
    numbers. The API refuses "25" for a price, 5 for a sku, and any key it does not know."""
    if not products:
        raise ToolError("Every product needs a sku.")
    forms: tuple[tuple[str, Callable[[Any], Any]], ...] = (
        ("sku", fields._text), ("title", fields._text), ("offerId", fields._text), ("maxPrice", _price), ("qty", _quantity))
    out, problems = [], []
    for n, product in enumerate(products, 1):
        if not isinstance(product, dict):
            problems.append(f"product {n} must be an object with a sku")
            continue
        unknown = [k for k in product if k not in TAG_KEYS]
        if unknown:
            problems.append(f"product {n} has no key {', '.join(repr(k) for k in unknown)}. Its keys: {', '.join(TAG_KEYS)}")
            continue
        if product.get("sku") is None or not str(product.get("sku")).strip():
            problems.append(f"product {n} needs a sku")
            continue
        row: dict[str, Any] = {}
        bad = []
        for key, form in forms:
            if product.get(key) in (None, ""):
                continue
            try:
                row[key] = form(product[key])
            except ValueError as exc:
                bad.append(f"{key} {exc}")
        if bad:
            problems.append(f"product {n}: " + ", ".join(bad))
            continue
        row["sku"] = row["sku"].strip()
        out.append(row)
    if problems:
        raise ToolError(("Every product needs a sku. " if any("needs a sku" in x for x in problems) else "")
                        + "Nothing was sent. " + " | ".join(problems[:10]))
    return out


def _page(rows: list[dict[str, Any]], q: str | None, keys: tuple[str, ...], limit: int, offset: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
    """`rows` filtered by `q` (text in any of `keys`), the page of them, where it starts, and how many follow."""
    if q and q.strip():
        needle = q.strip().lower()
        rows = [r for r in rows if any(needle in str(r.get(k) or "").lower() for k in keys)]
    offset = max(0, offset)
    shown = rows[offset: offset + max(1, min(limit, PAGE_MAX))]
    return rows, shown, offset, max(0, len(rows) - offset - len(shown))


async def _csv_notes(inst: str, site: str | None, mode: str, strict: bool) -> list[str]:
    """What to say about a `csv_list`. Refuses one for a mode that has no CSV list.

    Tested: for such a mode the API makes one task per line all the same, each a copy of the
    others, and uses nothing of the lines."""
    try:
        spec = ((await _schema(inst, site)).get("modes") or {}).get(mode) if site else None
    except StellarError:
        spec = None
    if spec is None:
        return ["csv_list: the mode's schema could not be read, so the lines were sent as given"]
    column_sets = [f.get("choices") or [] for f in spec.get("taskParams") or [] if f.get("type") == "bulk-csv"]
    if not column_sets:
        if strict:
            raise ToolError(f"Nothing was sent. Mode '{mode}' has no CSV list (no `bulk-csv` field in site_schema): the "
                            "app would make one identical task per line and use nothing of the lines. Call create_tasks "
                            "once per product instead.")
        return ["csv_list: this mode has no CSV list; the app makes one identical task per line"]
    columns = ";".join(str(c).removeprefix("dynamic.") for c in column_sets[0])
    return [f"csv_list: one task per line, made by the app from the columns {columns}; the lines were not checked "
            "here, so look at one of the tasks with get_task"]


async def _shape_details(inst: str, site: str | None, mode: str, details: dict[str, Any] | None, *,
                         strict: bool = True, creating: bool = True, own_mode: bool = False,
                         held: list[dict[str, Any]] | None = None) -> tuple[str, dict[str, Any] | None, list[str]]:
    """The mode as the schema spells it, `details` in the form the app stores, and notes on what
    was changed. Refuses (ToolError, nothing sent) a field name or a choice the mode does not have,
    and a value that cannot be what its field takes: the API would store all of those and the task
    would quietly not do what was meant. See fields.py.

    A `tags` field (for example Target's `inputList`) also gets its "tag:<tag group name or id>"
    entries turned into references to that tag group, so the task follows the group's products.

    `own_mode` says the mode is the one the tasks already have. The app keeps modes its schema no
    longer lists, and tasks of such a mode must stay editable. With no field list to look a change
    up in, it is checked against what there is (fields.shape_unlisted): the site's listed modes,
    and `held`, the settings of the tasks read before the edit. Without `held`, or with
    strict=False, it is sent as given, with a note. A mode the caller names (a new task, a change
    of mode) is refused when unlisted."""
    if not site:
        return mode, details, []
    try:
        data = await _schema(inst, site)
    except StellarError:
        return mode, details, ["the site's schema could not be read: sent as given, nothing was checked"]
    modes: dict[str, Any] = data.get("modes") or {}
    found = fields.find_mode(modes, mode)
    if found is None:
        if own_mode:
            head = f"mode '{mode}' of these tasks is not in the schema of {data.get('site', site)}: "
            if not strict or held is None:
                return mode, details, [head + "sent as given, nothing was checked"]
            try:
                shaped, notes, stand_ins = fields.shape_unlisted(modes, details, held, zone=_zone(),
                                                                 where=f"{data.get('site', site)}/{mode}")
            except fields.FieldProblems as exc:
                raise ToolError("Nothing was sent. " + " | ".join(exc.problems) + f". Mode '{mode}' of these tasks is "
                                f"not in the schema of {data.get('site', site)}, so the change was checked against the "
                                "site's listed modes and against what the tasks hold; strict=false sends it as "
                                "given.") from None
            for field in stand_ins:
                name = field.get("name")
                if field.get("type") == "tags" and isinstance(shaped.get(name), list):
                    shaped[name] = [await _tag_reference(inst, entry) for entry in shaped[name]]
            accounts = [shaped.get(f.get("name")) for f in stand_ins if f.get("type") == "account"]
            notes = notes + await _check_accounts(inst, accounts, str(data.get("site", site)))
            return mode, (shaped if shaped or details is not None else None), [head + note for note in notes[:1]] + notes[1:]
        if strict:
            raise ToolError(f"Site '{data.get('site', site)}' has no mode '{mode}'. Modes: {', '.join(modes)}. "
                            "Nothing was sent. (strict=false sends a mode the schema does not list.)")
        return mode, details, [f"mode '{mode}' is not in the schema: sent as given, nothing was checked"]
    spec = modes[found]
    try:
        shaped, notes = fields.shape(spec, details, strict=strict, fill_defaults=creating,
                                     where=f"{data.get('site', site)}/{found}", zone=_zone())
    except fields.FieldProblems as exc:
        raise ToolError("Nothing was sent. " + " | ".join(exc.problems) + ". site_schema(site, mode) shows every "
                        "field and how to write it; strict=false sends unknown names and choices, and a text its "
                        "field's pattern refuses, as given.") from None
    for field in spec.get("taskParams") or []:
        name = field.get("name")
        if field.get("type") == "tags" and isinstance(shaped.get(name), list):
            shaped[name] = [await _tag_reference(inst, entry) for entry in shaped[name]]
    if strict:
        held = [shaped.get(f.get("name")) for f in spec.get("taskParams") or [] if f.get("type") == "account"]
        notes = notes + await _check_accounts(inst, held, str(data.get("site", site)))
    return found, (shaped if shaped or details is not None else None), notes


def _is_tag_reference(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith("tag:")


async def _tag_reference(inst: str, entry: Any) -> Any:
    """ "tag:<name or id>" as the app stores a reference to a tag group; anything else unchanged."""
    if not _is_tag_reference(entry):
        return entry
    group = await _tag_group(inst, entry.strip()[4:].strip())
    return {"label": group.get("name"), "value": f"tag:{group['id']}"}


def _preview(what: str, **details: Any) -> dict[str, Any]:
    return {"done": False, "confirm_required": True, "would": what, **details,
            "next": "Nothing was changed. Call again with confirm=true to do it."}


# ---- read: instances, groups, tasks ----------------------------------------------------------
@_tool(read_only=True, title="List online Stellar instances")
async def list_instances() -> dict[str, Any]:
    """The Stellar apps running on the account right now, with versions and running-task counts."""
    global _instances_cache
    _instances_cache = None
    names = {ident: alias for alias, ident in _aliases().items()}
    rows = []
    for row in await _online():
        item = _with_time(row, "connectedAt")
        if row.get("id") in names:
            item["name"] = names[row["id"]]
        rows.append(item)
    return {"instances": rows, "count": len(rows)}


# The API allows a key 60 status reads a minute. A search for what is running takes at most this
# many, so that the calls that follow it (the statuses of the groups it found) are not kept waiting.
STATUS_READS = 50
# A status read takes the app about a second. Five at a time were measured to take two seconds
# where five in a row took six, so a search of fifty groups ends before an MCP client gives up.
STATUS_BATCH = 5


@_tool(read_only=True, title="List task groups")
async def list_task_groups(instance: str | None = None, site: str | None = None, only_running: bool = False,
                           after: str | None = None) -> dict[str, Any]:
    """Task groups of an instance: id, name, site and number of tasks. `site` keeps one site's groups.

    `only_running=true` answers "what is running?": only the groups with running tasks, each with
    how many run and what they say most often (and `hints` when they wait for a harvester; a
    running Shape harvester is itself listed, under the site `ShapeV2`). The API has no call for that, so the statuses of
    the groups are read, five at a time, until every running group is found. At most 50 groups
    are read in one call (the API allows 60 status reads a minute); when groups are left unread
    the answer says how many and gives the `after` to call again with."""
    inst = await _instance(instance)
    groups = [_group_row(g) for g in await client().task_groups(inst)]
    if site:
        groups = [g for g in groups if str(g.get("site") or "").lower() == site.strip().lower()]
    if only_running:
        return await _running_groups(inst, groups, whole=not site, after=after)
    if after:
        raise ToolError("`after` goes with only_running=true. Nothing was read.")
    return {"instance": inst, "groups": groups, "count": len(groups)}


async def _running_groups(inst: str, groups: list[dict[str, Any]], *, whole: bool, after: str | None) -> dict[str, Any]:
    """The groups that have running tasks. The instance says how many there are and not which, so
    the statuses of the groups are read one by one until that many are found."""
    global _instances_cache
    _instances_cache = None  # the counts of this moment, not of twenty seconds ago
    row = next((r for r in await _online() if r.get("id") == inst), {})
    said = row.get("runningGroups")
    out: dict[str, Any] = {"instance": inst, "runningTasks": row.get("runningTasks"), "runningGroups": said}
    if said == 0:
        return {**out, "groups": [], "count": 0, "groupsRead": 0}
    todo = [g for g in groups if g.get("taskCount") != 0]
    if after:
        ids = [g.get("id") for g in todo]
        if after not in ids:
            raise ToolError(f"No task group '{after}' among those to read. Give `after` as the last answer gave it. Nothing was read.")
        todo = todo[ids.index(after) + 1:]
    # Every running group is found once as many are found as the instance counts. That holds for a
    # search of the whole instance from its start; a search of one site, or one that goes on from
    # `after`, reads every group it is given.
    wanted = said if whole and not after and isinstance(said, int) else None
    found: list[dict[str, Any]] = []
    read, last, limited = 0, after, False
    left = list(todo)

    def complete() -> bool:
        return wanted is not None and len(found) >= wanted

    while left and read < STATUS_READS and not limited and not complete():
        batch = left[: min(STATUS_BATCH, STATUS_READS - read)]
        answers = await asyncio.gather(*(client().statuses(inst, g["id"]) for g in batch), return_exceptions=True)
        for group, rows in zip(batch, answers):
            if isinstance(rows, StellarError) and rows.code == "rate_limited":
                limited = True  # this group and those after it stay unread, whatever they answered
                break
            if isinstance(rows, StellarError) and rows.code == "not_found":
                rows = []  # a group deleted since the list was read is no reason to stop
            elif isinstance(rows, BaseException):
                raise rows
            left.pop(0)
            read, last = read + 1, group["id"]
            running = [r for r in rows if r.get("isRunning")]
            if running:
                counts = Counter((r.get("type") or "", r.get("message") or "") for r in running)
                hints = _waiting(running)
                found.append({**group, "running": len(running), **({"hints": hints} if hints else {}),
                              "byMessage": [{"type": t, "message": m, "tasks": n} for (t, m), n in counts.most_common(5)]})
    out.update(groups=found, count=len(found), groupsRead=read)
    if left and not complete():
        why = ("the API's limit of 60 status reads a minute was reached" if limited
               else f"one call reads at most {STATUS_READS} groups")
        again = f"Call again with after='{last}'" if last else "Call again"
        out.update(groupsNotRead=len(left), after=last,
                   next=f"{len(left)} groups were not read: {why}. {again}{' in a minute' if limited else ''} for the rest.")
    return out


# The Shape harvesters of the app's Harvesters tab are task groups of these two sites, which the
# app's list of sites leaves out. Seen on a real instance: ten groups of `ShapeV2`, one task each,
# two of them running and saying "Sufficient cookies available, waiting..." while a Target task
# that waited for Shape cookies was served ("Generating ATC Header" in the harvesters' logs).
HARVESTER_SITES = ("shapev2", "shape")


@_tool(read_only=True, title="List the Shape harvesters")
async def list_harvesters(instance: str | None = None, site: str | None = None) -> dict[str, Any]:
    """The Shape harvesters of an instance (the app's Harvesters tab, Shape Harvesters): for each
    one its group and task, the site it makes cookies for, its browser, cookies per task and proxy
    group, whether it runs and what it says. `site` keeps the harvesters of one site ("Target").

    A Shape harvester is a task: a task group of the site `ShapeV2` that holds one task, which the
    app's list of sites leaves out. So the task tools work on it, by the `task` id given here:
    start_tasks and stop_tasks start and stop it, edit_tasks changes its browser, its cookies per
    task or its proxy group (site_schema("ShapeV2", mode) names the fields), task_log reads what
    it did. A new harvester is made in the app: the API makes no task group for that site.
    Captcha harvesters are not in the API.

    One status read is spent on each harvester group (the API allows 60 a minute); at most 50
    groups are read."""
    inst = await _instance(instance)
    groups = [_group_row(g) for g in await client().task_groups(inst)
              if str(g.get("site") or "").lower() in HARVESTER_SITES and g.get("taskCount") != 0]
    todo, rows = groups[:STATUS_READS], []
    for start in range(0, len(todo), STATUS_BATCH):
        for found in await asyncio.gather(*(_harvesters_of(inst, g) for g in todo[start:start + STATUS_BATCH])):
            rows += found
    if site:
        rows = [r for r in rows if str(r.get("site") or "").lower() == site.strip().lower()]
    by_site: dict[str, dict[str, int]] = {}
    for r in rows:
        count = by_site.setdefault(str(r.get("site") or ""), {"harvesters": 0, "running": 0})
        count["harvesters"] += 1
        count["running"] += 1 if r.get("running") else 0
    out: dict[str, Any] = {"instance": inst, "harvesters": rows, "count": len(rows),
                           "running": sum(1 for r in rows if r.get("running")), "bySite": by_site}
    if len(groups) > len(todo):
        out["groupsNotRead"] = len(groups) - len(todo)
    return out


async def _harvesters_of(inst: str, group: dict[str, Any]) -> list[dict[str, Any]]:
    """One row for each task of a harvester group: what it is set to and what it says."""
    page, statuses = await asyncio.gather(client().tasks(inst, group["id"], limit=20), client().statuses(inst, group["id"]))
    said = {r.get("taskId"): r for r in statuses}
    rows = []
    for task in page.get("tasks", []):
        full = await client().task(inst, task["id"])
        details, status = full.get("details") or {}, said.get(task["id"]) or {}
        rows.append({
            "task": task["id"], "name": full.get("name"), "group": group["id"], "groupName": group.get("name"),
            "mode": full.get("mode"), "site": details.get("siteName"), "browser": details.get("shapeBrowser"),
            "cookiesPerTask": details.get("cookiesPerTask"), "cookieExpiration": details.get("cookieExpiration"),
            "proxyGroup": full.get("checkoutSet") or None, "running": bool(status.get("isRunning")),
            **({"type": status.get("type"), "message": status.get("message")} if status else {}),
        })
    return rows


@_tool(read_only=True, title="List the tasks of a group")
async def list_tasks(group: str, instance: str | None = None, q: str | None = None, limit: int = 50,
                     cursor: str | None = None) -> dict[str, Any]:
    """One page of a group's tasks (summary rows). `q` filters by text; pass `nextCursor` back as
    `cursor` for the next page. Use get_task for the full settings of one task."""
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    page = await client().tasks(inst, g["id"], q=q, limit=max(1, min(limit, 500)), cursor=cursor)
    return {"group": _group_row(page.get("group") or g), "total": page.get("total"),
            "tasks": page.get("tasks", []), "nextCursor": page.get("nextCursor")}


@_tool(read_only=True, title="Get a task")
async def get_task(task_id: str, instance: str | None = None) -> dict[str, Any]:
    """Full settings of one task, including its `details` fields. Passwords and sessions kept in a
    task's settings are shown as "<hidden>"."""
    inst = await _instance(instance)
    return _mask_details(await client().task(inst, task_id))


MAX_WAIT = 30  # seconds a status read may wait first; longer, and an MCP client may give the call up
# Keys of a status that the API's description (1.0.0) does not list. `cartEvents` and
# `declineEvents` were seen, by name, on the status of a running task seconds after its start;
# what they held was not recorded, and stopped tasks read later had neither. They are passed on
# as the API gives them, and so is `checkoutEvents`, a third of that pattern, should it come.
STATUS_EVENTS = ("cartEvents", "checkoutEvents", "declineEvents")

# What a task says while it is held up by a harvester, and what such a message means. "Waiting
# for Shape Cookies (Init OTP Login)", "Waiting for Shape Cookies (ATC)" and "Shape Ban (Init OTP
# Login) - retrying in 9s" were seen on a real instance: the first for as long as no harvester
# ran, the second for twelve seconds while two ran. Stellar's guide writes "Waiting for Shape
# Cookie" and names no status for a captcha, so that pattern is a wide one. Each entry: the
# pattern, the verb for one task and for several, and the rest of the sentence.
_WAITS = (
    (re.compile(r"shape\s+cookie", re.IGNORECASE), "waits", "wait",
     "for Shape cookies. With a Shape harvester for the site running, a few seconds of that are "
     "normal. If it lasts, none may be running: list_harvesters shows them, and start_tasks starts "
     "one (a Shape harvester is a task)."),
    (re.compile(r"shape\s+ban", re.IGNORECASE), "is", "are",
     "refused by the site's Shape protection (\"Shape Ban\") and will go on retrying. The cookies or "
     "the proxies are being rejected, and Stellar's guide says not to keep restarting a setup that "
     "fails: stop the tasks, then change the Shape harvester's browser or proxy group (list_harvesters "
     "names it, edit_tasks changes it) or give the tasks another checkout proxy group."),
    (re.compile(r"wait\w*\s+(?:for|on)\s+(?:a\s+)?captcha|captcha\s+harvester", re.IGNORECASE), "waits", "wait",
     "for a captcha. Where the site uses the app's own captcha harvesters, one has to be open in the "
     "Stellar app (Harvesters, Captcha Harvesters); the API can neither see nor open one."),
)


# What a task says when the app took its start and did not run it. "Invalid Mode" was seen (type
# ERROR, within a second, the task not running) on a task of a mode that its site's schema no
# longer lists; the answer to the start itself was a plain success.
_NOT_RUN = (
    (re.compile(r"^\s*invalid\s+mode\s*$", re.IGNORECASE), "says", "say",
     '"Invalid Mode" and did not run: the app has no such mode for the site any more (seen on a task of '
     "a mode the site's schema no longer lists). The start is taken without an error all the same. "
     "site_schema(site) lists the modes the site has now."),
)


def _waiting(rows: list[dict[str, Any]]) -> list[str]:
    """One line for each kind of harvester that running tasks are held up by, and one for tasks
    that the app took a start for and did not run."""
    hints = []
    for pattern, one, several, rest in _WAITS:
        n = sum(1 for r in rows if r.get("isRunning") and pattern.search(str(r.get("message") or "")))
        if n:
            hints.append(f"{n} running task{' ' + one if n == 1 else 's ' + several} {rest}")
    for pattern, one, several, rest in _NOT_RUN:
        n = sum(1 for r in rows if not r.get("isRunning") and pattern.search(str(r.get("message") or "")))
        if n:
            hints.append(f"{n} task{' ' + one if n == 1 else 's ' + several} {rest}")
    return hints


@_tool(read_only=True, title="Task statuses of a group")
async def group_statuses(group: str, instance: str | None = None, only_running: bool = False,
                         limit: int = 50, wait_seconds: float = 0) -> dict[str, Any]:
    """Current status of the tasks in a group: totals, the most common status messages, and up to
    `limit` rows. Tasks that have not run since the app started have no status and are left out.
    `wait_seconds` (at most 30) waits that long before reading: right after a start the tasks say
    little, and a few seconds later they say what they found. `hints` is there when running tasks
    wait for a harvester or are refused by the site's Shape protection, and says what to do. A row
    has `account` (id, name, email, group) when the task is using an account: a task made without
    one gets an account from the app, by its profile's email, and this is where it shows which.
    A row can also have `cartEvents`, `checkoutEvents` or `declineEvents`: the API's description
    does not list them, so they are passed on as the API gives them, when they hold anything."""
    if not 0 <= wait_seconds <= MAX_WAIT:
        raise ToolError(f"wait_seconds is a number from 0 to {MAX_WAIT}. Nothing was read.")
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    if wait_seconds:
        await asyncio.sleep(wait_seconds)
    rows = await client().statuses(inst, g["id"])
    running = [r for r in rows if r.get("isRunning")]
    counts = Counter((r.get("type") or "", r.get("message") or "") for r in rows)
    shown = running if only_running else rows
    keep = ("taskId", "isRunning", "type", "message", "productIdentifier", "queuePosition")
    hints = _waiting(rows)
    page = shown[: max(0, limit)]
    using = await _accounts_in_use(inst, page)
    return {
        "group": _group_row(g),
        "withStatus": len(rows),
        "running": len(running),
        **({"hints": hints} if hints else {}),
        "byMessage": [{"type": t, "message": m, "tasks": n} for (t, m), n in counts.most_common(20)],
        "tasks": [{**{k: r[k] for k in keep if r.get(k) not in (None, "")},
                   **{k: r[k] for k in STATUS_EVENTS if r.get(k) not in (None, "", 0, [], {})},
                   **({"account": using[r["runtimeAccountId"]]} if r.get("runtimeAccountId") else {})} for r in page],
        "more": max(0, len(shown) - max(0, limit)),
    }


async def _accounts_in_use(inst: str, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What the account list says about each account a status names (`runtimeAccountId`: the
    account the task is using right now). The list is kept for a minute, so only what does not
    change is taken from it: name, email and group, not whether the account is signed in. An id the
    list does not have gets one fresh look when the kept copy is more than ten seconds old (the
    account may be new); if it is still not there, or the key lacks the `accounts` scope, the bare
    id is given."""
    ids = {r["runtimeAccountId"] for r in rows if r.get("runtimeAccountId")}
    out: dict[str, dict[str, Any]] = {i: {"id": i} for i in ids}

    def fill(groups: list[dict[str, Any]]) -> None:
        for g in groups:
            for a in g.get("accounts") or []:
                if a.get("id") in ids:
                    out[a["id"]] = {"id": a["id"], "name": a.get("name"), "email": a.get("email"), "group": g.get("name")}

    if ids:
        try:
            kept = _refs_cache.get((inst, "account_groups"))
            fill(await _listed(inst, "account_groups"))
            if kept and time.monotonic() - kept[0] > 10 and any(len(row) == 1 for row in out.values()):
                fill(await _listed(inst, "account_groups", fresh=True))
        except StellarError:
            pass
    return out


@_tool(read_only=True, title="Log of a task")
async def task_log(task_id: str, instance: str | None = None, limit: int = 100,
                   before: int | None = None) -> dict[str, Any]:
    """Log lines of one task, newest first. While `hasMore` is true, pass `before` back for older lines."""
    inst = await _instance(instance)
    page = await client().task_log(inst, task_id, limit=max(1, min(limit, 2000)), before=before)
    lines = [f"{_when(e.get('date')) or '?'} [{e.get('level', '')}] {e.get('message', '')}" for e in page.get("entries", [])]
    return {"lines": lines, "hasMore": page.get("hasMore"), "before": page.get("before")}


@_tool(read_only=True, title="Summarise the logs of a group")
async def group_log_summary(group: str, instance: str | None = None, since: int | str | None = None,
                            until: int | str | None = None, top_n: int = 20) -> dict[str, Any]:
    """The most frequent log lines across all tasks of a group between `since` and `until`: what the
    group is stuck on, without reading every task."""
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    data = await client().group_log_summary(inst, g["id"], since=_ms(since), until=_ms(until),
                                            top_n=max(1, min(top_n, 200)))
    data["top"] = [_with_time(r, "firstOccurrence", "lastOccurrence") for r in data.get("top", [])]
    return _with_time(data, "from", "to")


# ---- read: schema, proxies, profiles, accounts -----------------------------------------------
@_tool(read_only=True, title="Sites, modes and task fields")
async def site_schema(site: str | None = None, mode: str | None = None, instance: str | None = None) -> dict[str, Any]:
    """Without `site`: the sites this instance supports. With `site`: its modes and how many fields each
    takes. With `site` and `mode`: every field of that mode (name, type, required, default, choices,
    liveEditable) and `sendAs`, which says how to write its value. A field `name` is its key in a
    task's `details`. create_tasks fills in a field's default when it is left out.

    The app's list of sites is not complete: `unlisted` names the sites that task groups of the
    instance use although the list leaves them out. Ask for such a site by name; it may well have
    a schema. The app can refuse a new task group for it ("Unknown site"); make that group in the
    app. An instance can also hold tasks of a mode the schema no longer lists: the app refuses a
    new task of such a mode, and edit_tasks checks a change to such a task against the site's
    listed modes and against what the tasks hold."""
    inst = await _instance(instance)
    if not site:
        listing = await client().sites(inst)
        listed = {str(name).lower() for name in listing.get("sites") or []}
        try:
            used = {str(g.get("site")) for g in await client().task_groups(inst) if g.get("site")}
        except StellarError:
            used = set()
        unlisted = sorted(name for name in used if name.lower() not in listed)
        return {**listing, "unlisted": unlisted} if unlisted else listing
    data = await client().site_schema(inst, site)
    modes: dict[str, Any] = data.get("modes") or {}
    if mode:
        found = next((k for k in modes if k.lower() == mode.lower()), None)
        if found is None:
            raise ToolError(f"Site '{data.get('site', site)}' has no mode '{mode}'. Modes: {', '.join(modes)}.")
        spec = modes[found]
        params = [{**f, "sendAs": fields.send_as(f)} for f in spec.get("taskParams") or []]
        return {"site": data.get("site"), "version": data.get("version"), "mode": found, **spec, "taskParams": params}
    summary = {
        name: {
            "uiParams": spec.get("uiParams"),
            "fields": len(spec.get("taskParams") or []),
            "required": [f.get("name") for f in spec.get("taskParams") or [] if f.get("required")],
        }
        for name, spec in modes.items()
    }
    return {"site": data.get("site"), "version": data.get("version"), "modes": summary}


@_tool(read_only=True, title="List proxy groups")
async def list_proxy_groups(instance: str | None = None) -> dict[str, Any]:
    """Proxy groups (ids and names only). An id is used as monitorSetId, checkoutSetId or queueSetId."""
    inst = await _instance(instance)
    return {"proxyGroups": await client().proxy_groups(inst)}


@_tool(read_only=True, title="List profile groups and their profiles")
async def list_profile_groups(group: str | None = None, q: str | None = None, limit: int = 50, offset: int = 0,
                              instance: str | None = None) -> dict[str, Any]:
    """Without arguments: the profile groups and how many profiles each holds. With `group` (id or
    name): its profiles, `limit` at a time from `offset` (while `more` is not 0, ask again with
    `offset` raised by `limit`). `q` keeps the profiles whose name contains that text; without
    `group` it searches every group. Each profile comes with `ref`, "<groupId>:<profileId>": that
    is what create_tasks takes in `profile_ids`. Ids and names only, never addresses or cards."""
    inst = await _instance(instance)
    groups = await _listed(inst, "profile_groups", fresh=True)
    if group is None and not (q and q.strip()):
        return {"profileGroups": [{"id": g.get("id"), "name": g.get("name"), "profiles": len(g.get("profiles") or [])} for g in groups]}
    chosen = [_pick(groups, group, "profile group")] if group is not None else groups
    rows = [{"id": p.get("id"), "name": p.get("name"), "ref": f"{g.get('id')}:{p.get('id')}",
             **({} if group is not None else {"group": g.get("name")})} for g in chosen for p in g.get("profiles") or []]
    found, shown, start, more = _page(rows, q, ("name",), limit, offset)
    head = {"group": {"id": chosen[0].get("id"), "name": chosen[0].get("name"), "profiles": len(rows)}} if group is not None else {}
    return {**head, "matching": len(found), "offset": start, "profiles": shown, "more": more}


@_tool(read_only=True, title="List account groups and their accounts")
async def list_account_groups(group: str | None = None, q: str | None = None, only_ready: bool = False, limit: int = 50,
                              offset: int = 0, instance: str | None = None) -> dict[str, Any]:
    """Without arguments: the account groups, each with its site and how many accounts it holds, how
    many are ready and how many have a saved session. With `group` (id, name or "Site/name"): its
    accounts, `limit` at a time from `offset` (while `more` is not 0, ask again with `offset` raised
    by `limit`): id, name, email, ready, status, hasCookies. `q` keeps the accounts whose name or
    email contains that text; without `group` it searches every group. `only_ready` leaves out
    accounts that are not ready. An account's `id` is what a task's account field and
    create_tasks' `account_ids` take. Never passwords or cookies."""
    inst = await _instance(instance)
    groups = await _listed(inst, "account_groups", fresh=True)
    if group is None and not (q and q.strip()) and not only_ready:
        return {"accountGroups": [{"id": g.get("id"), "name": g.get("name"), "site": g.get("site"),
                                   "accounts": len(g.get("accounts") or []),
                                   "ready": sum(1 for a in g.get("accounts") or [] if a.get("ready")),
                                   "withCookies": sum(1 for a in g.get("accounts") or [] if a.get("hasCookies"))} for g in groups]}
    chosen = [_pick(groups, group, "account group")] if group is not None else groups
    keep = ("id", "name", "email", "ready", "status", "hasCookies")
    rows = [{**{k: a.get(k) for k in keep if k in a}, **({} if group is not None else {"group": g.get("name"), "site": g.get("site")})}
            for g in chosen for a in g.get("accounts") or [] if a.get("ready") or not only_ready]
    found, shown, start, more = _page(rows, q, ("name", "email"), limit, offset)
    head = ({"group": {"id": chosen[0].get("id"), "name": chosen[0].get("name"), "site": chosen[0].get("site"),
                       "accounts": len(chosen[0].get("accounts") or [])}} if group is not None else {})
    return {**head, "matching": len(found), "offset": start, "accounts": shown, "more": more}


# ---- read: tags, orders, backups, updates ----------------------------------------------------
@_tool(read_only=True, title="List tag groups")
async def list_tag_groups(instance: str | None = None) -> dict[str, Any]:
    """Tag groups: lists of products (SKUs) that tasks share."""
    inst = await _instance(instance)
    return {"tagGroups": await client().tag_groups(inst)}


@_tool(read_only=True, title="Products of a tag group")
async def tag_group_products(group: str, instance: str | None = None) -> dict[str, Any]:
    """The products of a tag group: id, sku, title, maxPrice, qty, enabled."""
    inst = await _instance(instance)
    g = await _tag_group(inst, group)
    products = await client().tag_products(inst, g["id"])
    return {"group": g, "products": products, "count": len(products)}


@_tool(read_only=True, title="List checkouts")
async def list_orders(instance: str | None = None, limit: int = 25, since: int | str | None = None,
                      before: int | str | None = None, cursor: str | None = None) -> dict[str, Any]:
    """Checkouts, newest first. `since` keeps those from a time on, `before` those older than a time.
    While `hasMore` is true, pass `cursor` back for older ones."""
    inst = await _instance(instance)
    page = await client().orders(inst, limit=max(1, min(limit, 500)), cursor=cursor, before=_ms(before), since=_ms(since))
    page["orders"] = [_with_time(o, "timestamp") for o in page.get("orders", [])]
    return page


@_tool(read_only=True, title="Checkout and decline totals")
async def orders_summary(instance: str | None = None) -> dict[str, Any]:
    """Totals: checkouts overall and today, amount spent, by site, and declines."""
    inst = await _instance(instance)
    return await client().orders_summary(inst)


@_tool(read_only=True, title="List declines")
async def list_declines(instance: str | None = None, limit: int = 25, since: int | str | None = None,
                        before: int | str | None = None, cursor: str | None = None) -> dict[str, Any]:
    """Payment declines, newest first, paged like list_orders: task, product and the reason."""
    inst = await _instance(instance)
    page = await client().declines(inst, limit=max(1, min(limit, 500)), cursor=cursor, before=_ms(before), since=_ms(since))
    page["declines"] = [_with_time(d, "timestamp") for d in page.get("declines", [])]
    return page


@_tool(read_only=True, title="List backups")
async def list_backups(instance: str | None = None) -> dict[str, Any]:
    """Backups kept on the instance's computer (name, time, size). The API cannot restore or delete one."""
    inst = await _instance(instance)
    return {"backups": [_with_time(b, "createdAt") for b in await client().backups(inst)]}


@_tool(read_only=True, title="Check for updates")
async def check_update(instance: str | None = None) -> dict[str, Any]:
    """Makes the instance look for app and engine updates and returns what it found. Installs nothing.
    `hints` says what the state means: "ready" is an update that has been downloaded and is not
    installed. Trust this over `updateAvailable` of list_instances, which was seen to stay true
    after an install."""
    inst = await _instance(instance)
    status = await client().update_status(inst)
    hints = _update_hints(status)
    return {**status, "hints": hints} if hints else status


# ---- write: groups and tasks -----------------------------------------------------------------
@_tool(title="Create a task group")
async def create_task_group(name: str, site: str, instance: str | None = None) -> dict[str, Any]:
    """Create an empty task group for one site (site names come from site_schema)."""
    inst = await _instance(instance)
    return await client().create_task_group(inst, name, site)


@_tool(title="Rename a task group")
async def rename_task_group(group: str, new_name: str, instance: str | None = None) -> dict[str, Any]:
    """Rename a task group."""
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    return await client().rename_task_group(inst, g["id"], new_name)


@_tool(title="Create tasks")
async def create_tasks(
    group: str,
    mode: str,
    details: dict[str, Any] | None = None,
    profile_ids: list[str] | None = None,
    account_ids: list[str] | None = None,
    monitor_set_id: str | None = None,
    checkout_set_id: str | None = None,
    queue_set_id: str | None = None,
    copies: int | None = None,
    name: str | None = None,
    csv_list: str | None = None,
    csv_separator: str | None = None,
    strict: bool = True,
    instance: str | None = None,
) -> dict[str, Any]:
    """Create tasks in a group. `mode` and the `details` fields come from site_schema for the group's
    site. One task is made per entry of `profile_ids` (each a profile's `ref` from
    list_profile_groups, "<profileGroupId>:<profileId>"), times `copies`; with `account_ids` (ids
    from list_account_groups) one task is made per account instead, each holding its own. The
    proxy groups (`monitor_set_id`, `checkout_set_id`, `queue_set_id`) are given by id or name from
    list_proxy_groups. The tasks are created stopped. A profile, account or proxy group that is not
    on the instance is refused, because the API would store it all the same. The app itself refuses
    a mode that needs a profile or a checkout proxy group and gets none. A task without an account
    is not always a guest checkout: for some sites the app then signs in with a saved account whose
    email is the profile's email.

    `details` is checked against the schema before anything is sent, because the API itself stores
    almost anything: a field name or a choice the mode does not have is refused and the answer
    names the nearest ones; each value is put in the form the app stores (site_schema's `sendAs`
    says how to write it: a number, true or false, one of the choices, a list); a field left out is
    given the value the app's form starts with. `notes` in the answer lists what was changed.
    `strict=false` sends unknown names, choices, modes and ids as given.

    A `tags` field (Target's `inputList`) takes a list of product ids, e.g. ["12345678"] (a bare
    string is wrapped for you, and each entry is stored as the option object the app's form
    writes), or ["tag:<tag group name or id>"] to make the task follow a tag group: it then picks up products added to the group while it runs, and it stops at start while
    the group is empty. A `multi-item` field takes a list of {"input": ..., "qty": ...}. A start or
    end time is a weekday and a time as the app writes them, ["Tuesday 12:00:00 AM"]; it does not
    start the task, which must be started and then waits. For a kind of field whose `sendAs` says
    "not verified", look at a task made in the app (get_task) and check group_statuses after the
    first start: a wrongly shaped task says "Start Failed - Corrupted Task Data".

    `csv_list` is the app's "Use Bulk CSV List", for a mode whose schema has a `bulk-csv` field:
    text with one product per line, the columns in the order of that field's `choices` (Amazon
    `monitor`: sku;name;maxPrice;offerId), separated by ";" or by `csv_separator`. The app makes one
    task per line, with `details` as the settings they share. Its lines are not checked here. Seen
    on a real instance: the name column is not used, a column whose field the form hides for the
    other settings is dropped, and a price limit from a line is stored as text."""
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    mode, details, notes = await _shape_details(inst, g.get("site"), mode, details, strict=strict)
    if csv_list:
        notes = notes + await _csv_notes(inst, g.get("site"), mode, strict)
    if strict:
        if profile_ids:
            await _check_profiles(inst, profile_ids)
        if account_ids:
            notes = notes + await _check_accounts(inst, account_ids, g.get("site"))
        monitor_set_id = await _proxy_group(inst, monitor_set_id, "monitor_set_id")
        checkout_set_id = await _proxy_group(inst, checkout_set_id, "checkout_set_id")
        queue_set_id = await _proxy_group(inst, queue_set_id, "queue_set_id")
    body = {k: v for k, v in {
        "mode": mode, "name": name, "details": details, "profileIds": profile_ids, "accountIds": account_ids,
        "monitorSetId": monitor_set_id, "checkoutSetId": checkout_set_id, "queueSetId": queue_set_id,
        "copies": copies, "csvList": csv_list, "csvSeparator": csv_separator,
    }.items() if v is not None}
    result = await client().create_tasks(inst, g["id"], body)
    return {**result, "notes": notes} if notes and isinstance(result, dict) else result


@_tool(title="Edit tasks")
async def edit_tasks(
    task_ids: list[str],
    details: dict[str, Any] | None = None,
    clear_details: list[str] | None = None,
    name: str | None = None,
    profile_set_id: str | None = None,
    profile_id: str | None = None,
    monitor_set_id: str | None = None,
    checkout_set_id: str | None = None,
    queue_set_id: str | None = None,
    mode: str | None = None,
    identifier: str | None = None,
    strict: bool = True,
    instance: str | None = None,
) -> dict[str, Any]:
    """Apply one change to one or many tasks (they may be in different groups). `details` is merged
    into each task's settings; `clear_details` names settings to remove. A running task picks up only
    fields the schema marks liveEditable; the rest applies at the next start. `mode` and `identifier`
    can be changed on a single task only.

    `details` is checked like in create_tasks, against the mode of each task: unknown field names
    and choices are refused, values are put in the form the app stores (nothing is filled in).
    Tasks of different modes can be edited together only when the change reads the same in each.
    Tasks of a mode the schema does not list (the app keeps old modes) have no field list, so the
    change is checked against what there is: a field that listed modes of the site also have is
    treated as they define it, and any other must be a setting the tasks already hold, with a value
    of the kind they hold; `notes` says which. Changing a task to such a mode needs strict=false.
    A profile is given as `profile_set_id` (its group's id) with `profile_id`; a proxy group by id
    or name, or "" to take it off the task. A profile, account or proxy group that is not on the
    instance is refused. `strict=false` sends unknown names, choices and ids as given."""
    if not task_ids:
        raise ToolError("task_ids is empty.")
    inst = await _instance(instance)
    notes: list[str] = []
    if details:
        details, notes = await _shape_for_edit(inst, task_ids, mode, details, strict)
    if strict:
        if profile_set_id or profile_id:
            if not (profile_set_id and profile_id):
                raise ToolError("Nothing was sent. A profile is given as profile_set_id (its group's id) together with profile_id.")
            await _check_profiles(inst, [f"{profile_set_id}:{profile_id}"])
        monitor_set_id = await _proxy_group(inst, monitor_set_id, "monitor_set_id")
        checkout_set_id = await _proxy_group(inst, checkout_set_id, "checkout_set_id")
        queue_set_id = await _proxy_group(inst, queue_set_id, "queue_set_id")
    patch = {k: v for k, v in {
        "name": name, "details": details, "clearDetails": clear_details, "profileSetId": profile_set_id,
        "profileId": profile_id, "monitorSetId": monitor_set_id, "checkoutSetId": checkout_set_id,
        "queueSetId": queue_set_id,
    }.items() if v is not None}
    if mode is not None or identifier is not None:
        if len(task_ids) != 1:
            raise ToolError("mode and identifier can be changed on one task at a time.")
        patch |= {k: v for k, v in {"mode": mode, "identifier": identifier}.items() if v is not None}
    if not patch:
        raise ToolError("Nothing to change: give at least one field.")
    if len(task_ids) == 1:
        result = await client().edit_task(inst, task_ids[0], patch)
        result = {**result, "updated": 1} if isinstance(result, dict) else {"ok": True, "updated": 1}
    else:
        result = await client().bulk_edit(inst, task_ids, patch)
    return {**result, "notes": notes} if notes and isinstance(result, dict) else result


async def _shape_for_edit(inst: str, task_ids: list[str], mode: str | None, details: dict[str, Any],
                          strict: bool) -> tuple[dict[str, Any], list[str]]:
    """`details` checked against the mode of the tasks it is meant for (the first EDIT_CHECK of them)."""
    kinds: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for task_id in task_ids[:EDIT_CHECK]:
        task = await client().task(inst, task_id)
        held = task.get("details")
        kinds.setdefault((str(task.get("site") or ""), mode or str(task.get("mode") or "")), []).append(
            held if isinstance(held, dict) else {})
    shaped: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    for (site, task_mode), held in kinds.items():
        _, out, said = await _shape_details(inst, site or None, task_mode, details, strict=strict, creating=False,
                                            own_mode=mode is None, held=held)
        shaped[repr(sorted((out or {}).items(), key=lambda kv: kv[0]))] = out or {}
        notes += [note for note in said if note not in notes]
    if len(shaped) > 1:
        raise ToolError("Nothing was sent. These tasks are of different modes (" + ", ".join(f"{s}/{m}" for s, m in kinds)
                        + ") and this change takes a different form in each. Edit them one mode at a time.")
    out = next(iter(shaped.values()))
    if len(task_ids) > EDIT_CHECK:
        notes = notes + [f"checked against the mode of the first {EDIT_CHECK} tasks only"]
    return out, notes


# ---- a start on a site that uses Shape harvesters ----------------------------------------------
# A task of such a site that needs Shape cookies waits without end while no harvester for the site
# runs, and nothing in the answer to a start says so. So after a start the harvesters are looked
# at, and the answer says when none for the site runs. It never holds a start back or refuses one:
# the start is sent first, and whatever goes wrong afterwards is a line in the answer.
# The cost is one status read for each harvester group (the API allows a key 60 a minute), so:
# nothing is read for a site no harvester can be made for; reading stops at the first harvester
# found running for the site; one found running is taken to run for the next minute; and the
# check spends at most half of the minute's status reads, so that the calls after it are not
# kept waiting.
HARVESTER_SEEN_FOR = 60.0   # seconds a harvester seen running is taken to be running still
HARVESTER_READS = 30        # status reads a minute this check may spend
HARVESTER_WAIT = 15.0       # seconds the answer to a start may be kept back by this check (ten groups took five)
_shape_sites_cache: dict[str, tuple[float, dict[str, str]]] = {}
_harvester_seen: dict[tuple[str, str], float] = {}     # (instance, site in lower case) -> when one was seen running
_harvester_spent: list[float] = []                     # when this check spent a status read
_NO_HARVESTER = ('Tasks of this site that need Shape cookies wait ("Waiting for Shape Cookies") until one runs; '
                 "Stellar's guide says which modes need them. list_harvesters shows the harvesters, and start_tasks "
                 "starts one (a Shape harvester is a task).")


async def _shape_sites(inst: str) -> dict[str, str]:
    """The sites a Shape harvester can be made for, in lower case and as the schema spells them:
    the choices of `siteName` in the schemas of the harvester sites (seen: Target and Bandai in
    one, Target and SportchekCa in the other, which are the three Stellar's guide names). Kept
    for five minutes, and so is "none": an app that has no such schema is not asked again at
    every start. An answer cut short by an error other than `not_found` is not kept."""
    hit = _shape_sites_cache.get(inst)
    if hit and time.monotonic() - hit[0] < 300:
        return hit[1]
    sites: dict[str, str] = {}
    whole = True
    for data in await asyncio.gather(*(_schema(inst, name) for name in HARVESTER_SITES), return_exceptions=True):
        if isinstance(data, StellarError):
            whole = whole and data.code == "not_found"
            continue
        if isinstance(data, BaseException):
            raise data
        for spec in (data.get("modes") or {}).values():
            for field in (spec or {}).get("taskParams") or []:
                if field.get("name") == "siteName":
                    for choice in fields._choices(field):
                        sites.setdefault(choice.strip().lower(), choice)
    if whole:
        _shape_sites_cache[inst] = (time.monotonic(), sites)
    return sites


async def _harvester_hints(inst: str, sites: set[str] | None, groups: list[dict[str, Any]] | None,
                           started: list[str], waiting: dict[str, str]) -> list[str]:
    """One line for each site of the started tasks that uses Shape harvesters and has none running.

    `sites` are the sites as their task groups name them; None when tasks were started by id
    alone, and then each task in `started` is read for its site. `groups` is the list of task
    groups when the caller has read it. `waiting` is filled with the sites still looked for, so
    that the caller can name them if this is cut short."""
    known = await _shape_sites(inst)
    if not known:
        return []
    if sites is None:
        tasks = await asyncio.gather(*(client().task(inst, task) for task in started), return_exceptions=True)
        sites = {str(t.get("site") or "") for t in tasks if isinstance(t, dict)}
    now = time.monotonic()
    waiting.update({name.lower(): name for name in sorted({str(s).strip() for s in sites})
                    if name.lower() in known and now - _harvester_seen.get((inst, name.lower()), float("-inf")) >= HARVESTER_SEEN_FOR})
    if not waiting:
        return []
    if groups is None:
        groups = await client().task_groups(inst)
    todo = [g for g in groups if str(g.get("site") or "").lower() in HARVESTER_SITES and g.get("taskCount") != 0]
    left, read, why = todo[:STATUS_READS], 0, ""
    while left and waiting and not why:
        batch = left[:STATUS_BATCH]
        _harvester_spent[:] = [at for at in _harvester_spent if time.monotonic() - at < 60]
        if len(_harvester_spent) + len(batch) > HARVESTER_READS:
            why = f"this check spends at most {HARVESTER_READS} status reads a minute and has spent them"
            break
        _harvester_spent.extend([time.monotonic()] * len(batch))
        answers = await asyncio.gather(*(client().statuses(inst, g["id"]) for g in batch), return_exceptions=True)
        running: list[str] = []
        for rows in answers:
            if isinstance(rows, StellarError) and rows.code == "not_found":
                rows = []                       # a harvester deleted since the groups were listed
            if isinstance(rows, StellarError):
                why = why or f"a status read answered {rows.code}"
                continue
            if isinstance(rows, BaseException):
                raise rows
            read += 1
            running += [r["taskId"] for r in rows if r.get("isRunning") and r.get("taskId")]
        del left[:len(batch)]
        # A status does not say which site a harvester makes cookies for; its task does.
        for task in await asyncio.gather(*(client().task(inst, t) for t in running), return_exceptions=True):
            if isinstance(task, StellarError):
                why = why or f"a harvester's task could not be read ({task.code})"
                continue
            if isinstance(task, BaseException):
                raise task
            serves = str((task.get("details") or {}).get("siteName") or "").strip().lower()
            _harvester_seen[(inst, serves)] = time.monotonic()
            waiting.pop(serves, None)
    unread = len(todo) - read
    hints = []
    for name in waiting.values():
        if not todo:
            head = f"No Shape harvester for {name} is running: the instance has no Shape harvester."
        elif why or unread:
            head = (f"Whether a Shape harvester for {name} runs was not found out: "
                    f"{why or f'one call reads at most {STATUS_READS} harvester groups'}. {read} of {len(todo)} harvester "
                    f"groups were read, and none of them was seen to run for {name}.")
        else:
            head = (f"No Shape harvester for {name} is running "
                    f"({len(todo)} harvester group{'' if len(todo) == 1 else 's'} read).")
        hints.append(f"{head} {_NO_HARVESTER}")
    return hints


async def _started(out: dict[str, Any], action: str, inst: str, sites: set[str] | None,
                   groups: list[dict[str, Any]] | None, started: list[str]) -> dict[str, Any]:
    """The answer to a start or a restart, with `hints` when a site of the tasks uses Shape
    harvesters and none for it runs. The command has been sent by now, so nothing here may fail:
    a caller told that its start failed would send it again."""
    if action not in ("start", "restart") or (sites is None and not started):
        return out
    waiting: dict[str, str] = {}
    try:
        hints = await asyncio.wait_for(_harvester_hints(inst, sites, groups, started, waiting), HARVESTER_WAIT)
    except Exception as exc:                # noqa: BLE001  (see above: the start itself went through)
        how = ("in time" if isinstance(exc, TimeoutError)
               else f"({exc.code if isinstance(exc, StellarError) else type(exc).__name__})")
        # Before it is known that a site of these tasks uses harvesters there is nothing to say.
        hints = [f"Whether a Shape harvester for {name} runs could not be read {how}. {_NO_HARVESTER}"
                 for name in waiting.values()]
    return {**out, "hints": hints} if hints else out


async def _run(action: str, group: str | None, task_ids: list[str] | None, stagger_batch_size: int | None,
               stagger_delay_ms: int | None, instance: str | None) -> dict[str, Any]:
    inst = await _instance(instance)
    if action != "start":
        _harvester_seen.clear()     # what is stopped or restarted may be a harvester: look again at the next start
    if group:
        groups = await client().task_groups(inst)
        g = _pick(groups, group, "task group")
        result = await client().run_group(inst, g["id"], action, task_ids=task_ids or None,
                                          stagger_batch_size=stagger_batch_size, stagger_delay_ms=stagger_delay_ms)
        out = {"action": action, "group": _group_row(g),
               "tasks": len(task_ids) if task_ids else "all", **(result if isinstance(result, dict) else {})}
        return await _started(out, action, inst, {str(g.get("site") or "")}, groups, [])
    if not task_ids:
        raise ToolError("Give a group, task_ids, or both.")
    if len(task_ids) > 10:
        raise ToolError("More than 10 tasks: also give their group, so they go in one request.")
    done, failed = [], []
    for task_id in task_ids:
        try:
            await client().run_task(inst, task_id, action)
            done.append(task_id)
        except StellarError as err:
            failed.append({"taskId": task_id, **err.as_dict()})
    return await _started({"action": action, "ok": not failed, "done": done, "failed": failed}, action, inst, None, None, done)


@_tool(title="Start tasks")
async def start_tasks(group: str | None = None, task_ids: list[str] | None = None,
                      stagger_batch_size: int | None = None, stagger_delay_ms: int | None = None,
                      instance: str | None = None) -> dict[str, Any]:
    """Start a whole group, some tasks of a group, or up to 10 tasks by id. Running tasks can check
    out and spend money. `stagger_batch_size` + `stagger_delay_ms` start in batches (e.g. 10 every
    2500 ms). Returns once the app has taken the command; follow it with group_statuses.

    When the tasks are of a site that uses Shape harvesters (the sites a harvester can be made
    for: Target, Bandai and SportChekCa were seen) and no harvester for it is running, the tasks
    are started all the same and the answer says so under `hints`. For that the statuses of the
    harvester groups are read after the start, for fifteen seconds at most; nothing is read for
    another site, and a harvester seen running is not read again for a minute. No `hints` does
    not mean that the tasks have cookies: group_statuses says what they wait for."""
    return await _run("start", group, task_ids, stagger_batch_size, stagger_delay_ms, instance)


@_tool(title="Stop tasks")
async def stop_tasks(group: str | None = None, task_ids: list[str] | None = None,
                     instance: str | None = None) -> dict[str, Any]:
    """Stop a whole group, some tasks of a group, or up to 10 tasks by id."""
    return await _run("stop", group, task_ids, None, None, instance)


@_tool(title="Restart tasks")
async def restart_tasks(group: str | None = None, task_ids: list[str] | None = None,
                        stagger_batch_size: int | None = None, stagger_delay_ms: int | None = None,
                        instance: str | None = None) -> dict[str, Any]:
    """Restart a whole group, some tasks of a group, or up to 10 tasks by id. Running tasks can
    check out and spend money. Like start_tasks, the answer says under `hints` when the tasks are
    of a site that uses Shape harvesters and none for it is running."""
    return await _run("restart", group, task_ids, stagger_batch_size, stagger_delay_ms, instance)


# ---- write: tags, backup ---------------------------------------------------------------------
@_tool(title="Create a tag group")
async def create_tag_group(name: str, site: str | None = None, instance: str | None = None) -> dict[str, Any]:
    """Create a tag group. Leave `site` out for a group every site can use."""
    inst = await _instance(instance)
    return await client().create_tag_group(inst, name, site)


@_tool(title="Add products to a tag group")
async def add_tag_products(group: str, products: list[dict[str, Any]], instance: str | None = None) -> dict[str, Any]:
    """Add products to a tag group. Each product needs `sku`; `title`, `maxPrice`, `offerId` and `qty`
    are optional, and the app keeps only the ones the site of the group uses (a group for Target
    keeps the title and the price limit, not the quantity). Up to 2000 a call. Existing products stay."""
    products = _tag_products(products)
    inst = await _instance(instance)
    g = await _tag_group(inst, group)
    result = await client().add_tag_products(inst, g["id"], products)
    return {"group": {"id": g["id"], "name": g.get("name")}, **(result if isinstance(result, dict) else {})}


@_tool(title="Create a backup")
async def create_backup(instance: str | None = None) -> dict[str, Any]:
    """Make a backup of the app's tasks, profiles, accounts, proxies and settings now, on its own
    computer. The app accepts one a minute and removes its oldest backups beyond the number it keeps."""
    inst = await _instance(instance)
    return _with_time(await client().create_backup(inst), "createdAt")


# ---- destructive: need confirm=true ----------------------------------------------------------
@_tool(destructive=True, title="Delete a task group")
async def delete_task_group(group: str, confirm: bool = False, instance: str | None = None) -> dict[str, Any]:
    """Stop and delete every task of a group, then the group. Cannot be undone. Without confirm=true it
    only shows what would be deleted."""
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    if not confirm:
        return _preview(f"delete task group '{g.get('name')}' and its {g.get('taskCount', '?')} tasks", group=_group_row(g))
    result = await client().delete_task_group(inst, g["id"])
    return {"done": True, "deleted": _group_row(g), **(result if isinstance(result, dict) else {})}


@_tool(destructive=True, title="Delete tasks")
async def delete_tasks(group: str, task_ids: list[str], confirm: bool = False, instance: str | None = None) -> dict[str, Any]:
    """Stop and delete the listed tasks of one group. Cannot be undone. Without confirm=true it only
    shows what would be deleted. To delete all tasks of a group, delete the group."""
    if not task_ids:
        raise ToolError("task_ids is empty.")
    inst = await _instance(instance)
    g = await _task_group(inst, group)
    if not confirm:
        return _preview(f"delete {len(task_ids)} of the {g.get('taskCount', '?')} tasks in '{g.get('name')}'",
                        group=_group_row(g), taskIds=task_ids[:50])
    result = await client().bulk_delete(inst, g["id"], task_ids)
    return {"done": True, "group": _group_row(g), **(result if isinstance(result, dict) else {})}


@_tool(destructive=True, title="Replace the products of a tag group")
async def replace_tag_products(group: str, products: list[dict[str, Any]], confirm: bool = False,
                               instance: str | None = None) -> dict[str, Any]:
    """Remove every product of a tag group and put the given ones in their place (new ids, all enabled).
    Without confirm=true it only shows what would be replaced."""
    products = _tag_products(products)
    inst = await _instance(instance)
    g = await _tag_group(inst, group)
    if not confirm:
        return _preview(f"replace the {g.get('productCount', '?')} products of tag group '{g.get('name')}' "
                        f"with {len(products)} new ones", group=g)
    result = await client().replace_tag_products(inst, g["id"], products)
    return {"done": True, "group": {"id": g["id"], "name": g.get("name")}, **(result if isinstance(result, dict) else {})}


@_tool(destructive=True, title="Delete products from a tag group")
async def delete_tag_products(group: str, product_ids: list[str], confirm: bool = False,
                              instance: str | None = None) -> dict[str, Any]:
    """Delete products (by product id, from tag_group_products) from a tag group. Without confirm=true
    it only shows which products would go."""
    if not product_ids:
        raise ToolError("product_ids is empty.")
    inst = await _instance(instance)
    g = await _tag_group(inst, group)
    if not confirm:
        wanted = set(product_ids)
        found = [p for p in await client().tag_products(inst, g["id"]) if p.get("id") in wanted]
        return _preview(f"delete {len(found)} products from tag group '{g.get('name')}'",
                        products=[{"id": p.get("id"), "sku": p.get("sku"), "title": p.get("title")} for p in found[:50]],
                        unknownIds=len(wanted) - len(found))
    result = await client().delete_tag_products(inst, g["id"], product_ids)
    return {"done": True, "group": {"id": g["id"], "name": g.get("name")}, **(result if isinstance(result, dict) else {})}


@_tool(destructive=True, title="Clear account cookies")
async def clear_account_cookies(account_ids: list[str] | None = None, account_group: str | None = None,
                                confirm: bool = False, instance: str | None = None) -> dict[str, Any]:
    """Remove the saved session of accounts, so they sign in again the next time a task uses them. Give
    `account_ids` or an `account_group` (id or name). Login details stay. Cannot be undone. Without
    confirm=true it only shows which accounts would be cleared."""
    if bool(account_ids) == bool(account_group):
        raise ToolError("Give account_ids or account_group, one of the two.")
    inst = await _instance(instance)
    groups = await _listed(inst, "account_groups", fresh=True)
    if account_group:
        g = _pick(groups, account_group, "account group")
        accounts = g.get("accounts") or []
        if not confirm:
            return _preview(f"clear the cookies of all {len(accounts)} accounts in '{g.get('name')}' ({g.get('site')})",
                            withCookies=sum(1 for a in accounts if a.get("hasCookies")))
        return {"done": True, "group": g.get("name"), **await client().clear_group_cookies(inst, g["id"])}
    wanted = set(account_ids or [])
    if not confirm:
        found = [{"id": a.get("id"), "name": a.get("name"), "site": g.get("site"), "hasCookies": a.get("hasCookies")}
                 for g in groups for a in g.get("accounts") or [] if a.get("id") in wanted]
        return _preview(f"clear the cookies of {len(found)} accounts", accounts=found[:50], unknownIds=len(wanted) - len(found))
    return {"done": True, **await client().clear_cookies(inst, list(wanted))}


# ---- updates ----------------------------------------------------------------------------------
# Seen on a real instance (macOS; app 4.1.1 to 4.1.2, engine 9.1.19 to 9.1.22): an install sent with
# `force` while hundreds of tasks ran stopped them and downloaded both updates, and then the state stayed
# "ready" for an hour. Nothing was installed and the app did not restart; its main window had
# closed, and its captcha harvester windows stayed open and showed "Solving Captcha". A second
# install call changed nothing. Quitting the app (Force Quit) and opening it again installed both.
# The tasks the install had stopped were not started again. Stellar's guide says that after the
# download the app asks for a click on Install & Restart, which the API cannot give.
UPDATE_WAIT = 30         # seconds install_update watches the state after the install call
UPDATE_POLL = 5.0        # seconds between two reads of the state while it watches
_UPDATE_STATES = {
    "ready": ('Downloaded and not installed. The app installs it when someone clicks "Install & Restart" in '
              "its window, or when the app is quit and opened again; the API can do neither. Seen: after an "
              "install through the API the app stayed \"ready\" with its main window gone, until it was quit "
              "(Force Quit on macOS) and opened again, which installed it."),
    "downloading": "Downloading. Read check_update again in a minute.",
    "verifying": "Downloaded and being checked. Read check_update again in a minute.",
    "installing": "Installing. The app or its engine restarts, and the instance is offline for a moment.",
    "error": "The last check or install failed; `error` says why.",
}
UPDATE_STEPS = [
    "Stop the running tasks first, with stop_tasks: the install is refused while tasks run. force=true "
    "stops them instead, and they are started again after the restart only if the app is set to (its "
    "setting Auto-Start Tasks on Restart): tasks stopped by a forced install were seen to stay stopped.",
    "Captcha harvesters are not in the API: close them in the app (Close All Harvesters). Seen: they "
    "stayed open, showing \"Solving Captcha\", while an install waited.",
    "After the install call, read check_update. \"ready\" means downloaded and not installed: it waits "
    "for a click on Install & Restart in the app, or for the app to be quit and opened again.",
    "Once the instance is back on the new version, start the tasks you want again.",
]


def _update_hints(status: dict[str, Any]) -> list[str]:
    hints = []
    state = str(status.get("state") or "")
    if state in _UPDATE_STATES:
        hints.append(_UPDATE_STATES[state])
    if status.get("runningTasks") and state in ("downloading", "verifying", "ready"):
        hints.append("Tasks are running: an update that finishes downloading while tasks run is not installed "
                     "(the API's description). Stop them, then call install_update again.")
    return hints


async def _watch_update(inst: str, before: Any, seconds: float) -> tuple[dict[str, Any] | None, bool]:
    """The update state after an install call: read every few seconds until it settles, the instance
    goes offline to restart, or `seconds` have passed. Returns the last state read (None if none
    could be) and whether the instance went offline."""
    status = None
    waited = 0.0
    while True:
        try:
            status = await client().update_status(inst)
        except StellarError as err:
            if err.code in ("not_found", "instance_offline", "instance_timeout"):
                return status, True
            raise
        state = status.get("state")
        if state in ("ready", "error") or (status.get("installed") != before and state in ("idle", "uptodate")):
            return status, False
        if waited >= seconds:
            return status, False
        await asyncio.sleep(UPDATE_POLL)
        waited += UPDATE_POLL


@_tool(destructive=True, title="Install updates")
async def install_update(force: bool = False, confirm: bool = False, instance: str | None = None) -> dict[str, Any]:
    """Download and install the available app and engine updates. Without confirm=true it only shows
    what would be installed, the groups that have running tasks, and the steps to take first.

    Stop the running tasks first (stop_tasks): the install is refused while tasks run. `force=true`
    stops them instead; they come back after the restart only if the app's Auto-Start Tasks on
    Restart setting says so, and tasks stopped this way were seen to stay stopped. Captcha
    harvesters are not in the API: close them in the app.

    With confirm=true the install is sent, and the state is then watched for up to 30 seconds. The
    answer says `installedNow` only when the instance reports the new versions. "ready" means the
    update is downloaded and waits for a click on Install & Restart in the app, or for the app to
    be quit and opened again: seen on macOS, where nothing else installed it."""
    inst = await _instance(instance)
    status = await client().update_status(inst)
    if not confirm:
        details: dict[str, Any] = dict(available=status.get("available"), installed=status.get("installed"),
                                       runningTasks=status.get("runningTasks"), force=force)
        if status.get("runningTasks"):
            found = await _running_groups(inst, [_group_row(g) for g in await client().task_groups(inst)],
                                          whole=True, after=None)
            details["runningGroups"] = [{k: g.get(k) for k in ("id", "name", "site", "running")} for g in found.get("groups") or []]
        hints = _update_hints(status)
        return _preview("install the available updates and restart the app or engine", **details,
                        steps=UPDATE_STEPS, **({"hints": hints} if hints else {}))
    before = status.get("installed")
    result = await client().install_update(inst, force)
    after, offline = await _watch_update(inst, before, UPDATE_WAIT)
    out: dict[str, Any] = {"sent": True, **(result if isinstance(result, dict) else {})}
    if offline:
        out.update(restarting=True, installedNow=False,
                   next="The instance went offline: it is restarting to install. list_instances shows it again once "
                        "it is back; check_update then gives the versions.")
        return out
    if after is not None:
        out.update(state=after.get("state"), installed=after.get("installed"), available=after.get("available"),
                   error=after.get("error"), runningTasks=after.get("runningTasks"))
    out["installedNow"] = bool(after and after.get("installed") != before)
    hints = _update_hints(after or {})
    if hints:
        out["hints"] = hints
    if not out["installedNow"]:
        out["next"] = ("Not installed yet. Read check_update in a minute; if it stays \"ready\", click Install & Restart "
                       "in the app, or quit the app and open it again.")
    else:
        out["next"] = "Start the tasks you want again: tasks stopped for the update do not come back by themselves."
    return out


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
