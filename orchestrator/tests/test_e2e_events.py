"""Mutation-style tests: the oracle uses planned calls, not acknowledged sends."""
import copy
import json
import os
import sys
from decimal import Decimal
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from e2e_cases import BATCH_SIZE, case_specs, eq_filter, matches, measured_total, metric_specs
import e2e_runner
from e2e_runner import E2ERunner, run_abs


@pytest.fixture
def runner():
    r = E2ERunner({"javascript": "http://wrapper"}, {"units": 2})
    r.run_id = "abcd1234"
    r.experiment_id = 100
    r.experiment_name = "e2e-abcd1234"
    r.session_experiment_id = 101
    r.session_experiment_name = "e2e-abcd1234-session"
    r.app_id = "90"
    r.case_metric_ids = {key: str(i) for i, key in enumerate(metric_specs(), 1)}
    r.metric_id = "20"
    r.capability_policy["sdks"]["javascript"]["e2e"] = {"required": ["preReadyGoals"]}
    r.case_results = {"javascript": {c["name"]: {"status": "sent"} for c in case_specs(r.run_id, "javascript")}}
    r.case_experiment_id = 102
    r.event_cases_expected = True
    r.case_experiment_name = "e2e-abcd1234-cases"
    r.prime_experiment_name = "e2e-abcd1234-prime"
    return r


def backend(r, sdk, case_name, metric_id, experiment_id=None):
    case = next(c for c in case_specs(r.run_id, sdk) if c["name"] == case_name)
    key = next(k for k, v in r.case_metric_ids.items() if v == metric_id)
    return {"metric_id": metric_id, "variants": [{"variant": 0, "unit_count": 1,
            "count": float(case["expected"].get(key, 0))}]}


def verify(r):
    result = {"overall_pass": True}
    r.verify_event_cases(result)
    return result


def test_all_planned_cases_pass_with_independent_measurements(runner):
    with patch.object(runner, "_query_metric", side_effect=lambda mid, sdk, case, *rest, **kw: backend(runner, sdk, case, mid)), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = verify(runner)
    assert result["overall_pass"]
    assert len(result["event_cases"]["javascript"]) == 21


@pytest.mark.parametrize("case", [c["name"] for c in case_specs("12345678", "javascript")])
@pytest.mark.parametrize("mutation", ["missing_event", "wrong_value", "unmeasurable"])
def test_every_new_check_fails_closed(runner, case, mutation):
    def query(mid, sdk, name, *rest, **kw):
        data = backend(runner, sdk, name, mid)
        if name == case:
            if mutation == "unmeasurable":
                return None
            field = "unit_count" if not next(c for c in case_specs(runner.run_id, sdk) if c["name"] == name)["goals"] else "count"
            data["variants"][0][field] += -1 if mutation == "missing_event" else 0.1
        return data
    with patch.object(runner, "_query_metric", side_effect=query), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = verify(runner)
    assert not result["overall_pass"]
    assert result["event_cases"]["javascript"][case]["status"] == "fail"


@pytest.mark.parametrize("value", [None, True, "1", float("nan"), float("inf"), {}, []])
def test_bad_backend_numbers_are_not_zero_or_counts(value):
    assert measured_total({"variants": [{"variant": 0, "count": value}]}, "count") is None
    assert not matches(0, None)


def test_missing_variant_field_or_partial_row_is_unmeasurable():
    for variants in ([], [{}], [{"variant": 0, "count": 1}, {"variant": 1}],
                     [{"variant": 0, "count": 1}, {"variant": 0, "count": 1}]):
        assert measured_total({"variants": variants}, "count") is None
    assert matches("1000016.6", Decimal("1000016.6000000001"))
    assert not matches("1000016.6", Decimal("1000016.5"))
    assert not matches("0.1", 0)
    assert not matches("10.5", 10)
    assert matches(-4, -4)


def test_query_pins_metric_and_both_segment_attributes(runner):
    with patch("e2e_runner.run_abs", return_value=(0, '[{"metric_id": 3,"variants": []}]')) as cli:
        runner._query_metric("3", "javascript", "numeric_2")
    args = cli.call_args.args[0]
    assert args[args.index("--metric") + 1] == "3"
    assert json.loads(args[args.index("--filter") + 1]) == eq_filter(e2e_sdk="javascript", e2e_case="numeric_2")
    for output in ('[]', '{}', '[{"metric_id": 4}]', 'garbage'):
        with patch("e2e_runner.run_abs", return_value=(0, output)):
            assert runner._query_metric("3", "javascript", "numeric_2") is None


@pytest.mark.parametrize("case_name,tracks,publishes,finalizes", [
    ("close", 1, 0, 1), ("batch", BATCH_SIZE, 1, 0), ("repeated", 7, 1, 0),
    ("pre_ready", 0, 2, 0), ("no_properties", 1, 1, 0), ("null_properties", 1, 1, 0),
])
def test_wrapper_call_sequence(runner, case_name, tracks, publishes, finalizes):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == case_name)
    created = {"result": {"contextId": "ctx", "ready": True, "failed": False, "preReadyTracked": True}}
    with patch.object(runner, "_wrapper_post", return_value=created) as post, \
         patch("e2e_runner.requests.delete"):
        runner._send_event_case("javascript", "http://wrapper", case)
    calls = post.call_args_list
    assert sum(c.args[0].endswith("/track") for c in calls) == tracks
    assert sum(c.args[0].endswith("/publish") for c in calls) == publishes
    assert sum(c.args[0].endswith("/finalize") for c in calls) == finalizes
    bodies = [c.args[1] for c in calls if c.args[0].endswith("/track")]
    if case_name == "no_properties":
        assert "properties" not in bodies[0]
    if case_name == "null_properties":
        assert bodies[0]["properties"] is None
    if case_name == "pre_ready":
        assert calls[0].args[0].endswith("/context")
        assert "preReadyGoals" not in calls[0].args[1]
        assert any("preReadyGoals" in c.args[1] for c in calls if c.args[0].endswith("/context"))


def test_pre_ready_claim_mandatory(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "pre_ready")
    with patch.object(runner, "_wrapper_post", return_value={"result": {"contextId": "c", "ready": True}}), \
         patch("e2e_runner.requests.delete"), pytest.raises(RuntimeError, match="not-ready"):
        runner._send_event_case("javascript", "http://wrapper", case)


def test_policy_unsupported_and_unclassified(runner):
    numeric = next(c for c in case_specs(runner.run_id, "php") if c["name"] == "numeric_id")
    assert "strings" in runner._case_skip("php", numeric)
    pre = next(c for c in case_specs(runner.run_id, "java") if c["name"] == "pre_ready")
    runner.capability_policy["sdks"]["java"].pop("e2e", None)
    with pytest.raises(RuntimeError, match="Unclassified"):
        runner._case_skip("java", pre)


def test_raw_collector_query_failure_cannot_pass_zero(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "unicode")
    for rc, output in ((1, "permission denied"), (0, "{}"), (0, "[]")):
        with patch("e2e_runner.run_abs", return_value=(rc, output)):
            assert not runner._verify_arrival("javascript", case)["pass"]


def test_429_sleeps_120_then_retries():
    # The exact text CLI 1.18.0 prints for an HTTP 429.
    fail = Mock(returncode=1, stdout="", stderr="Error: Rate limit exceeded.\nEndpoint: GET /experiments/1\nRetry after: 0 seconds")
    ok = Mock(returncode=0, stdout="[]", stderr="")
    with patch("e2e_runner.subprocess.run", side_effect=[fail, ok]), patch("e2e_runner.time.sleep") as sleep, \
         patch("e2e_runner.time.time", return_value=0.0):
        assert run_abs(["metrics", "list"], deadline=1000.0) == (0, "[]")
    sleep.assert_called_once_with(120)


def test_429_without_a_deadline_does_not_retry():
    # The baseline poll and provisioning pass no deadline: one call, no 120 s sleep.
    fail = Mock(returncode=1, stdout="", stderr="Error: Rate limit exceeded.\nEndpoint: GET /experiments/1")
    with patch("e2e_runner.subprocess.run", return_value=fail) as run, patch("e2e_runner.time.sleep") as sleep:
        assert run_abs(["experiments", "metrics", "results", "1"])[0] == 1
    assert run.call_count == 1 and not sleep.called


def test_numeric_ids_distinct_for_every_lane(runner):
    ids = [next(c['uid'] for c in case_specs(runner.run_id, sdk) if c['name'] == 'numeric_id')
           for sdk in runner.capability_policy['sdks']]
    assert len(set(ids)) == len(ids)
    assert all(type(uid) is int and 0 < uid < 2**53 for uid in ids)


def raw_fixture(runner, case):
    # Independent precomputed UTF-8 MD5/base64url fixture, not the runner's hash code.
    case['uid'] = 'e2e-0c11789c-go-94'
    common = dict(unit_uid='OSS6pz0j4iJ-ymv9M3DHvg', unit_type='user_id', application_id=90,
                  environment=runner.environment, agent='absmartly-javascript-sdk/1.14.0')
    exposure = dict(common, event_type='exposure', experiment_id=102,
                    unit_attributes=json.dumps(dict(e2e_sdk='javascript', e2e_case=case['name'])))
    return [exposure] + [dict(common, event_type='goal', goal_name='purchase', properties=json.dumps(g)) for g in case['goals']]


