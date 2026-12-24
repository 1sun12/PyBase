"""Tests for pybase.core.fields: the 14 field types and their codes and messages."""

import time

import pytest

from pybase.core.fields import DEFAULTS, column_type, new_field, normalize, prepare_value, validate_settings, validate_value
from pybase.tools.pattern import search
from pybase.tools.validation import ValidationError


def code(field, raw):
    try:
        validate_value(field, prepare_value(field, raw))
    except ValidationError as e:
        return e.code
    return None


def test_all_14_types_registered():
    assert sorted(DEFAULTS) == sorted(
        ["text", "number", "bool", "email", "url", "editor", "date", "autodate", "select", "json", "relation", "file", "password", "geoPoint"]
    )


@pytest.mark.parametrize(
    "field, expected",
    [
        (new_field("text", "a"), "TEXT DEFAULT '' NOT NULL"),
        (new_field("number", "a"), "NUMERIC DEFAULT 0 NOT NULL"),
        (new_field("bool", "a"), "BOOLEAN DEFAULT FALSE NOT NULL"),
        (new_field("json", "a"), "JSON DEFAULT NULL"),
        (new_field("geoPoint", "a"), """JSON DEFAULT '{"lon":0,"lat":0}' NOT NULL"""),
        (new_field("select", "a", maxSelect=1), "TEXT DEFAULT '' NOT NULL"),
        (new_field("select", "a", maxSelect=2), "JSON DEFAULT '[]' NOT NULL"),
        (new_field("relation", "a", maxSelect=5), "JSON DEFAULT '[]' NOT NULL"),
    ],
)
def test_column_types(field, expected):
    assert column_type(field) == expected


@pytest.mark.parametrize(
    "field, raw, expected",
    [
        (new_field("text", "a", required=True), "", "validation_required"),
        (new_field("text", "a", min=3), "ab", "validation_min_text_constraint"),
        (new_field("text", "a"), "x" * 5001, "validation_max_text_constraint"),
        (new_field("text", "a", pattern="^[0-9]+$"), "12a", "validation_invalid_format"),
        (new_field("text", "a", pattern="[0-9]"), "a1b", None),  # unanchored like Go's MatchString
        (new_field("text", "a", pattern="^a*a*a*b$"), "a" * 256, "validation_max_text_constraint"),  # bounds slow patterns
        (new_field("text", "a", pattern="^a+$", max=300), "a" * 255, None),
        (new_field("text", "a", min=3), "", None),
        (new_field("number", "a", required=True), 0, "validation_required"),
        (new_field("number", "a", min=5), 0, None),  # zero skips min/max
        (new_field("number", "a", min=5), 4, "validation_min_number_constraint"),
        (new_field("number", "a", max=5), "6", "validation_max_number_constraint"),
        (new_field("number", "a", onlyInt=True), 1.5, "validation_only_int_constraint"),
        (new_field("number", "a"), "nan", "validation_not_a_number"),
        (new_field("bool", "a", required=True), "false", "validation_required"),
        (new_field("bool", "a", required=True), "true", None),
        (new_field("email", "a"), "nope", "validation_is_email"),
        (new_field("email", "a", onlyDomains=["x.com"]), "a@y.com", "validation_email_domain_not_allowed"),
        (new_field("email", "a", exceptDomains=["y.com"]), "a@y.com", "validation_email_domain_not_allowed"),
        (new_field("url", "a"), "not a url", "validation_invalid_url"),
        (new_field("url", "a", onlyDomains=["x.com"]), "https://y.com/p", "validation_url_domain_not_allowed"),
        (new_field("url", "a"), "https://x.com/p?q=1", None),
        (new_field("url", "a"), "JavaScript://x/%0aalert(1)", "validation_invalid_url"),
        (new_field("url", "a"), "https://evil.example\\@good.example", "validation_invalid_url"),
        (new_field("url", "a"), "ftp://x.com/p", None),
        (new_field("url", "a"), "my-app://open/javascript:x", None),
        (new_field("email", "a", exceptDomains=["Y.com"]), "a@y.COM", "validation_email_domain_not_allowed"),
        (new_field("editor", "a", maxSize=3), "abcd", "validation_content_size_limit"),
        (new_field("date", "a", required=True), "garbage", "validation_required"),
        (new_field("date", "a", min="2024-01-01 00:00:00.000Z"), "2023-12-31", "validation_min_greater_equal_than_required"),
        (new_field("select", "a", values=["x"]), "y", "validation_invalid_value"),
        (new_field("select", "a", values=["x", "y"]), ["x", "y"], None),  # single mode keeps the last value
        (new_field("select", "a", values=["x", "y"], maxSelect=1), "x", None),
        (new_field("relation", "a", minSelect=2, maxSelect=3), ["a"], "validation_not_enough_values"),
        (new_field("relation", "a", maxSelect=2), ["a", "b", "c"], "validation_too_many_values"),
        (new_field("json", "a", required=True), "{}", "validation_required"),
        (new_field("json", "a", maxSize=4), [1, 2, 3], "validation_json_size_limit"),
        (new_field("json", "a"), "plain text", None),  # quoted into a JSON string
        (new_field("geoPoint", "a"), {"lon": 0, "lat": 91}, "validation_invalid_latitude"),
        (new_field("geoPoint", "a"), {"lon": 181, "lat": 1}, "validation_invalid_longitude"),
        (new_field("geoPoint", "a", required=True), None, "validation_required"),
        (new_field("password", "a", min=8), "short", "validation_min_text_constraint"),
        (new_field("password", "a"), "x" * 72, "validation_max_text_constraint"),
    ],
)
def test_validate_value(field, raw, expected):
    assert code(field, raw) == expected


