"""fields.shape: a task's settings in the form the app stores, and what is refused. No network."""
import pytest

from stellar_aio_mcp import fields
from stellar_aio_mcp.fields import FieldProblems, shape, shape_unlisted


def mode(*params):
    return {"taskParams": list(params)}


def one(kind, value, **more):
    """Shape a single field called `f` of the given kind; the shaped value."""
    out, _ = shape(mode({"type": kind, "name": "f", **more}), {"f": value})
    return out.get("f", "<left out>")


def refused(kind, value, **more):
    with pytest.raises(FieldProblems) as caught:
        shape(mode({"type": kind, "name": "f", **more}), {"f": value})
    return caught.value.problems[0]


@pytest.mark.parametrize("given, stored", [
    (3000, 3000), ("3000", 3000), (" 12 ", 12), ("10.50", 10.5), (10.5, 10.5), ("-1", -1), ("0", 0), (".5", 0.5), ("7.", 7.0),
])
def test_a_number_is_stored_as_a_number(given, stored):
    result = one("number", given)
    assert result == stored and type(result) is type(stored)


@pytest.mark.parametrize("given", ["abc", "1e3", "12px", True, [1], {"a": 1}, "1,000"])
def test_what_is_not_a_number_is_refused(given):
    assert "must be a number" in refused("number", given)


@pytest.mark.parametrize("given, stored", [
    (True, True), (False, False), ("true", True), ("FALSE", False), ("yes", True), ("no", False), ("on", True),
    ("off", False), (1, True), (0, False), ("1", True), ("0", False),
])
def test_yes_or_no_is_stored_as_true_or_false(given, stored):
    assert one("confirm", given) is stored


@pytest.mark.parametrize("given", ["maybe", 2, [True], "y"])
def test_what_is_not_yes_or_no_is_refused(given):
    assert "must be true or false" in refused("confirm", given)


def test_text_stays_text_and_a_number_given_for_text_becomes_text():
    assert one("input", "12345678") == "12345678"
    assert one("input", 12345678) == "12345678"
    assert one("input", 2.0) == "2"
    assert one("input", 2.5) == "2.5"
    assert "must be text" in refused("input", ["a"])
    assert "must be text" in refused("input", True)
    assert one("account", "acc-1") == "acc-1" and one("shopify-sites", "shop.example") == "shop.example"


def test_a_choice_must_exist_and_is_written_as_the_schema_spells_it():
    assert one("list", "imap", choices=["IMAP", "api"]) == "IMAP"
    assert one("list", "api", choices=["IMAP", "api"]) == "api"
    assert one("segmented", "tags", choices=["Single SKU", "Tags"]) == "Tags"
    assert one("list", 9.5, choices=["9", "9.5"]) == "9.5"
    assert refused("list", "Mars", choices=["US", "CA"]) == "f: 'Mars' is not one of its choices: US, CA"
    assert one("list", "anything", choices=[]) == "anything"      # no choices given: nothing to check against


def test_a_long_list_of_choices_is_cut_in_the_message():
    problem = refused("list", "x", choices=[str(n) for n in range(100)])
    assert "38, 39, and 60 more" in problem


def test_choices_written_as_objects_are_read_by_their_name():
    choices = ["dynamic.sku", {"name": "dynamic.offerId", "showWhen": {"monitorMethod": "atc"}}]
    assert one("list", "DYNAMIC.OFFERID", choices=choices) == "dynamic.offerId"


def test_several_choices_are_stored_as_the_app_stores_them():
    sizes = ["Random", "09.0", "09.5"]
    assert one("multilist", ["random", "09.5"], choices=sizes) == [{"value": "Random"}, {"value": "09.5"}]
    assert one("multilist", "09.0", choices=sizes) == [{"value": "09.0"}]
    assert one("multilist", [{"value": "09.5"}], choices=sizes) == [{"value": "09.5"}]
    assert "'9.5' is not one of its choices" in refused("multilist", ["9.5"], choices=sizes)


ITEMS = {"columns": [{"key": "input", "type": "text", "required": True},
                     {"key": "color", "type": "text", "showIfSiteIncludes": "supreme.com"},
                     {"key": "qty", "type": "number", "requiredOnFirst": True, "inheritFromFirst": True}]}