@pytest.mark.parametrize('name', ['strings', 'booleans', 'nested', 'null_value', 'null_properties'])
def test_raw_property_multisets_positive_and_corrupt(runner, name):
    case = next(c for c in case_specs(runner.run_id, 'javascript') if c['name'] == name)
    rows = raw_fixture(runner, case)
    with patch('e2e_runner.run_abs', return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival('javascript', case)['pass']
    rows[-1]['properties'] = '{"wrong":true}'
    with patch('e2e_runner.run_abs', return_value=(0, json.dumps(rows))):
        assert not runner._verify_arrival('javascript', case)['pass']


@pytest.mark.parametrize('field,value', [('agent','other-sdk'), ('unit_type','wrong'), ('application_id',91),
                                        ('environment','wrong'), ('unit_attributes','{}')])
def test_raw_identity_mutations(runner, field, value):
    case = next(c for c in case_specs(runner.run_id, 'javascript') if c['name'] == 'strings')
    rows = raw_fixture(runner, case)
    rows[0][field] = value
    with patch('e2e_runner.run_abs', return_value=(0,json.dumps(rows))):
        assert not runner._verify_arrival('javascript',case)['pass']


def test_unicode_hash_independent_fixture(runner):
    case = next(c for c in case_specs(runner.run_id,'javascript') if c['name']=='unicode')
    rows = raw_fixture(runner,case)
    case['uid'] = '用戶-🧪-é'
    import hashlib, base64
    # Fixture uses literal UTF-8 octets, independent of UID encoding in production.
    expected = base64.urlsafe_b64encode(hashlib.md5(bytes.fromhex('e794a8e688b62df09fa7aa2dc3a9')).digest()).decode().rstrip('=')
    rows[0]['unit_uid'] = expected
    with patch('e2e_runner.run_abs',return_value=(0,json.dumps(rows))) as cli:
        assert runner._verify_arrival('javascript',case)['pass']
        assert expected in cli.call_args.args[0]


def test_session_requires_distinct_metric_and_raw_exposure(runner):
    case = next(c for c in case_specs(runner.run_id,'javascript') if c['name']=='multiple_units')
    rows = raw_fixture(runner,case)
    with patch('e2e_runner.run_abs', return_value=(0,json.dumps(rows))):
        assert not runner._verify_arrival('javascript',case)['pass']
    def query(mid,sdk,name,*rest,**kw):
        value = backend(runner,sdk,name,mid)
        if rest:
            assert rest == (101,)
            value['variants'][0]['unit_count'] = 0
        return value
    with patch.object(runner,'_query_metric',side_effect=query), patch.object(runner,'_verify_arrival',return_value={'pass':True}):
        assert verify(runner)['event_cases']['javascript']['multiple_units']['status']=='fail'


def _metric_cli(runner, overrides=None, status="activated", review=None, archived=False):
    """Fake `abs` for _ensure_case_metrics: every metric exists; `metrics get` returns the
    CLI summary shape unless --raw is passed, as CLI 1.18.0 does."""
    specs = metric_specs()
    ids = {s["name"]: str(i) for i, s in enumerate(specs.values(), 300)}
    calls = []
    def cli(args, *a, **kw):
        calls.append(list(args))
        if args[:2] == ["metrics", "list"]:
            name = args[args.index("--search") + 1]
            return 0, json.dumps([{"id": int(ids[name]), "name": name}])
        if args[:2] == ["metrics", "get"]:
            name = next(n for n, i in ids.items() if i == args[2])
            spec = next(s for s in specs.values() if s["name"] == name)
            if "--raw" not in args:
                return 0, json.dumps({"id": int(args[2]), "name": name, "type": spec["type"], "goal": "purchase"})
            detail = {"type": spec["type"], "goal_id": 183, "outlier_limit_method": "unlimited",
                      "value_source_property": spec.get("path"), "property_filter": spec.get("filter"),
                      "lifecycle_status": status, "review": review, "archived": archived}
            detail.update((overrides or {}).get(name, {}))
            return 0, json.dumps(detail)
        return 0, ""
    runner.goal_id = "183"
    return cli, calls, specs


def test_case_metrics_read_the_raw_definition(runner):
    cli, calls, specs = _metric_cli(runner)
    with patch("e2e_runner.run_abs", side_effect=cli):
        runner._ensure_case_metrics()
    gets = [c for c in calls if c[:2] == ["metrics", "get"]]
    assert gets and all("--raw" in c for c in gets)
    lists = [c for c in calls if c[:2] == ["metrics", "list"]]
    assert all("--include-drafts" in c and "--archived" in c for c in lists)


@pytest.mark.parametrize("key,field,wrong,match", [
    ("amount", "value_source_property", "wrong/path", "wrong property path"),
    ("nested", "value_source_property", "wrong/path", "wrong property path"),
    ("eur", "property_filter", {"filter": {"and": []}}, "wrong property filter"),
    ("true", "property_filter", {"filter": {"and": []}}, "wrong property filter"),
    ("false", "property_filter", {"filter": {"and": []}}, "wrong property filter"),
    ("events", "type", "goal_unique_count", "wrong type/goal"),
    ("amount", "goal_id", 999, "wrong type/goal"),
    ("eur", "outlier_limit_method", "quantile", "must not limit outliers"),
    ("events", "property_filter", {"filter": {"and": [{"eq": [{"var": {"path": "currency"}}, {"value": "EUR"}]}]}},
     "must have no property filter"),
    ("amount", "property_filter", json.dumps({"filter": {"and": [{"eq": [{"var": {"path": "gift"}}, {"value": True}]}]}}),
     "must have no property filter"),
])
def test_existing_metric_validation(runner, key, field, wrong, match):
    name = metric_specs()[key]["name"]
    cli, calls, specs = _metric_cli(runner, {name: {field: wrong}})
    with patch("e2e_runner.run_abs", side_effect=cli), pytest.raises(RuntimeError, match=match):
        runner._ensure_case_metrics()


@pytest.mark.parametrize("empty", [None, "", {}, {"filter": {"and": []}}, json.dumps({"filter": {"and": []}})])
def test_unfiltered_metrics_accept_an_empty_filter(runner, empty):
    overrides = {metric_specs()[key]["name"]: {"property_filter": empty} for key in ("events", "amount", "nested")}
    cli, calls, specs = _metric_cli(runner, overrides)
    with patch("e2e_runner.run_abs", side_effect=cli):
        runner._ensure_case_metrics()


def test_duplicate_case_metric_names_are_refused(runner):
    def cli(args, *a, **kw):
        if args[:2] == ["metrics", "list"]:
            name = args[args.index("--search") + 1]
            return 0, json.dumps([{"id": 1, "name": name}, {"id": 2, "name": name}])
        return 0, ""
    runner.goal_id = "183"
    with patch("e2e_runner.run_abs", side_effect=cli), pytest.raises(RuntimeError, match="named"):
        runner._ensure_case_metrics()


@pytest.mark.parametrize("status,review,archived,expected", [
    ("activated", None, False, []),
    ("draft", None, False, [["metrics", "review", "request"], ["metrics", "review", "approve"], ["metrics", "activate"]]),
    ("draft", {"status": "pending"}, False, [["metrics", "review", "approve"], ["metrics", "activate"]]),
    ("draft", {"status": "approved"}, False, [["metrics", "activate"]]),
    ("activated", None, True, [["metrics", "archive"]]),
    ("draft", {"status": "approved"}, True, [["metrics", "archive"], ["metrics", "activate"]]),
])
def test_case_metric_left_inactive_is_resumed(runner, status, review, archived, expected):
    # A run whose review/activation failed left the metric draft or archived; resume it.
    cli, calls, specs = _metric_cli(runner, status=status, review=review, archived=archived)
    with patch("e2e_runner.run_abs", side_effect=cli):
        runner._ensure_case_metrics()
    tail = [c[:3] if c[1] == "review" else c[:2] for c in calls
            if c[0] == "metrics" and c[1] in ("review", "activate", "archive")]
    assert tail == expected * len(specs)


def test_new_case_metric_is_reviewed_and_activated(runner):
    created = {}
    def cli(args, *a, **kw):
        if args[:2] == ["metrics", "list"]:
            return 0, "[]"
        if args[:2] == ["metrics", "create"]:
            name = args[args.index("--name") + 1]
            created[name] = str(500 + len(created))
            return 0, json.dumps({"id": int(created[name])})
        if args[:2] == ["metrics", "get"]:
            assert "--raw" in args
            name = next(n for n, i in created.items() if i == args[2])
            spec = next(s for s in metric_specs().values() if s["name"] == name)
            return 0, json.dumps({"type": spec["type"], "goal_id": 183, "outlier_limit_method": "unlimited",
                                  "value_source_property": spec.get("path"), "property_filter": spec.get("filter"),
                                  "lifecycle_status": "draft", "review": None})
        calls.append(list(args))
        return 0, ""
    calls = []
    runner.goal_id = "183"
    with patch("e2e_runner.run_abs", side_effect=cli):
        runner._ensure_case_metrics()
    assert len(created) == len(metric_specs())
    assert [c[:3] if c[1] == "review" else c[:2] for c in calls][:3] == [
        ["metrics", "review", "request"], ["metrics", "review", "approve"], ["metrics", "activate"]]


@pytest.mark.parametrize("requested,ran", [(False, False), (True, True)])
def test_baseline_skipped_sdk_runs_cases_only_when_requested(runner, monkeypatch, requested, ran):
    # A wrapper answering 501 is skipped by the baseline unless named with --sdk; its cases follow.
    runner.sdk_results = {"javascript": {"status": "skipped"}}
    runner.requested_sdks = {"javascript"} if requested else set()
    sent = []
    monkeypatch.setattr(runner, "_send_event_case", lambda sdk, url, case, deadline: sent.append(case["name"]))
    runner.run_event_cases()
    assert bool(sent) is ran
    if not ran:
        rows = runner.case_results["javascript"]
        assert rows and {r["status"] for r in rows.values()} == {"unsupported"}
        result = {"overall_pass": True}
        runner.verify_event_cases(result)
        assert result["overall_pass"]


def test_metric_definitions_are_pinned_literally():
    specs = metric_specs()
    assert specs["eur"]["filter"] == {"filter": {"and": [{"eq": [{"var": {"path": "currency"}}, {"value": "EUR"}]}]}}
    assert specs["true"]["filter"] == {"filter": {"and": [{"eq": [{"var": {"path": "gift"}}, {"value": True}]}]}}
    assert specs["false"]["filter"] == {"filter": {"and": [{"eq": [{"var": {"path": "gift"}}, {"value": False}]}]}}
    assert specs["nested"]["path"] == "order/total"
    assert specs["amount"]["path"] == "amount"
    assert specs["events"]["type"] == "goal_count"


def test_unmeasurable_zero_expectation_fails(runner):
    # unicode expects 0 events and amount 0: a missing measurement must not read as 0.
    assert measured_total(None, "count") is None
    def query(mid, sdk, name, *rest, **kw):
        if name == "unicode" and mid == runner.case_metric_ids["amount"]:
            return None
        return backend(runner, sdk, name, mid)
    with patch.object(runner, "_query_metric", side_effect=query), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = verify(runner)
    row = result["event_cases"]["javascript"]["unicode"]
    assert row["status"] == "fail" and row["metrics"]["amount"]["actual"] is None


def _sequence(runner, name):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    created = {"result": {"contextId": "ctx", "ready": True, "failed": False, "preReadyTracked": True}}
    with patch.object(runner, "_wrapper_post", return_value=created) as post, \
         patch("e2e_runner.requests.delete"):
        runner._send_event_case("javascript", "http://wrapper", case)
    return [(c.args[0], c.args[1] if len(c.args) > 1 else None) for c in post.call_args_list]


def test_multiple_units_exposes_both_experiments(runner):
    treatments = [body["experimentName"] for url, body in _sequence(runner, "multiple_units") if url.endswith("/treatment")]
    assert treatments == ["e2e-abcd1234-cases", "e2e-abcd1234-session"]


def test_pre_ready_primes_exposure_before_goal_context(runner):
    calls = _sequence(runner, "pre_ready")
    kinds = [url.rsplit("/", 1)[-1] for url, _ in calls]
    assert kinds == ["context", "treatment", "publish", "context", "treatment", "publish"]
    treatments = [body["experimentName"] for url, body in calls if url.endswith("/treatment")]
    assert treatments == ["e2e-abcd1234-prime", "e2e-abcd1234-cases"]


def test_duplicate_exposures_fail_raw_arrival(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    rows.insert(1, dict(rows[0]))
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        result = runner._verify_arrival("javascript", case)
    assert not result["pass"]
    assert "exactly one exposure" in result["errors"][0]


@pytest.mark.parametrize("row", [None, "row", 7, []])
@pytest.mark.parametrize("page", [1, 2])
def test_non_object_collector_row_is_unmeasurable(runner, row, page):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    if page == 1:
        pages = [rows + [row]]
    else:
        pages = [rows + [dict(rows[0], unit_uid="someone-else")] * (500 - len(rows)), [row]]
    with patch("e2e_runner.run_abs", side_effect=[(0, json.dumps(p)) for p in pages]):
        assert runner._verify_arrival("javascript", case) == {"pass": False, "errors": ["Collector event query unmeasurable"]}


@pytest.mark.parametrize("properties", [
    '{"a": {"b": 1E-99999999999999999999999}}',  # Decimal raises InvalidOperation (an ArithmeticError)
    '{"a": ' * 2000 + "1" + "}" * 2000,           # nested past the recursion limit
])
def test_unreadable_property_fails_its_case(runner, properties):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    rows[-1]["properties"] = properties
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case) == {"pass": False, "errors": ["Malformed collector properties"]}


DEEP = '{"a": ' * 100000 + "1" + "}" * 100000  # past CPython's default recursion limit (3.11 and 3.14)


# json.loads raises a plain ValueError on an integer past Python's 4300-digit limit.
@pytest.mark.parametrize("bad_row", [DEEP, '{"x": ' + "9" * 5000 + "}", '{"x": 1e9999999999999999999}'])
def test_unparseable_response_page_is_unmeasurable(runner, bad_row):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = json.dumps(raw_fixture(runner, case))
    with patch("e2e_runner.run_abs", return_value=(0, rows[:-1] + ", " + bad_row + "]")):
        assert runner._verify_arrival("javascript", case) == {"pass": False, "errors": ["Collector event query unmeasurable"]}


@pytest.mark.parametrize("bad", [DEEP, '[{"x": ' + "9" * 5000 + "}]"])
def test_unparseable_metric_response_is_unmeasurable(runner, bad):
    with patch("e2e_runner.run_abs", return_value=(0, bad)):
        assert runner._query_metric(1, "javascript", "strings") is None


def test_deeply_nested_exposure_attributes_fail_their_case(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    rows[0]["unit_attributes"] = DEEP
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case) == {"pass": False, "errors": ["Exposure attributes changed"]}


@pytest.mark.parametrize("body", [DEEP, "9" * 5000, '{"x": 1e9999999999999999999}'])
def test_decorated_unreadable_output_parses_to_none(body):
    # The fallback for output with text before the JSON is as strict as the plain parse.
    assert e2e_runner.parse_json_output("abs: note\n[" + body + "]", parse_float=Decimal) is None


def test_decorated_output_keeps_parse_options():
    parsed = e2e_runner.parse_json_output('abs: note\n[{"amount": 0.100000000000000001}]', parse_float=Decimal)
    assert parsed == [{"amount": Decimal("0.100000000000000001")}]


def test_inline_property_numbers_compare_exactly(runner):
    # 0.100000000000000001 is the float 0.1; only an exact parse of the page tells them apart.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "numeric_2")
    rows = raw_fixture(runner, case)
    planned = case["goals"][-1]["amount"]  # 0.1
    for row in rows[1:]:
        row["properties"] = json.loads(row["properties"])
    page = json.dumps(rows)
    with patch("e2e_runner.run_abs", return_value=(0, page)):
        assert runner._verify_arrival("javascript", case)["pass"]
    tampered = page.replace(f'"amount": {json.dumps(planned)}', f'"amount": {json.dumps(planned)}00000000000000001')
    assert tampered != page
    with patch("e2e_runner.run_abs", return_value=(0, tampered)):
        assert not runner._verify_arrival("javascript", case)["pass"]


def test_foreign_unit_rows_are_ignored(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    rows.append(dict(rows[-1], unit_uid="someone-else", properties='{"currency":"GBP"}', agent="other-sdk"))
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case)["pass"]


@pytest.mark.parametrize("sdk,agent,ok", [
    ("python", "absmartly-python-sdk/0.4.0", True),
    ("python", "absmartly-python-sdk", False),
    # javascript-sdk sends a versioned agent since 1.14.1, so the JS lanes require xAgentHeader too.
    ("javascript", "absmartly-javascript-sdk/1.14.2", True),
    ("javascript", "absmartly-javascript-sdk", False),
    ("javascript", "absmartly-javascript-sdk/not-a-version", False),
    ("python", "absmartly-python-sdk/0.5", False),
    # The language must be the lane's SDK language (AGENT_LANGUAGE maps flutter to dart).
    ("python", "absmartly-javascript-sdk/1.14.2", False),
    ("flutter", "absmartly-dart-sdk/3.0.0", True),
])
def test_agent_version_required_unless_policy_excepts(runner, sdk, agent, ok):
    case = next(c for c in case_specs(runner.run_id, sdk) if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    for row in rows:
        row["agent"] = agent
    rows[0]["unit_attributes"] = json.dumps({"e2e_sdk": sdk, "e2e_case": "strings"})
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival(sdk, case)["pass"] is ok


def test_numbers_compare_by_value_not_spelling(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "numeric_0")
    rows = raw_fixture(runner, case)
    rows[-1]["properties"] = '{"amount":10.0}'
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case)["pass"]
    rows[-1]["properties"] = '{"amount":10.000001}'
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert not runner._verify_arrival("javascript", case)["pass"]


def test_python_null_value_is_verified(runner):
    # python3-sdk 0.5.0 keeps null property values, so python verifies null_value like every lane.
    case = next(c for c in case_specs(runner.run_id, "python") if c["name"] == "null_value")
    assert runner._case_skip("python", case) is None
    assert runner._case_skip("go", next(c for c in case_specs(runner.run_id, "go") if c["name"] == "null_value")) is None


def test_null_value_follows_a_reviewed_exception(runner):
    # The exception mechanism still skips with the policy's reason when an SDK lists one.
    e2e = runner.capability_policy["sdks"]["python"]["e2e"]
    e2e["required"] = [c for c in e2e["required"] if c != "nullPropertyValues"]
    e2e.setdefault("unsupported", {})["nullPropertyValues"] = "fixture: strips null property values"
    case = next(c for c in case_specs(runner.run_id, "python") if c["name"] == "null_value")
    assert "strips null" in runner._case_skip("python", case)


# --- One test per false-pass mutant: each fails if the matching check is removed. ---

def _all_backend(runner):
    return lambda mid, sdk, name, *rest, **kw: backend(runner, sdk, name, mid)


def test_verify_metrics_checks_event_cases(runner, monkeypatch):
    # M2: verify_metrics runs the case check after #52's baseline.
    runner.sdk_results = {"javascript": {"status": "ok", "planned_exposures": 2, "planned_goals": 1}}
    def baseline(results, active):
        results["sdks"]["javascript"] = {"status": "ok",
            **{k: {"expected": 1, "actual": 1, "pass": True} for k in ("exposures", "goals", "revenue")}}
    def query(mid, sdk, name, *rest, **kw):
        return None if name == "batch" else backend(runner, sdk, name, mid)
    monkeypatch.setattr(runner, "_verify_active_sdks", baseline)
    with patch.object(runner, "_query_metric", side_effect=query), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = runner.verify_metrics()
    assert result["sdks"]["javascript"]["status"] == "ok"
    assert result["event_cases"]["javascript"]["batch"]["status"] == "fail"
    assert not result["overall_pass"]
    assert any("event case batch" in p for p in E2ERunner.verification_problems(result))
    assert not E2ERunner.report_passes(result)


def test_cases_never_run_fail_the_run(runner, monkeypatch):
    # A run() that skips run_event_cases fails closed: every case is "not executed".
    runner.case_results = {}
    runner.sdk_results = {"javascript": {"status": "ok", "planned_exposures": 2, "planned_goals": 1}}
    monkeypatch.setattr(runner, "_verify_active_sdks", lambda results, active: None)
    with patch.object(runner, "_query_metric", return_value=None), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = runner.verify_metrics()
    assert result["event_cases"]["javascript"]["batch"]["reason"] == "Case was not executed"
    assert not result["overall_pass"]


def test_direct_baseline_verification_skips_cases(runner, monkeypatch):
    # #52's baseline checks call verify_metrics() on their own; only run() expects cases.
    runner.event_cases_expected = False
    runner.sdk_results = {"javascript": {"status": "ok", "planned_exposures": 2, "planned_goals": 1}}
    monkeypatch.setattr(runner, "_verify_active_sdks", lambda results, active: None)
    with patch.object(runner, "verify_event_cases") as cases:
        runner.verify_metrics()
    assert not cases.called


def test_dropped_case_run_still_expects_cases(runner, monkeypatch):
    runner.event_cases_expected = False
    monkeypatch.setattr(runner, "_run_sdk_scenario", lambda sdk, url: {"status": "ok"})
    monkeypatch.setattr(runner, "run_event_cases", lambda: None)
    runner.run_sdk_scenarios()
    assert runner.event_cases_expected is True


def test_run_stage_order(runner, monkeypatch):
    order = []
    for name in ("ensure_resources", "create_experiment", "start_experiment", "run_sdk_scenarios",
                 "wait_for_metrics", "print_report", "cleanup_experiment"):
        monkeypatch.setattr(runner, name, (lambda n: lambda *a: order.append(n))(name))
    monkeypatch.setattr(runner, "verify_metrics", lambda: order.append("verify_metrics") or {})
    runner.run()
    assert order == ["ensure_resources", "create_experiment", "start_experiment", "run_sdk_scenarios",
                     "wait_for_metrics", "verify_metrics", "print_report", "cleanup_experiment"]


def test_resource_and_experiment_stages_own_case_setup(runner, monkeypatch):
    order = []
    for name in ("_ensure_application", "_ensure_unit_type", "_ensure_owner", "_ensure_goal", "_ensure_metric",
                 "_ensure_revenue_metric", "_ensure_case_metrics"):
        monkeypatch.setattr(runner, name, (lambda n: lambda *a: order.append(n))(name))
    runner.ensure_resources()
    assert order[-1] == "_ensure_revenue_metric"
    calls = []
    monkeypatch.setattr(runner, "_wait_for_experiment_in_context", lambda: True)
    monkeypatch.setattr(runner, "create_case_experiments", lambda: calls.append("cases"))
    with patch("e2e_runner.run_abs", return_value=(0, "")):
        runner.start_experiment()
    assert calls == ["cases"]
    events = []
    runner.event_cases_expected = False
    monkeypatch.setattr(runner, "_run_sdk_scenario", lambda sdk, url: {"status": "ok"})
    monkeypatch.setattr(runner, "run_event_cases", lambda: events.append(runner.event_cases_expected))
    runner.run_sdk_scenarios()
    assert events == [True]

def test_cases_use_their_own_experiments(runner):
    # Case exposures go to -cases / -session, never to the baseline experiment.
    calls = _sequence(runner, "multiple_units")
    names = [body["experimentName"] for url, body in calls if url.endswith("/treatment")]
    assert names == ["e2e-abcd1234-cases", "e2e-abcd1234-session"]
    with patch("e2e_runner.run_abs", return_value=(0, '[]')) as cli:
        runner._query_metric("3", "javascript", "batch")
    assert cli.call_args.args[0][3] == "102"


def test_case_experiments_are_created_started_and_awaited(runner, monkeypatch):
    runner.unit_type = "34"
    created = iter([501, 502, 503])
    def create():
        runner.experiment_id = next(created)
    calls = []
    monkeypatch.setattr(runner, "_ensure_case_metrics", lambda: None)
    monkeypatch.setattr(runner, "_find_resource", lambda kind, name: "79")
    monkeypatch.setattr(runner, "create_experiment", create)
    monkeypatch.setattr(runner, "_wait_for_experiment_in_context",
                        lambda: calls.append(("wait", runner.experiment_id)) or True)
    with patch("e2e_runner.run_abs", side_effect=lambda args, *a, **k: calls.append(tuple(args)) or (0, "")):
        runner.create_case_experiments()
    assert (runner.case_experiment_id, runner.session_experiment_id) == (501, 503)
    assert runner.experiment_id == 100 and runner.side_experiment_ids == [501, 502, 503]
    assert calls == [("experiments", "start", "501"), ("wait", 501), ("experiments", "start", "502"), ("wait", 502), ("experiments", "start", "503"), ("wait", 503)]


def test_invisible_case_experiment_raises(runner, monkeypatch):
    monkeypatch.setattr(runner, "_ensure_case_metrics", lambda: None)
    monkeypatch.setattr(runner, "_find_resource", lambda kind, name: "79")
    monkeypatch.setattr(runner, "create_experiment", lambda: setattr(runner, "experiment_id", 501))
    monkeypatch.setattr(runner, "_wait_for_experiment_in_context", lambda: False)
    with patch("e2e_runner.run_abs", return_value=(0, "")), pytest.raises(RuntimeError, match="not visible"):
        runner.create_case_experiments()
    assert runner.side_experiment_ids == [501] and runner.experiment_id == 100


def test_cleanup_archives_every_experiment(runner, monkeypatch):
    runner.side_experiment_ids = [501, 502]
    archived = []
    monkeypatch.setattr(runner, "_archive_experiment", lambda: archived.append(runner.experiment_id))
    runner.cleanup_experiment()
    assert archived == [501, 502, 100]


@pytest.mark.parametrize("body, expected", [
    ('{"error":"Expected a not-ready context before tracking"}', "Expected a not-ready context before tracking"),
    ('{"error":"Context became ready before tracking"}', "Context became ready before tracking"),
    ('{"error":"untrusted response text"}', None),
    ('{"error":"Context became ready before tracking: untrusted response text"}', None),
    ('{"error":"untrusted Expected a not-ready context before tracking"}', None),
    ("[" * 100000 + "]" * 100000, None),
    ('{"error":["untrusted response text"]}', None),
    ('not JSON', None),
])
def test_event_case_report_preserves_only_known_wrapper_reasons(runner, body, expected):
    import requests

    response = requests.Response()
    response.status_code = 500
    response.url = "http://wrapper/context"
    response._content = body.encode("utf-8")
    with patch("e2e_runner.requests.post", return_value=response):
        runner.run_event_cases()
    row = runner.case_results["javascript"]["pre_ready"]
    generic = "500 Server Error: None for url: http://wrapper/context"
    assert row == {"status": "fail", "reason": f"{generic}: {expected}" if expected else generic}


def test_wrapper_429_stops_at_deadline(runner):
    clock = [0.0]
    limited = Mock(status_code=429)
    with patch("e2e_runner.requests.post", return_value=limited) as post, \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]), \
         patch("e2e_runner.time.sleep", side_effect=lambda t: clock.__setitem__(0, clock[0] + t)):
        runner._wrapper_post("http://w/context", {}, deadline=150)
    assert post.call_count == 2 and clock[0] == 120