@pytest.mark.parametrize("host", [
    "x.com", "X.COM", "x.com:8080", "user:pass@x.com", "y.com@x.com", "x.com.", "x%2Ecom", "\uff58.com", "x\u3002com", "x\u00ad.com",
])  # fmt: skip
def test_url_domain_is_the_one_a_browser_opens(host):
    for tail in ("", "/@y.com", "?@y.com", "#@y.com"):
        url = f"https://{host}{tail}"
        assert code(new_field("url", "a", onlyDomains=["X.com"]), url) is None
        assert code(new_field("url", "a", exceptDomains=["x.com"]), url) == "validation_url_domain_not_allowed"
        assert code(new_field("url", "a", onlyDomains=["y.com"]), url) == "validation_url_domain_not_allowed"


def test_url_domain_in_ascii_form():
    assert code(new_field("url", "a", onlyDomains=["xn--mnchen-3ya.de"]), "https://münchen.de") is None
    assert code(new_field("url", "a", onlyDomains=["strasse.de"]), "https://straße.de") == "validation_url_domain_not_allowed"


def test_prepare_value_casts():
    assert prepare_value(new_field("number", "n"), "1.5") == 1.5
    assert prepare_value(new_field("number", "n"), "abc") == 0.0
    assert prepare_value(new_field("bool", "b"), "1") is True
    assert prepare_value(new_field("date", "d"), "2024-01-02 03:04:05Z") == "2024-01-02 03:04:05.000Z"
    assert prepare_value(new_field("date", "d"), "nope") == ""
    assert prepare_value(new_field("select", "s", maxSelect=3), "a") == ["a"]
    assert prepare_value(new_field("select", "s", maxSelect=3), ["a", "", "a", "b"]) == ["a", "b"]
    assert prepare_value(new_field("json", "j"), {"b": 1, "a": 2}) == '{"a":2,"b":1}'
    assert prepare_value(new_field("json", "j"), "[1, 2]") == "[1, 2]"
    assert prepare_value(new_field("json", "j"), None) is None
    assert prepare_value(new_field("geoPoint", "g"), '{"lat": 1, "lon": 2}') == {"lon": 2.0, "lat": 1.0}


def test_a_long_list_of_ids_is_not_slow():
    import time

    ids = [str(i) for i in range(20_000)]
    start = time.monotonic()
    assert prepare_value(new_field("relation", "r", maxSelect=5), ids) == ids
    assert time.monotonic() - start < 0.5


def test_error_messages_are_sentenized_with_params():
    with pytest.raises(ValidationError) as e:
        validate_value(new_field("select", "s", values=["a"]), "zz")
    assert e.value.to_data() == {"code": "validation_invalid_value", "message": "Invalid value zz.", "params": {"value": "zz"}}


def settings_errors(field, collection=None, old=None, find=lambda _: None):
    field = field | {"id": field["id"] or "x1"}
    return validate_settings(field, collection or {"type": "base", "fields": [field]}, old, find).to_data()


def test_settings_common_name_rules():
    assert settings_errors(new_field("text", "bad name"))["name"]["code"] == "validation_match_invalid"
    assert settings_errors(new_field("text", "expand"))["name"]["code"] == "validation_not_in_invalid"
    assert settings_errors(new_field("text", "a_via_b"))["name"]["code"] == "validation_found_via"
    assert settings_errors(new_field("text", ""))["name"]["code"] == "validation_required"
    assert settings_errors(new_field("text", "ok")) == {}


