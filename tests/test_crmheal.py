import json
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from crmheal import demo, engine, rules
from crmheal.clients import Clay, HubSpot
from crmheal.http import ApiError, request
from crmheal.rules import Policy

TODAY = date(2027, 1, 4)
POLICY = Policy(90, 180, 2, 14, 3, ("jobtitle", "phone"))


def contact(cid="1", age=None, **props):
    if age is not None:
        props[rules.ENRICHED_ON] = (TODAY - timedelta(days=age)).isoformat()
    return {"id": cid, "properties": {"email": f"p{cid}@example.com", **props}}


@pytest.mark.parametrize(
    ("age", "expected"),
    [(0, "fresh"), (89, "fresh"), (90, "aging"), (179, "aging"), (180, "stale"), (None, "stale")],
)
def test_status_boundaries(age, expected):
    assert rules.classify(contact(age=age)["properties"], POLICY, TODAY) == expected


def test_most_valuable_first_and_budget_respected():
    people = [
        contact("1", 200),
        contact("2", 200, num_associated_deals="1"),
        contact("3", 200, lifecyclestage="opportunity"),
    ]
    plan = rules.make_plan(people, POLICY, TODAY)
    assert [c["id"] for c in plan.to_refresh] == ["2", "3"]
    assert plan.over_budget == 1


def test_not_asked_twice_inside_retry_window():
    asked = {rules.REQUESTED_ON: (TODAY - timedelta(days=13)).isoformat()}
    plan = rules.make_plan([contact("1", 200, **asked)], POLICY, TODAY)
    assert plan.to_refresh == [] and plan.waiting == 1


def test_gives_up_after_max_attempts():
    old = {rules.ATTEMPTS: "3", rules.REQUESTED_ON: "2026-12-01"}
    assert rules.classify(contact(age=300, **old)["properties"], POLICY, TODAY) == "needs_human"


def test_last_attempt_still_gets_its_window():
    recent = {rules.ATTEMPTS: "3", rules.REQUESTED_ON: TODAY.isoformat()}
    assert rules.classify(contact(age=300, **recent)["properties"], POLICY, TODAY) == "stale"


def test_blank_never_overwrites_and_unlisted_fields_are_ignored():
    current = {"jobtitle": "Old", "phone": "123", "campaign": "spring"}
    returned = {"jobtitle": "New", "phone": " ", "campaign": "hacked"}
    change = rules.merge_refresh(current, returned, POLICY, TODAY)
    assert change["jobtitle"] == "New"
    assert "phone" not in change and "campaign" not in change
    assert change[rules.STATUS] == "fresh"


def test_nothing_found_is_not_marked_fresh():
    assert rules.merge_refresh({"jobtitle": "Old"}, {"jobtitle": ""}, POLICY, TODAY) == {}


def test_dry_run_writes_and_sends_nothing():
    hubspot, clay = demo.FakeHubSpot([contact("1", 200)]), demo.FakeClay(set())
    before = hubspot.contacts()
    engine.refresh(hubspot, clay, POLICY, TODAY, commit=False)
    assert hubspot.contacts() == before and clay.total == 0


def test_failed_send_is_not_paid_for_twice():
    class Broken:
        def send(self, _):
            raise ApiError(500, "unclear")

    hubspot = demo.FakeHubSpot([contact("1", 200)])
    with pytest.raises(ApiError):
        engine.refresh(hubspot, Broken(), POLICY, TODAY, commit=True)
    assert rules.make_plan(hubspot.contacts(), POLICY, TODAY).to_refresh == []


def test_bad_thresholds_rejected():
    with pytest.raises(ValueError):
        Policy(180, 90, 1, 1, 1, ())


def test_loop_heals_everyone_findable_and_stops_on_the_rest():
    policy = Policy(90, 180, 50, 14, 3, ("jobtitle", "phone"))
    hubspot, clay = demo.run(policy, rounds=12)
    stuck = [c for c in hubspot.contacts() if c["properties"][rules.STATUS] == "needs_human"]
    assert stuck and all(c["id"] in clay.unfindable for c in stuck)
    assert all(int(c["properties"][rules.ATTEMPTS]) == 3 for c in stuck)
    assert all(c["properties"]["phone"] for c in hubspot.contacts())


@pytest.fixture
def server():
    """A real local HTTP server, so the client code is tested and not mocked away."""
    log, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            log.append((self.command, self.path, body, dict(self.headers)))
            status, payload = replies.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        do_GET = do_POST = _go

        def log_message(self, *_):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", log, replies
    httpd.shutdown()
    httpd.server_close()


def test_reads_past_the_search_limit_by_record_id(server):
    base, log, replies = server
    replies += [(200, {"results": [contact("5"), contact("9")]}), (200, {"results": []})]
    assert len(HubSpot("t", base).contacts()) == 2
    assert log[1][2]["filterGroups"][0]["filters"][1]["value"] == "9"
    assert "after" not in log[1][2]


def test_updates_go_in_hundreds_and_partial_failure_raises(server):
    base, log, replies = server
    replies += [(200, {}), (207, {"errors": [{"message": "bad"}]})]
    with pytest.raises(ApiError):
        HubSpot("t", base).update({str(i): {"a": "b"} for i in range(150)})
    assert [len(entry[2]["inputs"]) for entry in log] == [100, 50]


def test_setup_only_creates_what_is_missing(server):
    base, log, replies = server
    have = [{"name": n} for n in (rules.ENRICHED_ON, rules.STATUS, rules.REQUESTED_ON)]
    replies += [(200, {"results": have}), (201, {})]
    assert HubSpot("t", base).ensure_properties() == [rules.ATTEMPTS]
    assert log[1][2]["groupName"] == "contactinformation"


def test_retry_rules(server):
    base, log, replies = server
    replies += [(429, {}), (500, {}), (200, {"ok": 1})]
    assert request("POST", base, body={}, sleep=lambda _: None) == {"ok": 1}
    replies += [(500, {})]
    with pytest.raises(ApiError):
        request("POST", base, body={}, repeatable=False, sleep=lambda _: None)
    assert len(log) == 4


def test_clay_row_and_auth_header(server):
    base, log, replies = server
    replies += [(200, {})]
    Clay(base, "secret", gap=0).send(contact("7", firstname="Ada"))
    _, _, body, headers = log[0]
    assert body["hubspot_id"] == "7" and body["first_name"] == "Ada"
    assert {k.lower(): v for k, v in headers.items()}["x-clay-webhook-auth"] == "secret"


def test_results_read_only_the_rows_in_the_export(server):
    base, log, replies = server
    replies += [(200, {"results": [contact("7", jobtitle="Old")]})]
    rows = [{"hubspot_id": i, "jobtitle": "New"} for i in ("7", "8", "junk")]
    result = engine.apply_results(HubSpot("t", base), rows, POLICY, TODAY, commit=False)
    assert result == {"healed": 1, "not_found": 0, "unknown": 2}
    assert [entry[2]["inputs"] for entry in log] == [[{"id": "7"}, {"id": "8"}]]