@pytest.mark.parametrize("name", [c["name"] for c in case_specs("abcd1234", "javascript")])
def test_every_wrapper_call_carries_the_case_deadline(runner, name):
    # Every call of every case is bounded, and no case ever exposes the baseline experiment.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    created = {"result": {"contextId": "ctx", "ready": True, "failed": False, "preReadyTracked": True}}
    runner.timeout = 40
    with patch.object(runner, "_wrapper_post", return_value=created) as post, \
         patch("e2e_runner.requests.delete"), patch("e2e_runner.time.time", return_value=10.0):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert {c.kwargs.get("deadline") for c in post.call_args_list} == {50.0}
    assert all(c.kwargs.get("timeout") is None for c in post.call_args_list)
    treated = [c.args[1]["experimentName"] for c in post.call_args_list if c.args[0].endswith("/treatment")]
    assert treated and runner.experiment_name not in treated
    assert set(treated) <= {"e2e-abcd1234-prime", "e2e-abcd1234-cases", "e2e-abcd1234-session"}


def test_case_deadline_never_exceeds_the_run_budget(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    created = {"result": {"contextId": "ctx", "ready": True, "failed": False}}
    runner.timeout = 40
    with patch.object(runner, "_wrapper_post", return_value=created) as post, \
         patch("e2e_runner.requests.delete"), patch("e2e_runner.time.time", return_value=10.0):
        runner._send_event_case("javascript", "http://wrapper", case, 25.0)
    assert {c.kwargs.get("deadline") for c in post.call_args_list} == {25.0}


def test_each_sdk_gets_its_own_send_budget(runner, monkeypatch):
    # The clock moves while sending: each SDK's budget starts when that SDK starts,
    # and holds for all of that SDK's cases.
    clock = [100.0]
    runner.timeout = 30
    runner.sdks = {"javascript": "http://a", "python": "http://b", "go": "http://c"}
    seen = {}
    def send(sdk, base_url, case, deadline):
        seen.setdefault(sdk, set()).add(deadline)
        clock[0] += 1
    monkeypatch.setattr(runner, "_case_skip", lambda sdk, case: None)
    monkeypatch.setattr(runner, "_send_event_case", send)
    with patch("e2e_runner.time.time", side_effect=lambda: clock[0]):
        runner.run_event_cases()
    n = len(case_specs(runner.run_id, "javascript"))
    assert seen == {"javascript": {130.0}, "python": {130.0 + n}, "go": {130.0 + 2 * n}}


def test_wrapper_call_after_budget_is_refused(runner):
    with patch("e2e_runner.requests.post") as post, patch("e2e_runner.time.time", return_value=200.0), \
         pytest.raises(RuntimeError, match="budget exhausted"):
        runner._wrapper_post("http://w/track", {}, deadline=150)
    assert not post.called


def test_slow_wrapper_stops_at_the_budget(runner):
    # A wrapper that answers 200 slowly still cannot run the case past its deadline.
    clock = [0.0]
    def slow(*a, **kw):
        clock[0] += 25
        return Mock(status_code=200, json=lambda: {"result": {"contextId": "c", "ready": True, "failed": False}})
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    runner.timeout = 300
    with patch("e2e_runner.requests.post", side_effect=slow), patch("e2e_runner.requests.delete"), \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]), pytest.raises(RuntimeError, match="budget exhausted"):
        runner._send_event_case("javascript", "http://wrapper", case)
    # Calls stop exactly at the budget: no call starts at t >= deadline.
    assert clock[0] == 300


