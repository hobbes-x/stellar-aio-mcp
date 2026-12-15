"""Put a task's `details` in the form the Stellar app stores, and catch what the API lets through.

The API checks that required fields are present and little else. Tested against a real instance:
a misspelt field name is stored and then ignored by the task; a choice that does not exist is
stored; yes/no given as the text "false" is stored as text; a start time given as text is dropped
without a word. The task is created all the same, and nothing says that it will not do what was
meant. So before anything is sent, every field is looked up in the site's schema:

- a name the mode does not have is refused, with the nearest names;
- a value of a `list` or `multilist` field must be one of its choices (case does not matter);
- a text must match its field's `pattern`, when the schema gives one that can be read (see
  `_pattern`: the one field that has a pattern today comes with an empty one);
- each value is put in the form the app's own New Task form stores for that kind of field;
- fields the form starts with a value for (`defaultValue`) are filled in when left out, because
  the API does not fill them in.
- a field the app's form would hide for the other values given (`showWhen`, `hideWhen`) gets a
  note: the app drops it.

`strict=False` lets unknown names and choices through, and a text its pattern refuses, for an app
newer than its schema; a note names each choice and text that went through that way.

The forms were read from tasks made in the app. One was checked the other way round (Shopify's
"Use Rakuten?": a task made here with a plain true showed the box ticked in the app, and read back
as true). A kind for which there is neither is not in SEND_AS: its values are sent as given, and a
note says so (UNVERIFIED). Every kind of the schemas seen so far is in SEND_AS; the note is there
for a kind a later schema brings.

Times come in three kinds, each read from a task made in the app on a US-English computer:
`daytime` (Start Time, End Time) is a list holding one text, weekday and time, ["Tuesday
12:00:00 AM"], the hour always in two digits (the app ignores "9:05:00 AM"), and an empty list
when not set; `datetime` (a reservation's Start Date) is the
text "01/05/2030 12:00:00 AM", month and day in two digits (the form's date picker always stores
midnight); `time` (Cart Scheduler) is a number, epoch seconds, and 0 when not
set. A text in another form is refused: the API stores it, and what the task then does is unknown.

A `bulk-csv` field (Use Bulk CSV List) is not a setting at all: the app's form makes one task per
line of it and stores no such field. The API does the same with `csvList` beside `details`.
"""
from __future__ import annotations

import difflib
import re
from datetime import datetime, tzinfo
from typing import Any

# Kinds of field whose stored form is known from tasks made in the app.
SEND_AS = {
    "input": "text",
    "number": "a number",
    "confirm": "true or false",
    "mattel-rlc-confirm": "true or false",   # Shopify's "Add Membership?"; the club is a field of its own
    "stanley-cashback-confirm": "true or false",   # Shopify's "Use Rakuten?"
    "list": "one of `choices`",
    "segmented": "one of `choices`",
    "multilist": "a list of `choices`",
    "account": "an account id from list_account_groups",
    "tags": 'a list of texts (product ids, codes), or ["tag:<tag group name or id>"] to follow a tag group',
    "multi-item": "a list of objects with the keys named in `columns`",
    "shopify-sites": "text",
    "check-input": "text (the box is ticked and holds this text); leave it out for an unticked box",
    "daytime": 'a list holding one text, the weekday and the time as the app writes them, the hour in two digits: ["Tuesday 09:05:00 AM"]',
    "datetime": 'text as the app writes it: "01/05/2030 12:00:00 AM" (month/day/year, month, day and hour in two digits, 12-hour clock, the app computer\'s time)',
    "time": "a moment: epoch seconds, or ISO 8601 text such as 2027-01-15T09:30 (no zone = your zone)",
    "bulk-csv": "not a setting: give the lines to create_tasks as `csv_list`, one task per line, columns as in `choices`",
}
UNVERIFIED = "not verified: copy the form from a task made in the app (get_task)"
_SWITCHES = ("confirm", "mattel-rlc-confirm", "stanley-cashback-confirm")   # a box that is ticked or not
_YES = {"true", "yes", "on", "1"}
_NO = {"false", "no", "off", "0"}
_NUMBER = re.compile(r"-?(\d+(\.\d*)?|\.\d+)")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_CLOCK = r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])"
_DAYTIME = re.compile(rf"\s*({'|'.join(_DAYS)})\s+{_CLOCK}\s*", re.IGNORECASE)
_DATETIME = re.compile(rf"\s*(\d{{1,2}})/(\d{{1,2}})/(\d{{4}})\s+{_CLOCK}\s*")
_DROP = object()