def test_settings_type_rules():
    assert settings_errors(new_field("select", "s"))["values"]["code"] == "validation_required"
    assert settings_errors(new_field("select", "s", values=["a"], maxSelect=2))["maxSelect"]["code"] == "validation_max_less_equal_than_required"
    assert settings_errors(new_field("text", "t", pattern="("))["pattern"]["code"] == "validation_invalid_regex"
    assert settings_errors(new_field("text", "t", min=5, max=3))["max"]["code"] == "validation_min_greater_equal_than_required"
    assert settings_errors(new_field("password", "p", cost=40))["cost"]["code"] == "validation_max_less_equal_than_required"
    assert settings_errors(new_field("autodate", "d"))["onCreate"]["code"] == "validation_required"
    assert settings_errors(new_field("email", "e", onlyDomains=["a.com"], exceptDomains=["b.com"]))["exceptDomains"]["code"] == "validation_empty"
    assert settings_errors(new_field("email", "e", onlyDomains=["not a domain"]))["onlyDomains"] == {
        "0": {"code": "validation_is_domain", "message": "Must be a valid domain."}
    }
    assert settings_errors(new_field("file", "f", thumbs=["0x0", "100x50t", "bad"]))["thumbs"].keys() == {"0", "2"}


def test_settings_relation_collection():
    target = {"id": "pbc_1", "type": "base"}
    find = {"pbc_1": target, "posts": target}.get
    assert settings_errors(new_field("relation", "r", collectionId="pbc_1"), find=find) == {}
    assert settings_errors(new_field("relation", "r", collectionId="posts"), find=find)["collectionId"]["code"] == (
        "validation_field_relation_missing_collection"  # must be the id, not the name
    )
    old = {"fields": [new_field("relation", "r", collectionId="pbc_2") | {"id": "x1"}]}
    assert settings_errors(new_field("relation", "r", collectionId="pbc_1"), old=old, find=find)["collectionId"]["code"] == (
        "validation_field_relation_change"
    )


def test_normalize_drops_unknown_keys_and_rejects_unknown_types():
    assert normalize({"type": "bool", "name": "b", "junk": 1}) == new_field("bool", "b")
    with pytest.raises(ValidationError):
        normalize({"type": "nope"})


def test_a_pattern_check_is_never_slow():
    import time

    start = time.monotonic()
    with pytest.raises(ValidationError):
        validate_value(new_field("text", "a", pattern="^(a+)+$"), "a" * 24 + "!")
    assert time.monotonic() - start < 0.2


@pytest.mark.parametrize("pattern", ["(?=a)b", "(?!a)b", "(?<=a)b", r"(a)\1", "(?>a+)b", "a++b", "((a{100}){100})", "(|){99999}"])
def test_patterns_that_cannot_be_checked_in_linear_time_are_refused(pattern):
    assert settings_errors(new_field("text", "t", pattern=pattern))["pattern"]["code"] == "validation_invalid_regex"
    with pytest.raises(ValidationError):  # also when an older version saved it
        validate_value(new_field("text", "t", pattern=pattern), "ab")


@pytest.mark.parametrize(
    ("pattern", "matching", "other"),
    [
        ("^(a|bc)*d{2,3}$", ["dd", "abcaddd"], ["d", "add\n", "bdd", "dddd"]),
        ("^(?:a?){3}(b+)+?$", ["b", "aaabb"], ["aaaab", "aaa"]),
        ("^[^a-c\\d]+$", ["xyz", "é "], ["xay", "x1", ""]),
        ("(?i)^é[a-c]$", ["ÉB", "éa"], ["ÉD"]),
        ("^(?i:a)b$", ["Ab", "ab"], ["AB"]),
        (r"\bfoo\b", ["a foo b", "foo"], ["food", "a_foo"]),
        ("(?m)^b$", ["a\nb\nc"], ["ab"]),
        ("^a.c$", ["abc"], ["a\nc"]),
        ("(?s)^a.c$", ["a\nc"], ["ac"]),
        ("(a*)*$", ["", "b"], []),
        (r"\$$", ["1$"], ["$1"]),
    ],
)
def test_pattern_search(pattern, matching, other):
    assert [v for v in matching + other if search(pattern, v)] == matching


def test_repeating_nothing_is_not_slow():
    started = time.perf_counter()
    assert search("^(?:){20000000}(?:(?:){0,20000000})*a$", "a")
    assert time.perf_counter() - started < 1