def test_sentinel_reads_the_cases_experiment(runner):
    runner.case_results = {"javascript": {"batch": {"status": "sent"}}}
    with patch("e2e_runner.run_abs", return_value=(0, "[]")) as cli, patch("e2e_runner.time.time", return_value=0):
        runner._sentinels_landed(42.0)
    args = cli.call_args.args[0]
    assert args[3] == "102"
    assert json.loads(args[args.index("--filter") + 1]) == eq_filter(e2e_sdk="javascript", e2e_case="batch")


def _side_runner(runner, monkeypatch, start_rc=0, ids=(501, 502, 503)):
    runner.unit_type = "34"
    made = []
    created = iter(ids)
    def create():
        made.append((runner.unit_type, runner.experiment_suffix))
        runner.experiment_id = next(created)
        runner.experiment_name = f"e2e-{runner.run_id}-{runner.experiment_suffix}"
    monkeypatch.setattr(runner, "_ensure_case_metrics", lambda: None)
    monkeypatch.setattr(runner, "_find_resource", lambda kind, name: "79")
    monkeypatch.setattr(runner, "create_experiment", create)
    monkeypatch.setattr(runner, "_wait_for_experiment_in_context", lambda: True)
    patcher = patch("e2e_runner.run_abs", return_value=(start_rc, "boom" if start_rc else ""))
    return made, patcher