class FieldProblems(Exception):
    """Everything that is wrong with the given details, so that one answer names it all."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def send_as(field: dict[str, Any]) -> str:
    """How to write the field's value. A field with a pattern also gets what the app's form says
    of a text that does not match it (`patternError`), which is the only description of the
    pattern there is while the API sends the pattern itself empty."""
    how = SEND_AS.get(str(field.get("type")), UNVERIFIED)
    said = field.get("patternError")
    return f'{how}. The app\'s form checks it against a pattern and says: "{said}"' if isinstance(said, str) and said.strip() else how


def find_mode(modes: dict[str, Any], mode: str) -> str | None:
    """The mode's name as the schema spells it; None when the site has no such mode."""
    return next((name for name in modes if name.lower() == mode.strip().lower()), None)


def shape(spec: dict[str, Any], details: dict[str, Any] | None, *, strict: bool = True,
          fill_defaults: bool = True, where: str = "this mode",
          zone: tzinfo | None = None) -> tuple[dict[str, Any], list[str]]:
    """`details` in the app's form, and notes on what was changed. Raises FieldProblems.

    `spec` is one mode of a site schema. With `fill_defaults` (creating a task) fields left out
    are given the value the app's form starts with; without it (editing) only what is given is
    looked at. `zone` is the zone of a time written without one (None: this computer's)."""
    fields = {str(f.get("name")): f for f in spec.get("taskParams") or [] if f.get("name")}
    out: dict[str, Any] = {}
    notes: list[str] = []
    problems: list[str] = []
    for name, value in (details or {}).items():
        field = fields.get(name)
        if field is None:
            if strict:
                near = difflib.get_close_matches(name, list(fields), n=3, cutoff=0.6)
                hint = f" Did you mean {', '.join(near)}?" if near else ""
                problems.append(f"{where} has no field '{name}'.{hint} Its fields: {', '.join(fields) or 'none'}")
            else:
                out[name] = value
                notes.append(f"{name}: not in the schema, sent as given")
            continue
        if str(field.get("type")) == "bulk-csv":
            columns = ";".join(str(c).removeprefix("dynamic.") for c in field.get("choices") or []) or "as the form shows them"
            if strict:
                problems.append(f"{name}: not a setting of a task. The app's form makes one task per line of this list "
                                f"and stores no such field: give the lines to create_tasks as `csv_list` ({columns})")
                continue
            notes.append(f"{name}: not a setting the app stores, sent as given")
        try:
            shaped = _one(field, value, strict, creating=fill_defaults, zone=zone)
        except ValueError as exc:
            problems.append(f"{name}: {exc}")
            continue
        if shaped is _DROP:
            notes.append(f"{name}: empty, left out")
            continue
        if field.get("pattern") is not None and isinstance(shaped, str) and shaped:
            said = field.get("patternError")
            said = said.strip() if isinstance(said, str) and said.strip() else "It does not match the field's pattern"
            pattern = _pattern(field)
            if pattern is None:
                notes.append(f"{name}: the app's form checks this text against a pattern that could not be read from "
                             f'the schema, so it was not checked here. The form says: "{said}"')
            elif not pattern.search(shaped):
                if strict:
                    problems.append(f"{name}: {said} (got {shaped!r}; the schema's pattern is {pattern.pattern})")
                    continue
                notes.append(f"{name}: {shaped!r} does not match the schema's pattern ({said}); sent as given")
        if (shaped != value or type(shaped) is not type(value)) and not _only_options(field, value, shaped):
            notes.append(f"{name}: put in the app's form")
        if str(field.get("type")) not in SEND_AS:
            notes.append(f"{name}: a `{field.get('type')}` field, form {UNVERIFIED}")
        elif not strict and (why := _unlike(field, shaped)):
            notes.append(f"{name}: {why}; sent as given")
        out[name] = shaped
    if fill_defaults:
        for name, field in fields.items():
            if name in out or "defaultValue" not in field or name in (details or {}):
                continue
            try:
                shaped = _one(field, field["defaultValue"], strict=False, creating=True, zone=zone)
            except ValueError:
                continue
            if shaped is not _DROP:
                out[name] = shaped
                notes.append(f"{name}: left out, filled with the form's starting value {shaped!r}")
    if problems:
        raise FieldProblems(problems)
    for name in out:
        why = hidden(fields.get(name) or {}, out)
        if why:
            notes.append(f"{name}: the app's form hides this field {why}, and the app drops a hidden field")
    return out, notes