def test_items_are_objects_with_the_keys_of_their_columns():
    assert one("multi-item", [{"input": "72-10096-101", "qty": "2"}, {"input": "72-1"}], **ITEMS) == [
        {"input": "72-10096-101", "qty": 2}, {"input": "72-1"}]
    assert one("multi-item", {"input": "x", "qty": 1}, **ITEMS) == [{"input": "x", "qty": 1}]
    assert one("multi-item", [{"input": "x", "qty": 1}, "y"], **ITEMS) == [{"input": "x", "qty": 1}, {"input": "y"}]
    assert "item 1 needs 'qty'" in refused("multi-item", ["x"], **ITEMS)
    assert "item 2 needs 'input'" in refused("multi-item", [{"input": "x", "qty": 1}, {"qty": 2}], **ITEMS)
    assert "item 1 has no key 'quantity'. Its keys: input, color, qty" in refused("multi-item", [{"input": "x", "quantity": 1}], **ITEMS)
    assert "must be a number" in refused("multi-item", [{"input": "x", "qty": "two"}], **ITEMS)


def option(text):
    return {"label": text, "value": text, "__isNew__": True}


def test_a_list_of_texts_is_written_as_the_apps_own_options():
    assert one("tags", "12345678") == [option("12345678")]
    assert one("tags", [" 1 ", 2]) == [option("1"), option("2")]
    assert one("tags", ["1", "tag:Consoles"]) == [option("1"), "tag:Consoles"]      # the server looks the tag group up
    assert one("tags", [option("1"), {"label": "Consoles", "value": "tag:tg9"}]) == [option("1"), {"label": "Consoles", "value": "tag:tg9"}]


def test_a_list_given_as_the_texts_it_asks_for_makes_no_note():
    # Seen on a real instance: a list of discount codes stored as plain text keeps the task from starting.
    spec = mode({"type": "tags", "name": "inputList"}, {"type": "tags", "name": "discountList"})
    out, notes = shape(spec, {"inputList": ["1", "2"], "discountList": ["CODE"]})
    assert out == {"inputList": [option("1"), option("2")], "discountList": [option("CODE")]}
    assert notes == []
    assert shape(spec, {"inputList": "1"})[1] == ["inputList: put in the app's form"]
    assert shape(spec, {"inputList": [1]})[1] == ["inputList: put in the app's form"]


def test_a_start_time_is_a_list_of_one_text_the_weekday_and_the_time_as_the_app_writes_them():
    assert one("daytime", ["Tuesday 12:00:00 AM"]) == ["Tuesday 12:00:00 AM"]
    assert one("daytime", "Tuesday 12:00:00 AM") == ["Tuesday 12:00:00 AM"]       # the app drops anything that is not a list
    assert one("daytime", "friday 9:05 pm") == ["Friday 09:05:00 PM"]               # case, seconds and a one-digit hour are put right
    assert one("daytime", "Friday 09:05:00 PM") == ["Friday 09:05:00 PM"] and one("daytime", "Friday 12:05 am") == ["Friday 12:05:00 AM"]
    assert one("daytime", "Monday 09:05:00 am") == ["Monday 09:05:00 AM"]           # an hour already in two digits stays
    # Every day of the week. Versions up to 0.2.0 named Tuesday twice and Thursday not at all, and so
    # refused a start or end time on a Thursday.
    for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"):
        assert one("daytime", f"{day.lower()} 9:05 am") == [f"{day} 09:05:00 AM"]
    assert len(set(fields._DAYS)) == 7
    assert one("daytime", []) == []
    for wrong in ("09:00", "2030-01-01T09:00", "Tuesday 13:00:00 PM", "Someday 9:00:00 AM", "Tuesday 9:61:00 AM", "Tuesday"):
        assert "must be a weekday and a time as the app writes them" in refused("daytime", wrong)
    assert "must be a weekday" in refused("daytime", [{"day": "Tuesday"}])
    out, notes = shape(mode({"type": "daytime", "name": "f"}), {"f": "09:00"}, strict=False)
    assert out == {"f": ["09:00"]} and 'f: not the form the app writes, ["Tuesday 12:00:00 AM"]; sent as given' in notes