def test_side_experiments_unit_types_and_names(runner, monkeypatch):
    made, patcher = _side_runner(runner, monkeypatch)
    with patcher:
        runner.create_case_experiments()
    assert made == [("34", "cases"), ("34", "prime"), ("79", "session")]
    assert runner.case_experiment_name == "e2e-abcd1234-cases"
    assert runner.session_experiment_name == "e2e-abcd1234-session"
    assert runner.prime_experiment_name == "e2e-abcd1234-prime"
    assert runner.unit_type == "34" and runner.experiment_suffix is None


def test_side_experiment_start_failure_raises(runner, monkeypatch):
    made, patcher = _side_runner(runner, monkeypatch, start_rc=1)
    with patcher, pytest.raises(RuntimeError, match="Start cases experiment"):
        runner.create_case_experiments()
    assert runner.side_experiment_ids == [501]


def test_side_experiment_create_without_id_raises(runner, monkeypatch):
    made, patcher = _side_runner(runner, monkeypatch, ids=(None,))
    with patcher, pytest.raises(RuntimeError, match="cases experiment was not created"):
        runner.create_case_experiments()
    assert runner.side_experiment_ids == []


def test_raw_arrival_failure_fails_case(runner):
    # M4: a failing raw collector check fails the case even when metrics match.
    with patch.object(runner, "_query_metric", side_effect=_all_backend(runner)), \
         patch.object(runner, "_verify_arrival", side_effect=lambda sdk, case, *a: {"pass": case["name"] != "strings", "errors": ["x"]}):
        result = verify(runner)
    assert result["event_cases"]["javascript"]["strings"]["status"] == "fail"
    assert result["event_cases"]["javascript"]["booleans"]["status"] == "pass"
    assert not result["overall_pass"]


def test_unsent_case_fails_run(runner):
    # M11: a case whose send failed fails the run.
    runner.case_results["javascript"]["batch"] = {"status": "fail", "reason": "wrapper 500"}
    with patch.object(runner, "_query_metric", side_effect=_all_backend(runner)), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = verify(runner)
    assert result["event_cases"]["javascript"]["batch"]["status"] == "fail"
    assert not result["overall_pass"]


def test_case_units_stay_out_of_the_baseline_segment(runner):
    # #52's baseline segments on sdk_name; case units carry e2e_sdk instead, so they never
    # inflate the baseline participant, goal or revenue counts.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    created = {"result": {"contextId": "ctx", "ready": True, "failed": False}}
    with patch.object(runner, "_wrapper_post", return_value=created) as post, \
         patch("e2e_runner.requests.delete"):
        runner._send_event_case("javascript", "http://wrapper", case)
    attributes = post.call_args_list[0].args[1]["attributes"]
    assert attributes == {"e2e_sdk": "javascript", "e2e_case": "batch"}


def test_exposure_to_another_experiment_does_not_count(runner):
    # M6
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    rows[0]["experiment_id"] = 999
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert not runner._verify_arrival("javascript", case)["pass"]


def test_repeated_goals_are_a_multiset(runner):
    # M5: one of seven identical goals arriving must fail.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "repeated")
    rows = raw_fixture(runner, case)
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case)["pass"]
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows[:2]))):
        assert not runner._verify_arrival("javascript", case)["pass"]


def test_case_expectations_are_literal(runner):
    # M19/M21/M22: expected values pinned, not read back from the code under test.
    cases = {c["name"]: c["expected"] for c in case_specs(runner.run_id, "javascript")}
    assert cases["nested"]["nested"] == Decimal("6.6")
    assert cases["strings"]["eur"] == 2
    assert (cases["booleans"]["true"], cases["booleans"]["false"]) == (2, 1)
    assert cases["no_properties"]["events"] == 1 and cases["null_properties"]["events"] == 1
    assert cases["null_properties"]["amount"] == 0
    assert cases["repeated"]["events"] == 7 and cases["batch"]["events"] == 300
    assert cases["numeric_total"]["amount"] == Decimal("1000016.6")
    assert [cases[f"numeric_{i}"]["amount"] for i in range(6)] == \
        [10, Decimal("10.5"), Decimal("0.1"), -4, 0, 1000000]


def test_429_in_an_id_does_not_retry():
    fail = Mock(returncode=1, stdout="", stderr="Error: metric 429 not found")
    with patch("e2e_runner.subprocess.run", return_value=fail) as run, patch("e2e_runner.time.sleep") as sleep:
        assert run_abs(["metrics", "get", "429"])[0] == 1
    assert run.call_count == 1 and not sleep.called


def test_429_retry_stops_at_deadline():
    clock = [0.0]
    fail = Mock(returncode=1, stdout="", stderr="API error: Request failed with status code 429")
    with patch("e2e_runner.subprocess.run", return_value=fail) as run, \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]), \
         patch("e2e_runner.time.sleep", side_effect=lambda t: clock.__setitem__(0, clock[0] + t)):
        run_abs(["metrics", "list"], deadline=150)
    assert run.call_count == 2 and clock[0] == 120


def test_sentinel_query_carries_deadline(runner):
    runner.case_results = {"javascript": {"batch": {"status": "sent"}}}
    seen = []
    def cli(args, *a, **kw):
        seen.append(kw.get("deadline"))
        return 0, json.dumps([{"metric_id": runner.case_metric_ids["events"],
                               "variants": [{"variant": 0, "unit_count": 1, "count": BATCH_SIZE}]}])
    with patch("e2e_runner.run_abs", side_effect=cli), patch("e2e_runner.time.time", return_value=0):
        assert runner._sentinels_landed(42.0)
    assert seen == [42.0]


def test_other_goal_names_do_not_count(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    rows.append(dict(rows[-1], goal_name="refund", properties='{"currency":"GBP"}'))
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case)["pass"]


def test_rate_limit_phrase_inside_a_line_does_not_retry():
    # N14: only the CLI's leading "Rate limit exceeded." line is a 429, not a quoted name.
    fail = Mock(returncode=1, stdout="", stderr="Not found: metric 'Rate limit exceeded.' does not exist")
    with patch("e2e_runner.subprocess.run", return_value=fail) as run, patch("e2e_runner.time.sleep") as sleep:
        assert run_abs(["metrics", "get", "1"])[0] == 1
    assert run.call_count == 1 and not sleep.called


def test_case_verification_carries_one_deadline(runner):
    # Every query in verify_event_cases, metrics and raw events, shares one budget.
    runner.timeout = 50
    seen = []
    def cli(args, *a, **kw):
        seen.append((args[0], kw.get("deadline")))
        return 1, "boom"
    with patch("e2e_runner.time.time", return_value=1000.0), patch("e2e_runner.run_abs", side_effect=cli):
        verify(runner)
    assert {kind for kind, _ in seen} == {"experiments", "events"}
    assert {d for _, d in seen} == {1050.0}