def shape_unlisted(modes: dict[str, Any], details: dict[str, Any] | None, held: list[dict[str, Any]], *,
                   where: str = "these tasks",
                   zone: tzinfo | None = None) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """`details` for tasks of a mode the schema no longer lists, checked against what there is.

    The app keeps tasks of a mode it has dropped from its schema, and they can still be edited, so
    there is no field list to look a change up in. Two things stand in for it:

    - a field that listed modes of the same site have, all as the same kind, is treated as they
      define it (their choices taken together): its value is put in the app's form and a choice
      none of them offers is refused;
    - any other field must be a setting the tasks already hold (`held`: the settings of the tasks
      read before the edit), and the value must be of the kind they hold there.

    Returns the details to send, notes, and the stand-in fields (for the caller's own checks of
    tag groups and accounts). Raises FieldProblems. A caller that wants no check sends as given."""
    listed: dict[str, list[dict[str, Any]]] = {}
    for spec in modes.values():
        for field in (spec or {}).get("taskParams") or []:
            if field.get("name"):
                listed.setdefault(str(field["name"]), []).append(field)
    theirs = sorted({str(key) for task in held for key in task})
    stand_ins: list[dict[str, Any]] = []
    by_tasks: dict[str, Any] = {}
    problems: list[str] = []
    for name, value in (details or {}).items():
        same = listed.get(name) or []
        if len({str(f.get("type")) for f in same}) == 1:
            field = {k: v for k, v in same[0].items() if k not in ("showWhen", "hideWhen", "defaultValue", "required")}
            choices = list(dict.fromkeys(c for f in same for c in f.get("choices") or [] if isinstance(c, (str, int, float))))
            stand_ins.append({**field, "choices": choices} if choices else field)
            continue
        stored = [task[name] for task in held if name in task]
        if not stored:
            near = difflib.get_close_matches(name, sorted(set(theirs) | set(listed)), n=3, cutoff=0.6)
            hint = f" Did you mean {', '.join(near)}?" if near else ""
            what = "the site's listed modes do not agree on what it is" if same else "no listed mode of the site has it"
            problems.append(f"{where}: the tasks hold no setting '{name}', and {what}.{hint} They hold: {', '.join(theirs) or 'nothing'}")
            continue
        kinds = {_kind(v) for v in stored if v not in (None, "", [], {})}
        given = _kind(value)
        if kinds and given is not None and value not in ("", [], {}) and given not in kinds:
            problems.append(f"{name}: the tasks hold {' or '.join(sorted(kinds))} there, and {given} was given")
            continue
        by_tasks[name] = value
    shaped: dict[str, Any] = {}
    notes: list[str] = []
    try:
        shaped, notes = shape({"taskParams": stand_ins}, {f["name"]: (details or {})[f["name"]] for f in stand_ins},
                              fill_defaults=False, where=where, zone=zone)
    except FieldProblems as exc:
        problems = exc.problems + problems
    if problems:
        raise FieldProblems(problems)
    out = {name: (shaped[name] if name in shaped else by_tasks[name]) for name in (details or {}) if name in shaped or name in by_tasks}
    a, b = [f["name"] for f in stand_ins], list(by_tasks)
    said = [f"{', '.join(a)}: checked as the site's listed modes define {'it' if len(a) == 1 else 'them'}"] if a else []
    said += [f"{', '.join(b)}: no listed mode has {'it' if len(b) == 1 else 'them'}, compared with what the tasks hold"] if b else []
    return out, said + notes, stand_ins