def test_a_date_is_the_text_the_app_writes():
    assert one("datetime", "12/31/2030 12:00:00 AM") == "12/31/2030 12:00:00 AM"
    # Month, day and hour go out in two digits: a task made in the app holds "01/05/2027 12:00:00 AM".
    assert one("datetime", "1/5/2027 9:05 pm") == "01/05/2027 09:05:00 PM" and one("datetime", "01/05/2027 09:05:00 PM") == "01/05/2027 09:05:00 PM"
    assert one("datetime", "1/1/2027 12:00:00 am") == "01/01/2027 12:00:00 AM"
    for wrong in ("2030-01-01", "2030-01-01T09:00", "13/1/2030 9:00:00 AM", "1/32/2030 9:00:00 AM", "1/1/2030 13:00:00 PM", "1/1/2030", 20300101):
        assert "must be a date and a time as the app writes them" in refused("datetime", wrong)
    out, notes = shape(mode({"type": "datetime", "name": "f"}), {"f": "2030-01-01"}, strict=False)
    assert out == {"f": "2030-01-01"} and 'f: not the form the app writes, "01/05/2030 12:00:00 AM"; sent as given' in notes


def test_a_moment_is_stored_as_epoch_seconds():
    from zoneinfo import ZoneInfo
    spec = mode({"type": "time", "name": "cartSchedulerStart"})
    eastern = ZoneInfo("America/New_York")
    # A moment, and what a task holds for it: epoch seconds.
    assert shape(spec, {"cartSchedulerStart": "2027-01-15T09:30"}, zone=eastern)[0] == {"cartSchedulerStart": 1800023400}
    assert shape(spec, {"cartSchedulerStart": "2027-01-15T14:30:00+00:00"}, zone=eastern)[0] == {"cartSchedulerStart": 1800023400}
    assert one("time", 1800023400) == 1800023400 and one("time", "1800023400") == 1800023400
    assert one("time", 1800023400000) == 1800023400            # milliseconds, by their size
    assert one("time", 0) == 0                                 # how the app writes "not set"
    for wrong in ("soon", "9:30 PM", True, -5, ["2027-01-15"]):
        assert "must be a moment" in refused("time", wrong)


def test_a_ticked_box_with_a_text_is_stored_as_the_text():
    out, notes = shape(mode({"type": "check-input", "name": "discount"}), {"discount": "SAVE10"})
    assert out == {"discount": "SAVE10"} and notes == []
    assert one("check-input", 1234) == "1234" and one("check-input", "") == "<left out>"
    assert shape(mode({"type": "check-input", "name": "f"}), {"f": ""}, fill_defaults=False)[0] == {"f": ""}


def test_a_time_that_is_not_given_is_left_out_of_a_new_task_and_cleared_on_an_edit():
    spec = mode({"type": "daytime", "name": "startTime"}, {"type": "time", "name": "cartSchedulerStart"}, {"type": "datetime", "name": "startDate"})
    nothing = {"startTime": "", "cartSchedulerStart": None, "startDate": ""}
    assert shape(spec, nothing)[0] == {}
    assert shape(spec, nothing, fill_defaults=False)[0] == {"startTime": [], "cartSchedulerStart": 0, "startDate": ""}


def test_a_csv_list_is_not_a_setting_and_the_answer_says_where_it_goes():
    spec = mode({"type": "bulk-csv", "name": "csvList", "choices": ["dynamic.sku", "name", "dynamic.maxPrice", "dynamic.offerId"]})
    with pytest.raises(FieldProblems) as caught:
        shape(spec, {"csvList": "1;a;2;b"})
    assert "not a setting of a task" in str(caught.value) and "`csv_list` (sku;name;maxPrice;offerId)" in str(caught.value)
    out, notes = shape(spec, {"csvList": "1;a;2;b"}, strict=False)
    assert out == {"csvList": "1;a;2;b"} and notes == ["csvList: not a setting the app stores, sent as given"]
    assert fields.send_as(spec["taskParams"][0]).startswith("not a setting")


def test_a_kind_nobody_has_checked_is_sent_as_given_and_the_note_says_so():
    """Every kind of the schemas seen so far has a verified form. A later schema may bring another."""
    out, notes = shape(mode({"type": "some-later-kind", "name": "extra"}), {"extra": "yes"})
    assert out == {"extra": "yes"}                       # as given: not turned into true
    assert notes == ["extra: a `some-later-kind` field, form not verified: copy the form from a task made in the app (get_task)"]
    assert fields.send_as({"type": "some-later-kind"}).startswith("not verified")
    assert fields.send_as({"type": "number"}) == "a number"