def test_create_experiment_names_side_experiments(runner):
    # The real create_experiment, not a fake: side experiments get their suffix, the baseline none.
    runner.app_id, runner.unit_type, runner.owner_id = "90", "34", "7"
    names = []
    def cli(args, *a, **kw):
        if args[:2] == ["experiments", "create"]:
            names.append(args[args.index("--name") + 1])
        return 0, '{"id": 700}'
    with patch("e2e_runner.run_abs", side_effect=cli):
        for suffix in ("cases", "session", None):
            runner.experiment_suffix = suffix
            runner.experiment_id = None
            runner.create_experiment()
    assert names == ["e2e-abcd1234-cases", "e2e-abcd1234-session", "e2e-abcd1234"]


def test_slow_sdk_does_not_starve_the_next(runner, monkeypatch):
    # sdk "slow" spends its whole share; "fast" still gets a full share and sends every case.
    clock = [0.0]
    runner.timeout = 60
    runner.sdks = {"slow": "http://slow", "fast": "http://fast"}
    monkeypatch.setattr(runner, "_case_skip", lambda sdk, case: None)
    monkeypatch.setattr(runner, "_verify_arrival", lambda *a: {"pass": True, "errors": []})
    def post(url, **kw):
        clock[0] += 25 if url.startswith("http://slow") else 0
        return Mock(status_code=200, json=lambda: {"result": {"contextId": "c", "ready": True, "failed": False, "preReadyTracked": True}})
    with patch("e2e_runner.requests.post", side_effect=post), patch("e2e_runner.requests.delete"), \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]):
        runner.run_event_cases()
    assert any(r["status"] == "fail" for r in runner.case_results["slow"].values())
    assert all(r["status"] == "sent" for r in runner.case_results["fast"].values())


@pytest.mark.parametrize("name", ["batch", "pre_ready"])
def test_contexts_deleted_when_budget_runs_out(runner, name):
    clock = [0.0]
    def post(url, **kw):
        clock[0] += 25
        return Mock(status_code=200, json=lambda: {"result": {"contextId": "c", "ready": True, "failed": False, "preReadyTracked": True}})
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    runner.timeout = 60
    with patch("e2e_runner.requests.post", side_effect=post), patch("e2e_runner.requests.delete") as delete, \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]), pytest.raises(RuntimeError, match="budget exhausted"):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert [c.args[0] for c in delete.call_args_list] == ["http://wrapper/context/c"]


def test_priming_context_deleted_when_budget_runs_out(runner):
    # timeout=40 with 25 s calls: the budget runs out on the priming /treatment.
    clock = [0.0]
    posted = []
    def post(url, **kw):
        posted.append(url)
        clock[0] += 25
        return Mock(status_code=200, json=lambda: {"result": {"contextId": "p", "ready": True, "failed": False}})
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "pre_ready")
    runner.timeout = 40
    with patch("e2e_runner.requests.post", side_effect=post), patch("e2e_runner.requests.delete") as delete, \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]), pytest.raises(RuntimeError, match="budget exhausted"):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert posted == ["http://wrapper/context", "http://wrapper/context/p/treatment"]
    assert [c.args[0] for c in delete.call_args_list] == ["http://wrapper/context/p"]


@pytest.mark.parametrize("name,body,match", [
    ("batch", {"contextId": "c", "ready": False, "failed": False}, "not ready"),
    ("batch", {"contextId": "c", "ready": True, "failed": True}, "not ready"),
    ("batch", {"contextId": "c", "ready": "false", "failed": False}, "not ready"),
    ("pre_ready", {"contextId": "c", "ready": True, "failed": False}, "not-ready state"),
])
def test_rejected_context_is_still_deleted(runner, name, body, match):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    def post(url, **kw):
        # The priming context of pre_ready is fine; the case context is the one rejected.
        if url.endswith("/context") and "preReadyGoals" not in kw.get("json", {}) and name == "pre_ready":
            reply = {"contextId": "p", "ready": True, "failed": False}
        else:
            reply = body if url.endswith("/context") else {}
        return Mock(status_code=200, json=lambda: {"result": reply})
    with patch("e2e_runner.requests.post", side_effect=post), patch("e2e_runner.requests.delete") as delete, \
         pytest.raises(RuntimeError, match=match):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert "http://wrapper/context/c" in [c.args[0] for c in delete.call_args_list]


def test_context_without_id_fails_without_delete(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    with patch("e2e_runner.requests.post", return_value=Mock(status_code=200, json=lambda: {"result": {}})), \
         patch("e2e_runner.requests.delete") as delete, pytest.raises(RuntimeError, match="not created"):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert not delete.called


def test_raw_events_are_read_across_pages(runner):
    # 500 rows of another goal fill page 1; the case's own goals are on page 2.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    rows = raw_fixture(runner, case)
    filler = [dict(rows[-1], goal_name="refund", properties="{}") for _ in range(500)]
    pages = [filler, rows]
    skips = []
    def cli(args, *a, **kw):
        skips.append(args[args.index("--skip") + 1])
        return 0, json.dumps(pages.pop(0) if pages else [])
    with patch("e2e_runner.run_abs", side_effect=cli):
        assert runner._verify_arrival("javascript", case)["pass"]
    assert skips == ["0", "500"]


def test_endless_raw_pages_report_the_limit(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "strings")
    full = json.dumps([dict(raw_fixture(runner, case)[0])] * 500)
    with patch("e2e_runner.run_abs", return_value=(0, full)):
        result = runner._verify_arrival("javascript", case)
    assert not result["pass"] and result["errors"] == ["Collector event pagination limit exceeded"]


def test_failing_cleanup_delete_keeps_the_original_error(runner):
    import requests as real_requests
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    bad = Mock(); bad.raise_for_status.side_effect = real_requests.HTTPError("500 on DELETE")
    with patch("e2e_runner.requests.post", return_value=Mock(status_code=200, json=lambda: {"result": {"contextId": "c", "ready": False}})), \
         patch("e2e_runner.requests.delete", return_value=bad), pytest.raises(RuntimeError, match="not ready"):
        runner._send_event_case("javascript", "http://wrapper", case)


def test_failing_cleanup_delete_raises_when_the_case_succeeded():
    import requests as real_requests
    bad = Mock(); bad.raise_for_status.side_effect = real_requests.HTTPError("500 on DELETE")
    with patch("e2e_runner.requests.delete", return_value=bad), pytest.raises(real_requests.HTTPError):
        E2ERunner._delete_context("http://wrapper/context/c")


def _ok(reply):
    return Mock(status_code=200, json=lambda: {"result": reply})


def _http_error(message):
    import requests as real_requests
    bad = Mock()
    bad.raise_for_status.side_effect = real_requests.HTTPError(message)
    return bad


def test_failing_priming_delete_keeps_the_priming_error(runner):
    # D4: the priming treatment fails and its DELETE fails too; the treatment error wins.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "pre_ready")
    def post(url, **kw):
        if url.endswith("/p/treatment"):
            raise RuntimeError("priming treatment failed")
        return _ok({"contextId": "p", "ready": True, "failed": False})
    with patch("e2e_runner.requests.post", side_effect=post), \
         patch("e2e_runner.requests.delete", return_value=_http_error("500 on DELETE")), \
         pytest.raises(RuntimeError, match="priming treatment failed"):
        runner._send_event_case("javascript", "http://wrapper", case)


def test_failing_priming_delete_is_reported(runner):
    # D5: an otherwise good priming context whose DELETE fails is not silently ignored.
    import requests as real_requests
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "pre_ready")
    deletes = []
    def delete(url, **kw):
        deletes.append(url)
        return _http_error("500 on DELETE") if url.endswith("/p") else Mock()
    with patch("e2e_runner.requests.post", return_value=_ok({"contextId": "p", "ready": True, "failed": False})), \
         patch("e2e_runner.requests.delete", side_effect=delete), pytest.raises(real_requests.HTTPError):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert deletes == ["http://wrapper/context/p"]


@pytest.mark.parametrize("name", ["batch", "pre_ready"])
def test_failing_delete_after_a_good_case_is_reported(runner, name):
    # D8: a case that sent everything but cannot delete its context raises through _send_event_case.
    import requests as real_requests
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    reply = {"contextId": "c", "ready": True, "failed": False, "preReadyTracked": True}
    def delete(url, **kw):
        return _http_error("500 on DELETE") if url.endswith("/c") else Mock()
    with patch("e2e_runner.requests.post", return_value=_ok(reply)), \
         patch("e2e_runner.requests.delete", side_effect=delete), pytest.raises(real_requests.HTTPError):
        runner._send_event_case("javascript", "http://wrapper", case)


def test_good_case_inside_an_outer_handler_still_reports_a_failed_delete(runner):
    # The flag is local: an exception an outer except block is handling does not hide the DELETE error.
    import requests as real_requests
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    with patch("e2e_runner.requests.post", return_value=_ok({"contextId": "c", "ready": True, "failed": False})), \
         patch("e2e_runner.requests.delete", return_value=_http_error("500 on DELETE")):
        try:
            raise ValueError("outer")
        except ValueError:
            with pytest.raises(real_requests.HTTPError):
                runner._send_event_case("javascript", "http://wrapper", case)


def test_null_property_value_must_arrive_intact(runner):
    # {"amount": null} reaching the collector as {} is the strip_nulls defect; it must fail.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "null_value")
    rows = raw_fixture(runner, case)
    assert json.loads(rows[-1]["properties"]) == {"amount": None}
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case)["pass"]
    rows[-1]["properties"] = "{}"
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert not runner._verify_arrival("javascript", case)["pass"]