def _kind(value: Any) -> str | None:
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    return "an object" if isinstance(value, dict) else None


def hidden(field: dict[str, Any], values: dict[str, Any]) -> str:
    """Why the app's form would not show the field for these values; empty when it would.

    Tested: a field the form hides is dropped when the task is created (a max price on a task
    that only watches, for example). The schema writes a condition in three ways, each tested:
    {field: value}; {field: [values]}, where any of them will do and "" stands for a field left
    empty; and, for showWhen, a bare field name, meaning that field has a value. A hideWhen given
    as a bare field name was seen to drop nothing, so nothing is said for it."""
    show, hide = field.get("showWhen"), field.get("hideWhen")
    if isinstance(show, dict | str) and show and not _met(show, values):
        return "unless " + _conditions(show)
    if isinstance(hide, dict) and hide and _met(hide, values):
        return "while " + _conditions(hide)
    return ""


def _met(cond: dict[str, Any] | str, values: dict[str, Any]) -> bool:
    if isinstance(cond, str):
        return values.get(cond) not in (None, "", [], False)
    return all((("" if values.get(k) is None else values.get(k)) in v) if isinstance(v, list) else values.get(k) == v
               for k, v in cond.items())


def _conditions(cond: dict[str, Any] | str) -> str:
    if isinstance(cond, str):
        return f"{cond} is set"

    def one(value: Any) -> str:
        if isinstance(value, list):
            return "one of " + ", ".join("empty" if v == "" else repr(v) for v in value)
        return str(value).lower() if isinstance(value, bool) else repr(value)
    return " and ".join(f"{k} is {one(v)}" for k, v in cond.items())


def _one(field: dict[str, Any], value: Any, strict: bool, creating: bool, zone: tzinfo | None = None) -> Any:
    kind = str(field.get("type"))
    if value is None or (isinstance(value, str) and not value.strip()):
        if kind in ("number", *_SWITCHES, "input", "list", "segmented", "account", "shopify-sites", "check-input", "datetime"):
            # Nothing given. A new task simply does not have the field; on an edit the app's own
            # form stores an empty text, which is how it writes "not set".
            return _DROP if creating else ""
        if kind in ("daytime", "time"):
            # The app's form writes "not set" as an empty list for a start or end time, 0 for a `time`.
            return _DROP if creating else ([] if kind == "daytime" else 0)
        return value
    if kind == "number":
        return _number(value)
    if kind in _SWITCHES:
        return _yes_no(value)
    if kind in ("input", "shopify-sites", "account", "check-input"):
        return _text(value)
    if kind in ("list", "segmented"):
        return _choice(field, value, strict)
    if kind == "multilist":
        entries = value if isinstance(value, list) else [value]
        return [{"value": _choice(field, e.get("value") if isinstance(e, dict) else e, strict)} for e in entries]
    if kind == "multi-item":
        return _items(field, value, strict)
    if kind == "tags":
        return [_option(entry) for entry in (value if isinstance(value, list) else [value])]
    if kind == "daytime":
        # The app drops anything that is not a list. Its own form writes a list of one text.
        return [_seen(e, _daytime, 'a weekday and a time as the app writes them, "Tuesday 12:00:00 AM"', strict)
                for e in (value if isinstance(value, list) else [value])]
    if kind == "datetime":
        return _seen(value, _datetime, 'a date and a time as the app writes them, "01/05/2030 12:00:00 AM" '
                     "(month/day/year, 12-hour clock)", strict)
    if kind == "time":
        return _seconds(value, zone)
    return value


def _seen(value: Any, read: Any, form: str, strict: bool) -> Any:
    """A text in the one form the app was seen to write; refused in another form, unless not strict."""
    shaped = read(value) if isinstance(value, str) else None
    if shaped is not None:
        return shaped
    if strict:
        raise ValueError(f"must be {form}, got {value!r}. The API stores any text, and what the task does with "
                         "another form is not known")
    return value