def test_the_cashback_box_of_one_store_is_a_plain_yes_or_no():
    """Shopify's "Use Rakuten?". Checked the other way round: a task made through the connector with
    a plain `true` showed the box ticked in the app, and the setting read back as `true`."""
    spec = mode({"type": "stanley-cashback-confirm", "name": "isRakuten"})
    assert shape(spec, {"isRakuten": True}) == ({"isRakuten": True}, [])
    out, notes = shape(spec, {"isRakuten": "yes"})
    assert out == {"isRakuten": True} and notes == ["isRakuten: put in the app's form"]
    assert shape(spec, {"isRakuten": "false"})[0] == {"isRakuten": False}
    assert fields.send_as({"type": "stanley-cashback-confirm"}) == "true or false"
    assert "must be true or false" in refused("stanley-cashback-confirm", "maybe")
    # Left empty: no such setting on a new task, an empty text on an edit (which is what a task
    # made in the app with the box unticked was seen to hold).
    assert shape(spec, {"isRakuten": ""}) == ({}, ["isRakuten: empty, left out"])
    assert shape(spec, {"isRakuten": ""}, fill_defaults=False)[0] == {"isRakuten": ""}


def test_the_membership_box_of_one_store_is_a_plain_yes_or_no():
    """A task made in the app with the box ticked holds `true`, and the club in a field of its own."""
    spec = mode({"type": "mattel-rlc-confirm", "name": "addMattelMembership"},
                {"type": "list", "name": "mattelMembership", "choices": ["Red Line Club", "Club Grayskull"]})
    out, notes = shape(spec, {"addMattelMembership": True, "mattelMembership": "Red Line Club"})
    assert out == {"addMattelMembership": True, "mattelMembership": "Red Line Club"} and notes == []
    out, _ = shape(spec, {"addMattelMembership": "yes", "mattelMembership": "red line club"})
    assert out == {"addMattelMembership": True, "mattelMembership": "Red Line Club"}
    assert fields.send_as({"type": "mattel-rlc-confirm"}) == "true or false"
    assert "must be true or false" in refused("mattel-rlc-confirm", "maybe")


def test_an_unknown_name_is_refused_with_the_nearest_names_and_all_the_fields():
    spec = mode({"type": "number", "name": "maxPrice"}, {"type": "number", "name": "delay"})
    with pytest.raises(FieldProblems) as caught:
        shape(spec, {"maxPrise": 1, "dely": 2, "zzz": 3}, where="Macys/monitor")
    a, b, c = caught.value.problems
    assert a == "Macys/monitor has no field 'maxPrise'. Did you mean maxPrice? Its fields: maxPrice, delay"
    assert "Did you mean delay?" in b
    assert "Did you mean" not in c


def test_field_names_are_case_sensitive_like_the_apps():
    with pytest.raises(FieldProblems, match="Did you mean maxPrice"):
        shape(mode({"type": "number", "name": "maxPrice"}), {"maxprice": 1})


def test_not_strict_lets_unknown_names_and_choices_through_but_still_refuses_nonsense():
    spec = mode({"type": "list", "name": "region", "choices": ["US"]}, {"type": "number", "name": "delay"})
    out, notes = shape(spec, {"region": "Mars", "extra": {"a": 1}}, strict=False)
    assert out == {"region": "Mars", "extra": {"a": 1}}
    assert notes == ["region: 'Mars' is not among the schema's choices; sent as given", "extra: not in the schema, sent as given"]
    with pytest.raises(FieldProblems, match="must be a number"):
        shape(spec, {"delay": "soon"}, strict=False)


