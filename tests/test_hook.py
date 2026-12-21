"""Tests for pybase.tools.hook.

The first tests cover the reference cases with the
same expected call sequences. The rest cover Python-specific behavior.
"""

import threading

import pytest

from pybase.tools.hook import Event, Handler, Hook, TaggedHook


class TagsEvent(Event):
    def __init__(self, tags=None):
        self._tags = tags or []

    def tags(self):
        return self._tags


def recorder(calls, label, *, call_next=True):
    def fn(e):
        calls.append(label)
        if call_next:
            return e.next()

    return fn


# --- ported from hook_test.go -------------------------------------------------


def test_bind_order_replace_and_one_off():  # TestHookAddHandlerAndAdd
    calls = []
    h = Hook()
    h.bind_func(recorder(calls, "1"))
    h.bind_func(recorder(calls, "2"))
    h3 = h.bind_func(recorder(calls, "3"))
    h.bind(Handler(recorder(calls, "3'"), id=h3))  # replaces 3 in place
    h.bind(Handler(recorder(calls, "4"), priority=-2))
    h.bind(Handler(recorder(calls, "5"), priority=-1))
    h.bind(Handler(recorder(calls, "6")))
    h.bind(Handler(recorder(calls, "7")))

    h.trigger(
        Event(),
        recorder(calls, "8"),
        recorder(calls, "9", call_next=False),  # stops the chain
        recorder(calls, "10"),
    )

    assert len(h) == 7
    assert "".join(calls) == "45123'6789"


def test_length():  # TestHookLength
    h = Hook()
    assert len(h) == 0
    h.bind_func(lambda e: e.next())
    h.bind_func(lambda e: e.next())
    assert len(h) == 2


def test_unbind():  # TestHookUnbind
    calls = []
    h = Hook()
    id1 = h.bind_func(recorder(calls, "1"))
    h.bind_func(recorder(calls, "2"))
    h.bind_func(recorder(calls, "3"))
    id4 = h.bind_func(recorder(calls, "4"))
    h.unbind(id1, "missing")
    h.trigger(Event())
    assert "".join(calls) == "234"
    h.unbind(id4)
    assert len(h) == 2


def test_unbind_all():  # TestHookUnbindAll
    h = Hook()
    h.bind_func(lambda e: e.next())
    h.bind_func(lambda e: e.next())
    h.unbind_all()
    assert len(h) == 0
    assert h.trigger(Event()) is None


def test_error_propagation():  # TestHookTriggerErrorPropagation
    class Boom(Exception):
        pass

    calls = []
    h = Hook()
    h.bind_func(recorder(calls, "a"))

    def fails(e):
        calls.append("b")
        raise Boom()

    h.bind_func(fails)
    h.bind_func(recorder(calls, "c"))

    with pytest.raises(Boom):
        h.trigger(Event(), recorder(calls, "final"))
    assert calls == ["a", "b"]


def test_error_after_next_keeps_chain_result():
    # Go handler "7": calls Next then returns an error. The rest still ran.
    calls = []
    h = Hook()

    def after_then_fail(e):
        e.next()
        raise ValueError("after")

    h.bind_func(after_then_fail)
    with pytest.raises(ValueError):
        h.trigger(Event(), recorder(calls, "final"))
    assert calls == ["final"]


# --- ported from tagged_test.go ----------------------------------------------


@pytest.mark.parametrize(
    "tags,expected",
    [
        ([], "a2f0a1"),
        (["missing"], "a2f0a1"),
        (["b2"], "b2a2f0a1b1"),
        (["c1"], "c2a2f0a1c1"),
        (["b1", "c2"], "c2b2a2f0a1b1c1"),
    ],
)
def test_tagged_hook(tags, expected):  # TestTaggedHook
    calls = []
    base = Hook()
    base.bind_func(recorder(calls, "f0"))

    ha = TaggedHook(base)
    ha.bind_func(recorder(calls, "a1"))
    ha.bind(Handler(recorder(calls, "a2"), priority=-1))

    hb = TaggedHook(base, "b1", "b2")
    hb.bind_func(recorder(calls, "b1"))
    hb.bind(Handler(recorder(calls, "b2"), priority=-2))

    hc = TaggedHook(base, "c1", "c2")
    hc.bind_func(recorder(calls, "c1"))
    hc.bind(Handler(recorder(calls, "c2"), priority=-3))

    base.trigger(TagsEvent(tags))
    assert "".join(calls) == expected