@pytest.mark.parametrize("name,failing_url", [
    ("batch", "http://wrapper/context/c/publish"),
    ("close", "http://wrapper/context/c/finalize"),
    ("pre_ready", "http://wrapper/context/p/publish"),
])
def test_final_call_error_wins_over_a_failed_delete(runner, name, failing_url):
    # The success flag is set only after the last call: a failing publish/finalize plus a
    # failing DELETE reports the publish/finalize error.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    def post(url, **kw):
        if url == failing_url:
            raise RuntimeError("final call failed")
        reply = {"contextId": "p" if "preReadyGoals" not in kw.get("json", {}) and name == "pre_ready" else "c",
                 "ready": True, "failed": False, "preReadyTracked": True}
        return _ok(reply)
    with patch("e2e_runner.requests.post", side_effect=post), \
         patch("e2e_runner.requests.delete", return_value=_http_error("500 on DELETE")), \
         pytest.raises(RuntimeError, match="final call failed"):
        runner._send_event_case("javascript", "http://wrapper", case)


@pytest.mark.parametrize("name", ["null_properties", "no_properties"])
def test_goal_without_properties_matches_an_empty_collector_row(runner, name):
    # N2: a goal sent with null/no properties is stored as {} and must match it.
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == name)
    rows = raw_fixture(runner, case)
    rows[-1]["properties"] = "{}"
    with patch("e2e_runner.run_abs", return_value=(0, json.dumps(rows))):
        assert runner._verify_arrival("javascript", case)["pass"]


# #52's readiness poll gates on per-SDK baseline metrics (monotonic clock). The event
# cases add one condition to it: their batch sentinel must also have landed.

def _ready_baseline(runner, monkeypatch):
    runner.sdk_results = {"javascript": {"status": "ok", "planned_exposures": 2, "planned_goals": 1}}
    monkeypatch.setattr(runner, "_fetch_metrics_for_sdk",
                        lambda sdk: ({"variants": [{"variant": 0, "unit_count": 2, "count": 1}]}, None))
    monkeypatch.setattr(runner, "_fetch_revenue", lambda sdk: (10, None))


def _fake_clock():
    clock = [1000.0]
    return clock, (patch("e2e_runner.time.time", side_effect=lambda: clock[0]),
                   patch("e2e_runner.time.monotonic", side_effect=lambda: clock[0]),
                   patch("e2e_runner.time.sleep", side_effect=lambda t: clock.__setitem__(0, clock[0] + t)),
                   patch("e2e_runner.run_abs", return_value=(0, "")))


def test_poll_waits_for_sentinels(runner, monkeypatch):
    # M1: a ready baseline alone does not end the poll; the event cases' batch must land.
    _ready_baseline(runner, monkeypatch)
    runner.timeout = 60
    runner.case_results = {"javascript": {"batch": {"status": "sent"}}}
    landed = [False, False, True]
    def query(mid, sdk, name, *rest, **kw):
        assert (sdk, name) == ("javascript", "batch")
        count = BATCH_SIZE if landed.pop(0) else 0
        return {"metric_id": mid, "variants": [{"variant": 0, "unit_count": 1, "count": count}]}
    clock, patches = _fake_clock()
    with patches[0], patches[1], patches[2], patches[3], \
         patch.object(runner, "_query_metric", side_effect=query) as q:
        runner.wait_for_metrics()
    assert q.call_count == 3 and not landed
    assert clock[0] == 1010


def test_poll_without_event_cases_ignores_sentinels(runner, monkeypatch):
    # #52's own path (verify_metrics without run()) never queries the case experiments.
    _ready_baseline(runner, monkeypatch)
    runner.event_cases_expected = False
    clock, patches = _fake_clock()
    with patches[0], patches[1], patches[2], patches[3], patch.object(runner, "_query_metric") as q:
        runner.wait_for_metrics()
    assert not q.called and clock[0] == 1000


def test_poll_respects_deadline_with_sentinels(runner, monkeypatch):
    # Slow sentinel queries across 22 SDKs never carry the poll past --timeout.
    _ready_baseline(runner, monkeypatch)
    runner.timeout = 150
    runner.sdks = {f"sdk{i}": "http://x" for i in range(22)}
    runner.case_results = {s: {"batch": {"status": "sent"}} for s in runner.sdks}
    clock, patches = _fake_clock()
    def slow_query(mid, sdk, name, *rest, **kw):
        clock[0] += 100
        count = BATCH_SIZE if sdk != "sdk21" else 0
        return {"metric_id": mid, "variants": [{"variant": 0, "unit_count": 1, "count": count}]}
    with patches[0], patches[1], patches[2], patches[3], \
         patch.object(runner, "_query_metric", side_effect=slow_query) as q:
        runner.wait_for_metrics()
    assert q.call_count <= 3 and clock[0] <= 1000 + 150 + 100


def test_sentinel_deadline_matches_the_poll_deadline(runner, monkeypatch):
    # The deadline the sentinel queries get equals the poll's own deadline.
    _ready_baseline(runner, monkeypatch)
    runner.timeout = 30
    runner.case_results = {"javascript": {"batch": {"status": "sent"}}}
    seen = []
    def query(mid, sdk, name, *rest, deadline=None, **kw):
        seen.append(deadline)
        return {"metric_id": mid, "variants": [{"variant": 0, "unit_count": 1, "count": BATCH_SIZE}]}
    clock, patches = _fake_clock()
    with patches[0], patches[1], patches[2], patches[3], patch.object(runner, "_query_metric", side_effect=query):
        runner.wait_for_metrics()
    assert seen == [1030.0]


def test_numeric_tolerance_boundary():
    assert matches(Decimal('10.5'), Decimal('10.5000000005'))
    assert not matches(Decimal('10.5'), Decimal('10.505'))
    assert not matches(Decimal('1000016.6'), Decimal('1000016.595'))
    assert not matches(Decimal('0.1'), Decimal('0.10000001'))


def test_expired_cli_deadline_starts_no_process():
    with patch('e2e_runner.time.time', return_value=5), patch('e2e_runner.subprocess.run') as process:
        rc, output = run_abs(['events', 'list'], deadline=1)
    assert rc != 0 and 'budget exhausted' in output
    process.assert_not_called()


def test_cli_timeout_is_remaining_budget():
    import subprocess
    with patch('e2e_runner.time.time', return_value=5), \
         patch('e2e_runner.subprocess.run', side_effect=subprocess.TimeoutExpired('abs', 2)) as process:
        rc, output = run_abs(['events', 'list'], deadline=7)
    assert process.call_args.kwargs['timeout'] == 2
    assert rc != 0 and 'timed out' in output


def test_verifier_stops_starting_processes_after_deadline(runner):
    clock = [0.0]
    runner.timeout = 1
    starts = []
    def process(*a, **kw):
        starts.append(clock[0])
        assert kw['timeout'] <= 1
        clock[0] += 30
        return Mock(returncode=1, stdout='', stderr='backend unavailable')
    with patch('e2e_runner.time.time', side_effect=lambda: clock[0]), \
         patch('e2e_runner.subprocess.run', side_effect=process):
        result = verify(runner)
    assert starts == [0.0]
    assert not result['overall_pass']


def test_case_metrics_are_provisioned_with_case_experiments(runner, monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "_ensure_case_metrics", lambda: calls.append("metrics"))
    monkeypatch.setattr(runner, "_find_resource", lambda kind, name: "79")
    monkeypatch.setattr(runner, "_create_side_experiment", lambda suffix, unit: calls.append(suffix) or (500, f"e2e-{suffix}"))
    runner.create_case_experiments()
    assert calls == ["metrics", "cases", "prime", "session"]


def test_wrapper_post_uses_remaining_budget_as_timeout(runner):
    runner.timeout = 40
    with patch("e2e_runner.time.time", return_value=35), \
         patch("e2e_runner.requests.post", return_value=Mock(status_code=200, json=lambda: {"result": {}})) as post:
        runner._wrapper_post("http://wrapper/context", {}, deadline=40)
    assert post.call_args.kwargs["timeout"] == 5


def test_wrapper_post_caps_long_remaining_budget_at_30_seconds(runner):
    with patch("e2e_runner.time.time", return_value=10), \
         patch("e2e_runner.requests.post", return_value=Mock(status_code=200, json=lambda: {})) as post:
        runner._wrapper_post("http://wrapper/context", {}, deadline=100)
    assert post.call_args.kwargs["timeout"] == 30


def test_pre_ready_payload_contains_every_planned_goal(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "pre_ready")
    case = {**case, "goals": [{"amount": 7}, {"amount": 0.1}]}
    created = {"result": {"contextId": "ctx", "ready": True, "failed": False, "preReadyTracked": True}}
    with patch.object(runner, "_wrapper_post", return_value=created) as post, \
         patch("e2e_runner.requests.delete"), patch("e2e_runner.time.time", return_value=0):
        runner._send_event_case("javascript", "http://wrapper", case)
    payloads = [c.args[1] for c in post.call_args_list if c.args[0].endswith("/context")]
    assert len(payloads) == 2
    goals = payloads[-1]["preReadyGoals"]
    assert goals == [{"goalName": "purchase", "properties": g} for g in case["goals"]]