def _clock(hour: str, minute: str, second: str | None, half: str, *, two_digits: bool = False) -> str | None:
    """The time, seconds added. With `two_digits` the hour is padded, which a start or end time
    needs: the app honours "09:05:00 AM" and ignores "9:05:00 AM" without a word (measured by
    starting tasks: with the short form a task started at once and did not stop at its end time,
    as with a text that is no time at all). A date is padded too (see `_datetime`)."""
    if not (1 <= int(hour) <= 12 and int(minute) < 60 and int(second or 0) < 60):
        return None
    return f"{int(hour):02d}:{minute}:{second or '00'} {half.upper()}" if two_digits else f"{hour}:{minute}:{second or '00'} {half.upper()}"


def _daytime(text: str) -> str | None:
    found = _DAYTIME.fullmatch(text)
    clock = _clock(*found.groups()[1:], two_digits=True) if found else None
    return f"{found.group(1).capitalize()} {clock}" if found and clock else None


def _datetime(text: str) -> str | None:
    found = _DATETIME.fullmatch(text)
    if not found:
        return None
    # Month and day in two digits: a task made in the app holds "01/05/2027 12:00:00 AM". The hour
    # is padded the same way; the form's date picker stores midnight only, so no task made in the
    # app shows an hour of one digit, and a start or end time is known to need two.
    month, day, year = found.groups()[:3]
    clock = _clock(*found.groups()[3:], two_digits=True)
    if not clock or not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return None
    return f"{int(month):02d}/{int(day):02d}/{year} {clock}"


def _seconds(value: Any, zone: tzinfo | None) -> int:
    """Epoch seconds, which is how the app's form stores a `time` (Cart Scheduler).

    A number of the size of epoch milliseconds is taken as milliseconds; a text is ISO 8601, read
    in `zone` when it names none."""
    if isinstance(value, bool):
        raise ValueError("must be a moment, not true or false")
    if isinstance(value, str) and _NUMBER.fullmatch(value.strip()):
        value = float(value.strip())
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError(f"must be a moment, got {value!r}")
        return int(value // 1000 if value >= 100_000_000_000 else value)
    try:
        moment = datetime.fromisoformat(value.strip()) if isinstance(value, str) else None
    except ValueError:
        moment = None
    if moment is None:
        raise ValueError(f"must be a moment: epoch seconds, or ISO 8601 such as 2027-01-15T09:30, got {value!r}")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone) if zone else moment.astimezone()
    return int(moment.timestamp())


_JS_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


def _pattern(field: dict[str, Any]) -> re.Pattern[str] | None:
    """The field's `pattern` as Python reads it; None when it cannot be used.

    Seen on a real instance: one field has a pattern (Shopify's Price Check, in two modes), and the
    API sends it as an empty object, `{}`, which is what a regular expression of JavaScript becomes
    in JSON. Only `patternError` says what it wants ("Must be a price range like 100-500"). So this
    reads what a later version may send: the pattern as text, bare or written `/.../flags`. What
    Python cannot compile is not used either: the two languages do not write every pattern alike.
    It is searched for, not matched from end to end, which is how JavaScript tests a text, and a
    digit or a word character is an ASCII one, as there."""
    given = field.get("pattern")
    if not isinstance(given, str) or not given.strip():
        return None
    source, flags = given, re.ASCII
    literal = re.fullmatch(r"/(.+)/([a-z]*)", given, re.DOTALL)
    if literal:
        source = literal.group(1)
        for letter in literal.group(2):
            flags |= _JS_FLAGS.get(letter, 0)
    try:
        return re.compile(source, flags)
    except (re.error, RecursionError, OverflowError):
        return None


def refused_by_pattern(field: dict[str, Any], text: str) -> bool:
    """True when the field has a pattern that can be read and the text does not match it."""
    pattern = _pattern(field)
    return bool(pattern and not pattern.search(text))


def _unlike(field: dict[str, Any], shaped: Any) -> str:
    """Why a value sent without the checks is not what the schema describes: a choice it does not
    list, a time not in the form the app was seen to write. Empty when there is nothing to say."""
    kind = str(field.get("type"))
    if kind in ("list", "segmented", "multilist"):
        choices = _choices(field)
        given = [e.get("value") if isinstance(e, dict) else e for e in shaped] if isinstance(shaped, list) else [shaped]
        off = [g for g in given if choices and g not in ("", None) and g not in choices]
        if off:
            return f"{', '.join(repr(g) for g in off)} {'is' if len(off) == 1 else 'are'} not among the schema's choices"
    if kind == "daytime" and not all(isinstance(e, str) and _daytime(e) for e in shaped):
        return 'not the form the app writes, ["Tuesday 12:00:00 AM"]'
    if kind == "datetime" and not (isinstance(shaped, str) and _datetime(shaped)):
        return 'not the form the app writes, "01/05/2030 12:00:00 AM"'
    return ""