def test_a_choice_sent_without_the_check_is_named_in_the_notes():
    """With strict off nothing is refused, so the answer has to say what went out that the schema
    does not list: the choice that was meant (a harvester's browser the schema does not name) and
    the one that was a slip."""
    spec = mode({"type": "list", "name": "shapeBrowser", "choices": ["Chrome", "Firefox"]},
                {"type": "segmented", "name": "kind", "choices": ["Single SKU", "Tags"]},
                {"type": "multilist", "name": "sizes", "choices": ["Random", "09.0"]},
                {"type": "list", "name": "free", "choices": []})
    out, notes = shape(spec, {"shapeBrowser": "Arc", "kind": "tags", "sizes": ["random", "12"], "free": "x"}, strict=False)
    assert out == {"shapeBrowser": "Arc", "kind": "Tags", "sizes": [{"value": "Random"}, {"value": "12"}], "free": "x"}
    assert "shapeBrowser: 'Arc' is not among the schema's choices; sent as given" in notes
    assert "sizes: '12' is not among the schema's choices; sent as given" in notes
    assert not [n for n in notes if n.startswith(("kind: 'Tags' is not", "free:"))]
    # A choice the schema lists makes no such note, and nor does a field cleared on an edit.
    assert shape(spec, {"shapeBrowser": "firefox"}, strict=False) == ({"shapeBrowser": "Firefox"}, ["shapeBrowser: put in the app's form"])
    assert shape(spec, {"shapeBrowser": ""}, strict=False, fill_defaults=False) == ({"shapeBrowser": ""}, [])
    # Checked, the same value is refused, and the choices are named.
    with pytest.raises(FieldProblems, match="shapeBrowser: 'Arc' is not one of its choices: Chrome, Firefox"):
        shape(spec, {"shapeBrowser": "Arc"})


PRICE = {"type": "check-input", "name": "priceCheck", "patternError": "Must be a price range like 100-500"}


def test_a_text_must_match_the_pattern_of_its_field_and_the_refusal_is_the_schemas_own_message():
    spec = mode({**PRICE, "pattern": r"^\d+-\d+$"})
    assert shape(spec, {"priceCheck": "100-500"}) == ({"priceCheck": "100-500"}, [])
    with pytest.raises(FieldProblems) as caught:
        shape(spec, {"priceCheck": "cheap"})
    assert caught.value.problems == [r"priceCheck: Must be a price range like 100-500 (got 'cheap'; the schema's pattern is ^\d+-\d+$)"]
    # A pattern without the schema's message still refuses, in words of its own.
    with pytest.raises(FieldProblems, match="f: It does not match the field's pattern"):
        shape(mode({"type": "input", "name": "f", "pattern": "^a+$"}), {"f": "b"})
    # It is searched for, as JavaScript tests a text: a pattern without anchors is met anywhere.
    assert one("input", "see 12 here", pattern=r"\d\d") == "see 12 here"
    # A digit is an ASCII digit, as in JavaScript.
    assert "pattern" in refused("input", "\u0661\u0662", pattern=r"^\d+$")


def test_not_strict_sends_a_text_its_pattern_refuses_and_says_so():
    spec = mode({**PRICE, "pattern": r"^\d+-\d+$"})
    out, notes = shape(spec, {"priceCheck": "cheap"}, strict=False)
    assert out == {"priceCheck": "cheap"}
    assert notes == ["priceCheck: 'cheap' does not match the schema's pattern (Must be a price range like 100-500); sent as given"]


def test_a_pattern_written_as_javascript_writes_one_is_read_with_its_flags():
    assert one("input", "ABC", pattern="/^abc$/i") == "ABC"
    assert "pattern" in refused("input", "ABC", pattern="/^abc$/")
    assert "pattern" in refused("input", "abd", pattern="/^abc$/gi")       # a flag with no meaning here is passed over


@pytest.mark.parametrize("pattern", [{}, "(?<n>x", "[", "", 5, ["^a$"]])
def test_a_pattern_that_cannot_be_read_is_passed_over_and_the_note_gives_the_forms_message(pattern):
    """Seen on a real instance: the one field with a pattern comes with `{}`, which is what a regular
    expression of JavaScript becomes in JSON. Nothing can be checked then, and nothing is refused."""
    out, notes = shape(mode({**PRICE, "pattern": pattern}), {"priceCheck": "anything"})
    assert out == {"priceCheck": "anything"}
    assert notes == ["priceCheck: the app's form checks this text against a pattern that could not be read from the schema, "
                     'so it was not checked here. The form says: "Must be a price range like 100-500"']