def _run_close_replay(runner, monkeypatch, arrival_at, delete=None, sdks=("javascript",)):
    """Every case against healthy 25 ms wrapper calls; the close batch arrives `arrival_at` s after finalize."""
    clock, finalized_at, order = [0.0], {}, []
    runner.timeout = 20
    runner.sdks = {sdk: f"http://{sdk}" for sdk in sdks}
    monkeypatch.setattr(runner, "_case_skip", lambda sdk, case: None)
    def post(url, **kw):
        clock[0] += 0.025
        sdk = url.split("/")[2]
        order.append((sdk, url.rsplit("/", 1)[-1]))
        if url.endswith("/finalize"):
            finalized_at[sdk] = clock[0]
        context = "close" if kw["json"].get("attributes", {}).get("e2e_case") == "close" else "c"
        return _ok({"contextId": context, "ready": True, "failed": False, "preReadyTracked": True})
    def arrival(sdk, case, deadline):
        assert case["name"] == "close" and clock[0] < deadline
        order.append((sdk, "arrival"))
        arrived = arrival_at is not None and clock[0] >= finalized_at[sdk] + arrival_at
        return {"pass": arrived, "errors": [] if arrived else ["not yet"]}
    def cleanup(url, **kw):
        order.append((url.split("/")[2], "delete-" + url.rsplit("/", 1)[-1]))
        return delete(url) if delete else Mock()
    def sleep(seconds):
        clock[0] += seconds
    with patch.object(runner, "_verify_arrival", side_effect=arrival), \
         patch("e2e_runner.requests.post", side_effect=post), \
         patch("e2e_runner.requests.delete", side_effect=cleanup), \
         patch("e2e_runner.time.time", side_effect=lambda: clock[0]), patch("e2e_runner.time.sleep", side_effect=sleep):
        runner.run_event_cases()
    return order, clock[0]


@pytest.mark.parametrize("arrival_at", [0, 5, 15, 21, None])  # 21: after the 20 s send deadline
def test_close_arrival_precedes_cleanup_and_never_starves_other_cases(runner, monkeypatch, arrival_at):
    # DELETE can flush too, so arrival must be seen first; the polling must not cost the others their sends.
    order, _ = _run_close_replay(runner, monkeypatch, arrival_at, sdks=("javascript", "go"))
    for sdk in runner.sdks:
        results = runner.case_results[sdk]
        assert [n for n, r in results.items() if r["status"] != "sent"] == ([] if arrival_at is not None else ["close"])
        assert set(results) == {c["name"] for c in case_specs(runner.run_id, sdk)}
        steps = [step for name, step in order if name == sdk]
        assert steps.count("delete-close") == 1 and steps[-1] == "delete-close" and steps[-2] == "arrival"
        assert steps.index("finalize") < steps.index("arrival")
        assert not {"publish", "track", "context"} & set(steps[steps.index("arrival"):])
    if arrival_at is None:
        reason = runner.case_results["go"]["close"]["reason"]
        assert reason == "Finalize flush not verified before cleanup: not yet"


def test_close_context_is_deleted_once_when_finalize_fails(runner):
    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "close")
    def post(url, **kw):
        if url.endswith("/finalize"):
            raise RuntimeError("finalize failed")
        return _ok({"contextId": "c", "ready": True, "failed": False})
    with patch("e2e_runner.requests.post", side_effect=post), patch("e2e_runner.requests.delete") as delete, \
         pytest.raises(RuntimeError, match="finalize failed"):
        runner._send_event_case("javascript", "http://wrapper", case)
    assert [c.args[0] for c in delete.call_args_list] == ["http://wrapper/context/c"]


@pytest.mark.parametrize("arrival_at", [None, 25])
def test_close_polling_stops_exactly_at_its_own_budget(runner, monkeypatch, arrival_at):
    # Everything but the polling is 25 ms POSTs, so the rest of the clock is the polling budget.
    order, elapsed = _run_close_replay(runner, monkeypatch, arrival_at)
    posts = [step for _, step in order if step != "arrival" and not step.startswith("delete")]
    assert elapsed - 0.025 * len(posts) == pytest.approx(runner.timeout)
    assert runner.case_results["javascript"]["close"]["status"] == "fail"


def test_the_plan_has_one_close_case_per_sdk(runner):
    # run_event_cases keeps a single close context open for each SDK.
    counts = {sdk: sum(bool(c.get("close")) for c in case_specs(runner.run_id, sdk))
              for sdk in runner.capability_policy["sdks"]}
    assert len(counts) == 24 and set(counts.values()) == {1}, counts


@pytest.mark.parametrize("delete_fails", [False, True])
def test_an_interrupted_run_deletes_the_open_close_context_unverified(runner, monkeypatch, delete_fails):
    reply = _http_error("500 on DELETE") if delete_fails else Mock()
    monkeypatch.setattr(runner, "_case_skip", lambda sdk, case: None)
    def send(sdk, url, case, deadline):
        if case["name"] == "batch":
            raise KeyboardInterrupt
        return "http://wrapper/context/close" if case.get("close") else None
    monkeypatch.setattr(runner, "_send_event_case", send)
    with patch.object(runner, "_verify_arrival") as arrival, patch("e2e_runner.requests.delete", return_value=reply) as delete, \
         pytest.raises(KeyboardInterrupt):
        runner.run_event_cases()
    assert [c.args[0] for c in delete.call_args_list] == ["http://wrapper/context/close"]
    assert not arrival.called
    assert runner.case_results["javascript"]["close"] == {"status": "fail", "reason": "Finalize flush not verified"}


@pytest.mark.parametrize("error", [OSError("CLI missing"), KeyboardInterrupt()])
def test_close_context_is_deleted_once_when_polling_raises(runner, monkeypatch, error):
    monkeypatch.setattr(runner, "_case_skip", lambda sdk, case: None if case.get("close") else "skipped")
    monkeypatch.setattr(runner, "_send_event_case", lambda *a: "http://wrapper/context/close")
    with patch.object(runner, "_verify_arrival", side_effect=error), patch("e2e_runner.requests.delete") as delete:
        if isinstance(error, KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                runner.run_event_cases()
        else:
            runner.run_event_cases()
    assert [c.args[0] for c in delete.call_args_list] == ["http://wrapper/context/close"]
    assert runner.case_results["javascript"]["close"]["status"] == "fail"


@pytest.mark.parametrize("arrival_at,reason", [(0, "500 on DELETE"), (None, "Finalize flush not verified")])
def test_close_cleanup_failure_is_reported_without_hiding_a_missing_flush(runner, monkeypatch, arrival_at, reason):
    _run_close_replay(runner, monkeypatch, arrival_at,
                      delete=lambda url: _http_error("500 on DELETE") if url.endswith("/close") else Mock())
    assert runner.case_results["javascript"]["close"]["status"] == "fail"
    assert reason in runner.case_results["javascript"]["close"]["reason"]
    assert runner.case_results["javascript"]["batch"]["status"] == "sent"


@pytest.mark.parametrize("counts", [(1, -1), (0.5, 0.5), (Decimal("0.5"), Decimal("0.5"))])
def test_invalid_goal_count_rows_are_unmeasurable_before_summing(runner, counts):
    metric = {"variants": [{"variant": i, "count": count} for i, count in enumerate(counts)]}
    assert measured_total(metric, "count", integral=True) is None
    assert measured_total(metric, "count") is not None  # A property sum may be signed or fractional.

    case = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "unicode")
    def query(mid, sdk, name, *rest, **kw):
        data = backend(runner, sdk, name, mid)
        if name == "unicode" and mid == runner.case_metric_ids["events"]:
            data["variants"] = [{"variant": i, "unit_count": 1 - i, "count": count} for i, count in enumerate(counts)]
        return data
    with patch.object(runner, "_query_metric", side_effect=query), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = verify(runner)
    assert result["event_cases"]["javascript"]["unicode"]["metrics"]["events"]["actual"] is None
    assert result["event_cases"]["javascript"]["unicode"]["status"] == "fail"
    assert not result["overall_pass"]


def test_valid_integral_goal_counts_and_signed_property_sums_still_verify():
    assert measured_total({"variants": [{"variant": 0, "count": Decimal("2.0")},
                                        {"variant": 1, "count": 3}]}, "count", integral=True) == 5
    assert measured_total({"variants": [{"variant": 0, "count": Decimal("-4.5")},
                                        {"variant": 1, "count": Decimal("0.1")}]}, "count") == Decimal("-4.4")


@pytest.mark.parametrize("value", ["1.000000000000000001", "1e1000000"])
def test_cli_preserves_invalid_count_as_unmeasurable(runner, value):
    payload = '[{"metric_id": 3, "variants": [{"variant": 0, "count": ' + value + '}]}]'
    with patch("e2e_runner.run_abs", return_value=(0, payload)):
        metric = runner._query_metric("3", "javascript", "batch")
    assert metric is not None
    assert measured_total(metric, "count", integral=True) is None


@pytest.mark.parametrize("key", ["eur", "true", "false"])
def test_filtered_goal_counts_reject_cancelling_rows(runner, key):
    def query(mid, sdk, name, *rest, **kw):
        data = backend(runner, sdk, name, mid)
        if mid == runner.case_metric_ids[key]:
            data["variants"][0]["count"] += 1
            data["variants"].append({"variant": 1, "count": -1})
        return data
    with patch.object(runner, "_query_metric", side_effect=query), \
         patch.object(runner, "_verify_arrival", return_value={"pass": True}):
        result = verify(runner)
    assert not result["overall_pass"]
    affected = [row["metrics"][key] for row in result["event_cases"]["javascript"].values() if key in row["metrics"]]
    assert affected and all(m["actual"] is None and not m["pass"] for m in affected)


def test_readiness_sentinel_rejects_cancelling_goal_counts(runner):
    batch = next(c for c in case_specs(runner.run_id, "javascript") if c["name"] == "batch")
    total = batch["expected"]["events"]
    with patch.object(runner, "_query_metric", return_value={"variants": [
        {"variant": 0, "count": total + 1}, {"variant": 1, "count": -1},
    ]}):
        assert not runner._sentinels_landed(float("inf"))