def _option(entry: Any) -> Any:
    """One entry of a `tags` field as the app's own form stores it.

    Tested: the API puts the entries of a product list in this form itself and stores those of
    any other list as given, and the app does not start a task whose list of discount codes is
    plain text ("Start Failed - Corrupted Task Data"). Written here, both come out the same."""
    if isinstance(entry, bool) or not isinstance(entry, (str, int, float)):
        return entry                    # already an object
    text = _text(entry).strip()
    if text.lower().startswith("tag:"):
        return text                     # a reference to a tag group, which the server looks up
    return {"label": text, "value": text, "__isNew__": True}


def _only_options(field: dict[str, Any], value: Any, shaped: Any) -> bool:
    """True when a `tags` value was given as the list of texts it is asked for: nothing to note."""
    return (str(field.get("type")) == "tags" and isinstance(value, list) and len(value) == len(shaped)
            and all(s == v or (isinstance(v, str) and isinstance(s, dict) and s.get("value") == v)
                    for v, s in zip(value, shaped, strict=True)))


def _number(value: Any) -> int | float:
    if isinstance(value, bool):
        raise ValueError("must be a number, not true or false")
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip() if isinstance(value, str) else ""
    if not _NUMBER.fullmatch(text):
        raise ValueError(f"must be a number, got {value!r}")
    number = float(text)
    return int(number) if number.is_integer() and "." not in text else number


def _yes_no(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    word = str(value).strip().lower() if isinstance(value, (str, int)) else ""
    if word in _YES:
        return True
    if word in _NO:
        return False
    raise ValueError(f"must be true or false, got {value!r}")


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"must be text, got {type(value).__name__}")
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _choices(field: dict[str, Any]) -> list[str]:
    return [str(c.get("name")) if isinstance(c, dict) else str(c) for c in field.get("choices") or []]


def _choice(field: dict[str, Any], value: Any, strict: bool) -> str:
    text = _text(value)
    choices = _choices(field)
    if not choices:
        return text
    for choice in choices:
        if choice == text:
            return choice
    for choice in choices:
        if choice.strip().lower() == text.strip().lower():
            return choice
    if not strict:
        return text
    shown = ", ".join(choices[:40]) + (f", and {len(choices) - 40} more" if len(choices) > 40 else "")
    raise ValueError(f"{text!r} is not one of its choices: {shown}")


def _items(field: dict[str, Any], value: Any, strict: bool) -> list[dict[str, Any]]:
    columns = {str(c.get("key")): c for c in field.get("columns") or [] if c.get("key")}
    first_text = next((k for k, c in columns.items() if c.get("type") == "text"), None)
    rows = value if isinstance(value, list) else [value]
    out = []
    for number, row in enumerate(rows, 1):
        if isinstance(row, (str, int)) and not isinstance(row, bool) and first_text:
            row = {first_text: str(row)}
        if not isinstance(row, dict):
            raise ValueError(f"item {number} must be an object with the keys {', '.join(columns) or 'of the field'}")
        shaped = {}
        for key, cell in row.items():
            column = columns.get(key)
            if column is None:
                if strict and columns:
                    raise ValueError(f"item {number} has no key '{key}'. Its keys: {', '.join(columns)}")
                shaped[key] = cell
            elif column.get("type") == "number" and cell not in (None, ""):
                shaped[key] = _number(cell)
            else:
                shaped[key] = cell
        for key, column in columns.items():
            needed = column.get("required") or (column.get("requiredOnFirst") and number == 1)
            if needed and shaped.get(key) in (None, "", []):
                if column.get("showIfSiteIncludes"):
                    continue
                raise ValueError(f"item {number} needs '{key}'")
        out.append(shaped)
    return out