def test_a_pattern_is_asked_only_of_a_text_that_is_there():
    spec = mode({**PRICE, "pattern": r"^\d+-\d+$"}, {"type": "number", "name": "n", "pattern": "^1$"},
                {"type": "input", "name": "plain", "pattern": None})
    assert shape(spec, {"priceCheck": ""}) == ({}, ["priceCheck: empty, left out"])          # an unticked box
    assert shape(spec, {"priceCheck": ""}, fill_defaults=False) == ({"priceCheck": ""}, [])   # cleared on an edit
    assert shape(spec, {"n": 5, "plain": "x"}) == ({"n": 5, "plain": "x"}, [])


def test_send_as_gives_the_forms_message_for_a_field_with_a_pattern():
    assert fields.send_as({**PRICE, "pattern": {}}) == (
        "text (the box is ticked and holds this text); leave it out for an unticked box. "
        'The app\'s form checks it against a pattern and says: "Must be a price range like 100-500"')
    assert fields.send_as({"type": "check-input", "name": "discount"}) == fields.SEND_AS["check-input"]


def test_defaults_are_filled_in_the_apps_form_only_for_what_was_left_out():
    spec = mode({"type": "number", "name": "delay", "defaultValue": "3000"}, {"type": "number", "name": "qty", "defaultValue": "1"},
                {"type": "list", "name": "method", "defaultValue": "IMAP", "choices": ["IMAP", "api"]},
                {"type": "input", "name": "partySize", "defaultValue": "2"}, {"type": "number", "name": "maxPrice"})
    out, notes = shape(spec, {"qty": 4})
    assert out == {"qty": 4, "delay": 3000, "method": "IMAP", "partySize": "2"}
    assert len(notes) == 3 and all("filled with the form's starting value" in note for note in notes)
    assert shape(spec, {"qty": 4}, fill_defaults=False) == ({"qty": 4}, [])


def test_an_empty_value_is_left_out_of_a_new_task_and_kept_empty_in_an_edit():
    spec = mode({"type": "number", "name": "maxPrice"}, {"type": "confirm", "name": "useApp"}, {"type": "input", "name": "zip"})
    out, notes = shape(spec, {"maxPrice": "", "useApp": None, "zip": "  "})
    assert out == {} and len(notes) == 3
    assert shape(spec, {"maxPrice": ""}, fill_defaults=False)[0] == {"maxPrice": ""}


def test_a_field_given_empty_on_purpose_is_not_given_its_default():
    spec = mode({"type": "number", "name": "delay", "defaultValue": "3000"})
    assert shape(spec, {"delay": ""})[0] == {}          # the API then says the field is required


def test_no_details_at_all_still_gets_the_defaults():
    assert shape(mode({"type": "number", "name": "delay", "defaultValue": "3000"}), None)[0] == {"delay": 3000}
    assert shape(mode(), None) == ({}, [])


def test_the_mode_is_found_whatever_the_case():
    assert fields.find_mode({"monitor": {}, "Account-Gen": {}}, " ACCOUNT-gen ") == "Account-Gen"
    assert fields.find_mode({"monitor": {}}, "checkout") is None


def test_a_field_the_apps_form_would_hide_is_sent_with_a_note_that_the_app_drops_it():
    spec = mode({"type": "confirm", "name": "isWatchTask"}, {"type": "number", "name": "maxPrice", "hideWhen": {"isWatchTask": True}},
                {"type": "confirm", "name": "endless"}, {"type": "number", "name": "endlessLimit", "showWhen": {"endless": True}})
    out, notes = shape(spec, {"isWatchTask": True, "maxPrice": 10, "endlessLimit": 3})
    assert out == {"isWatchTask": True, "maxPrice": 10, "endlessLimit": 3}
    assert notes == [
        "maxPrice: the app's form hides this field while isWatchTask is true, and the app drops a hidden field",
        "endlessLimit: the app's form hides this field unless endless is true, and the app drops a hidden field"]
    assert shape(spec, {"isWatchTask": False, "maxPrice": 10, "endless": "yes", "endlessLimit": 3})[1] == ["endless: put in the app's form"]