def test_can_trigger_on():
    assert TaggedHook(Hook()).can_trigger_on(["anything"])
    assert TaggedHook(Hook(), "posts").can_trigger_on(["pbc_1", "posts"])
    assert not TaggedHook(Hook(), "posts").can_trigger_on(["users"])
    assert not TaggedHook(Hook(), "posts").can_trigger_on([])


# --- Python-specific behavior -------------------------------------------------


def test_event_next_without_chain_is_noop():  # TestEventNext
    assert Event().next() is None


def test_after_logic_runs_after_core_action():
    calls = []
    h = Hook()

    def around(e):
        calls.append("before")
        e.next()
        calls.append("after")

    h.bind_func(around)
    h.trigger(Event(), recorder(calls, "core"))
    assert calls == ["before", "core", "after"]


def test_short_circuit_skips_core_action():
    calls = []
    h = Hook()
    h.bind_func(lambda e: calls.append("guard"))  # no next()
    h.trigger(Event(), recorder(calls, "core"))
    assert calls == ["guard"]


def test_return_value_flows_back_through_next():
    h = Hook()
    h.bind_func(lambda e: e.next())
    assert h.trigger(Event(), lambda e: "done") == "done"


def test_event_is_reusable():
    calls = []
    h = Hook()
    h.bind_func(recorder(calls, "x"))
    ev = Event()
    h.trigger(ev)
    h.trigger(ev)
    assert calls == ["x", "x"]
    assert ev.next() is None  # chain fully consumed


def test_handlers_see_and_mutate_the_same_event():
    class RecordEvent(Event):
        def __init__(self):
            self.record = {"title": "Hello"}

    h = Hook()

    def slugify(e):
        e.record["slug"] = e.record["title"].lower()
        e.next()

    h.bind_func(slugify)
    ev = RecordEvent()
    h.trigger(ev, lambda e: e.record.setdefault("saved", True))
    assert ev.record == {"title": "Hello", "slug": "hello", "saved": True}


def test_equal_priority_keeps_registration_order():
    calls = []
    h = Hook()
    for label in "abcde":
        h.bind(Handler(recorder(calls, label), priority=5))
    h.bind(Handler(recorder(calls, "z"), priority=-5))
    h.trigger(Event())
    assert "".join(calls) == "zabcde"


def test_replace_keeps_position_until_priority_changes():
    calls = []
    h = Hook()
    h.bind(Handler(recorder(calls, "a"), id="a"))
    h.bind(Handler(recorder(calls, "b"), id="b"))
    h.bind(Handler(recorder(calls, "A"), id="a"))
    h.trigger(Event())
    assert "".join(calls) == "Ab"

    calls.clear()
    h.bind(Handler(recorder(calls, "A2"), id="a", priority=1))
    h.trigger(Event())
    assert "".join(calls) == "bA2"
    assert len(h) == 2


def test_generated_ids_are_unique_20_chars():
    h = Hook()
    ids = {h.bind_func(lambda e: e.next()) for _ in range(200)}
    assert len(ids) == 200
    assert all(len(i) == 20 and i.isalnum() for i in ids)


def test_async_handlers_are_rejected():
    async def handler(e):
        pass

    with pytest.raises(TypeError, match="async"):
        Hook().bind_func(handler)
    with pytest.raises(TypeError, match="async"):
        TaggedHook(Hook(), "posts").bind_func(handler)


def test_tagged_bind_keeps_explicit_id_and_unbinds_from_base():
    calls = []
    base = Hook()
    tagged = TaggedHook(base, "posts")
    hid = tagged.bind(Handler(recorder(calls, "t"), id="mine", priority=3))
    assert hid == "mine"
    assert len(base) == 1
    tagged.unbind("mine")
    assert len(base) == 0


def test_trigger_snapshot_ignores_binds_during_run():
    calls = []
    h = Hook()

    def binds_more(e):
        calls.append("first")
        h.bind_func(recorder(calls, "late"))
        e.next()

    h.bind_func(binds_more)
    h.trigger(Event())
    assert calls == ["first"]
    calls.clear()
    h.trigger(Event())
    assert calls == ["first", "late"]


def test_concurrent_binds_are_safe():
    h = Hook()

    def worker():
        for _ in range(100):
            h.bind_func(lambda e: e.next())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(h) == 800


def test_handlers_can_share_data_through_extra(app):
    seen = []
    app.on_record_create("users")(lambda e: (e.extra.__setitem__("by", "first"), e.next())[1])
    app.on_record_create("users")(lambda e: (seen.append(dict(e.extra)), e.next())[1])
    app.records("users").create({"email": "ann@x.com", "password": "x" * 10})
    assert seen == [{"by": "first"}]
    assert Event().extra == {} and Event().extra is not Event().extra  # one dict per event