def test_hidden_is_judged_on_the_values_after_defaults():
    spec = mode({"type": "segmented", "name": "inputMode", "defaultValue": "Single SKU", "choices": ["Single SKU", "Tags"]},
                {"type": "tags", "name": "inputList", "showWhen": {"inputMode": "Tags"}},
                {"type": "input", "name": "sku", "hideWhen": {"inputMode": "Tags"}})
    _, notes = shape(spec, {"inputList": ["1"], "sku": "2"})
    assert any(note.startswith("inputList: the app's form hides this field unless inputMode is 'Tags'") for note in notes)
    assert not any(note.startswith("sku:") for note in notes)
    _, notes = shape(spec, {"inputMode": "tags", "inputList": ["1"], "sku": "2"})
    assert any(note.startswith("sku: the app's form hides this field while inputMode is 'Tags'") for note in notes)


def test_a_condition_with_a_list_of_values_is_met_by_any_of_them_and_by_an_empty_field():
    # Seen on a real instance: kept with "pickup" and with nothing chosen, dropped with "shipping".
    spec = {"taskParams": [{"name": "fulfillment", "type": "list", "choices": ["pickup", "shipping"]},
                           {"name": "radius", "type": "number", "showWhen": {"fulfillment": ["pickup", ""]}}]}
    assert shape(spec, {"radius": 5, "fulfillment": "pickup"})[1] == []
    assert shape(spec, {"radius": 5})[1] == []
    assert shape(spec, {"radius": 5, "fulfillment": "shipping"})[1] == [
        "radius: the app's form hides this field unless fulfillment is one of 'pickup', empty, and the app drops a hidden field"]


def test_a_field_shown_only_when_another_has_a_value_is_noted_when_that_one_is_empty():
    # Seen on a real instance: an OTP choice is dropped from a task that has no account.
    spec = {"taskParams": [{"name": "accountId", "type": "input"},
                           {"name": "otpInput", "type": "list", "choices": ["IMAP", "Manual"], "showWhen": "accountId"}]}
    assert shape(spec, {"otpInput": "IMAP", "accountId": "a1"})[1] == []
    assert shape(spec, {"otpInput": "IMAP"})[1] == [
        "otpInput: the app's form hides this field unless accountId is set, and the app drops a hidden field"]


def test_a_hide_rule_given_as_a_bare_field_name_says_nothing():
    # Seen on a real instance: the field was kept with the other one set and with it empty.
    spec = {"taskParams": [{"name": "minQty", "type": "number"},
                           {"name": "enforceMinimumOrder", "type": "confirm", "hideWhen": "minQty"}]}
    assert shape(spec, {"enforceMinimumOrder": True, "minQty": 2})[1] == []
    assert shape(spec, {"enforceMinimumOrder": True})[1] == []


def test_a_change_to_tasks_of_an_unlisted_mode_is_checked_against_the_listed_modes_and_the_tasks():
    modes = {"checkout": mode({"type": "list", "name": "otpInput", "choices": ["IMAP", "Manual"], "showWhen": "accountId"},
                              {"type": "number", "name": "delay"}),
             "account": mode({"type": "list", "name": "otpInput", "choices": ["IMAP", "AYCD"]}, {"type": "input", "name": "delay"})}
    held = [{"otpInput": "IMAP", "legacy": 5, "delay": "3000"}, {"otpInput": "IMAP", "legacy": 7}]
    out, notes, stand_ins = shape_unlisted(modes, {"otpInput": "aycd", "legacy": 9}, held)
    assert out == {"otpInput": "AYCD", "legacy": 9}                    # the choices of the listed modes, taken together
    assert [f["name"] for f in stand_ins] == ["otpInput"] and "showWhen" not in stand_ins[0]
    assert notes[:2] == ["otpInput: checked as the site's listed modes define it",
                         "legacy: no listed mode has it, compared with what the tasks hold"]
    # Listed modes that do not agree on a field's kind cannot stand in for it: the tasks do.
    assert shape_unlisted(modes, {"delay": "4000"}, held)[0] == {"delay": "4000"}
    with pytest.raises(FieldProblems, match="hold text there, and a number was given"):
        shape_unlisted(modes, {"delay": 4000}, held)
    with pytest.raises(FieldProblems) as caught:
        shape_unlisted(modes, {"otpInput": "SMS", "legacy": "nine", "legasy": 1}, held)
    assert len(caught.value.problems) == 3 and "Did you mean legacy?" in " ".join(caught.value.problems)
    assert shape_unlisted(modes, {"legacy": ""}, held)[0] == {"legacy": ""}          # emptying a setting is no change of kind
