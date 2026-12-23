"""Docker-free unit tests for the cross-SDK harness (orchestrator/*.py).

Run with:  python3 -m unittest discover -s tests -v
(only the standard library plus `requests`, which test_runner imports).
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "orchestrator"))

sys.path.insert(0, REPO_ROOT)
import results_aggregator  # noqa: E402
import scenario_groups  # noqa: E402
import test_runner  # noqa: E402
from test_runner import MISSING, TestOrchestrator, values_match, result_matches  # noqa: E402

SCENARIOS_PATH = os.path.join(REPO_ROOT, "test_scenarios_complete.json")


def sdk_pins(name):
    """An associative array as sdk-branches.sh defines it (sourced by bash)."""
    script = f'source sdk-branches.sh; for k in "${{!{name}[@]}}"; do printf "%s=%s\\n" "$k" "${{{name}[$k]}}"; done'
    out = subprocess.run(["bash", "-c", script], cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if line)


def pin_comment_rows(text):
    row_pattern = re.compile(r"^#   ([a-z0-9]+(?:-[a-z0-9]+)*-sdk(?:-v\d+)?)\s+([^\s@]+)(?:\s*@\s*(\S*))?")
    for line in text.splitlines():
        if match := row_pattern.match(line):
            repo, branch, sha = match.groups()
            if sha is not None and not re.fullmatch(r"[0-9a-f]{7,40}", sha):
                raise ValueError(f"{repo}: invalid revision annotation {sha!r}")
            yield repo, branch, sha


def make_policy(sdks=None):
    return {
        "capabilities": {"diagnostics": "d", "holdouts": "h"},
        "sdks": sdks
        if sdks is not None
        else {
            "alpha": {"required": ["diagnostics", "holdouts"], "unsupported": {}},
            "beta": {"required": ["diagnostics"], "unsupported": {"holdouts": "beta SDK lacks holdouts"}},
        },
    }


def make_orchestrator(sdks=None, policy=None, **kwargs):
    sdks = sdks if sdks is not None else {"alpha": "http://alpha", "beta": "http://beta"}
    return TestOrchestrator(sdks, capability_policy=policy or make_policy(), **kwargs)


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


class PublishObservationTests(unittest.TestCase):
    def test_null_and_omitted_attribute_values_compare_equal(self):
        with_null = {"hashed": True, "units": [], "attributes": [{"name": "v", "value": None, "setAt": 1}]}
        omitted = {"hashed": True, "units": [], "attributes": [{"name": "v", "setAt": 2}]}
        self.assertEqual(test_runner._publish_observation(with_null), test_runner._publish_observation(omitted))
        for value in (0, "", "<missing>", "null", False):
            other = {"hashed": True, "units": [], "attributes": [{"name": "v", "value": value, "setAt": 2}]}
            self.assertNotEqual(
                test_runner._publish_observation(with_null), test_runner._publish_observation(other), value
            )


class ValuesMatchTests(unittest.TestCase):
    def test_bool_is_not_a_number(self):
        self.assertFalse(values_match(1, True))
        self.assertFalse(values_match(True, 1))
        self.assertFalse(values_match(0, False))
        self.assertFalse(values_match([1, 0], [True, False]))
        self.assertFalse(values_match([1, 0], [True, False], unordered=True))

    def test_int_equals_float(self):
        self.assertTrue(values_match(1.0, 1))
        self.assertTrue(values_match(1, 1.0))
        self.assertTrue(values_match([1.0, 2], [2, 1], unordered=True))

    def test_null_is_not_string_or_zero(self):
        self.assertFalse(values_match("null", None))
        self.assertFalse(values_match(0, None))
        self.assertFalse(values_match(None, 0))
        self.assertFalse(values_match("", None))
        self.assertTrue(values_match(None, None))

    def test_string_is_not_number(self):
        self.assertFalse(values_match("1", 1))
        self.assertFalse(values_match(1, "1"))

    def test_missing_never_matches(self):
        self.assertFalse(values_match(MISSING, None))
        self.assertFalse(values_match(MISSING, []))
        self.assertFalse(values_match({}, {"a": None}))
        self.assertTrue(values_match({"a": None}, {"a": None}))

    def test_object_subset_semantics_preserved(self):
        actual = {"contextId": "ctx-1", "ready": True, "failed": False, "extra": 1}
        self.assertTrue(values_match(actual, {"ready": True, "failed": False}))
        self.assertFalse(values_match(actual, {"ready": False}))

    def test_type_mismatch_container_vs_scalar(self):
        self.assertFalse(values_match("abc", ["abc"]))
        self.assertFalse(values_match(["a"], "a"))
        self.assertFalse(values_match([], {}))
        self.assertFalse(values_match({}, []))
        self.assertFalse(values_match({"a": 1}, 1))

    def test_unordered_preserves_duplicates(self):
        self.assertFalse(values_match(["a", "a", "b"], ["a", "b", "b"], unordered=True))
        self.assertTrue(values_match(["b", "a", "a"], ["a", "a", "b"], unordered=True))

    def test_lists_ordered_by_default(self):
        self.assertFalse(values_match(["b", "a"], ["a", "b"]))
        self.assertTrue(values_match(["a", "b"], ["a", "b"]))

    def test_mixed_scalar_types_unordered_do_not_crash(self):
        self.assertTrue(values_match([None, "a", 1], ["a", 1, None], unordered=True))
        self.assertFalse(values_match([None, "a"], ["a", "None"], unordered=True))


class ResultMatchesTests(unittest.TestCase):
    def test_unordered_allowlist(self):
        for action in ("variableKeys", "customFieldKeys", "globalCustomFieldKeys", "experiments"):
            self.assertTrue(result_matches(action, ["b", "a"], ["a", "b"]), action)

    def test_other_actions_are_ordered(self):
        self.assertFalse(result_matches("customFieldValue", ["world", "hello"], ["hello", "world"]))
        self.assertFalse(result_matches("diagnostic", [116, 101], [101, 116]))

    def test_ordered_result_overrides_allowlist(self):
        self.assertFalse(result_matches("variableKeys", ["b", "a"], ["a", "b"], ordered=True))

    def test_variable_keys_map_values_unordered(self):
        expected = {"button.color": ["x", "y"], "banner": ["z"]}
        self.assertTrue(result_matches("variableKeysMap", {"button.color": ["y", "x"], "banner": ["z"]}, expected))
        self.assertFalse(result_matches("variableKeysMap", {"button.color": ["x"], "banner": ["z"]}, expected))
        self.assertFalse(result_matches("variableKeysMap", {"banner": ["z"]}, expected))
        self.assertFalse(result_matches("variableKeysMap", None, expected))

    def test_absent_result_does_not_match_null(self):
        self.assertFalse(result_matches("track", MISSING, None))

    def test_data_results_require_exact_key_set(self):
        self.assertFalse(result_matches("getUnits", {"session_id": "a", "extra": 1}, {"session_id": "a"}))
        self.assertFalse(result_matches("getAttributes", {"country": "US", "x": None}, {"country": "US"}))
        self.assertFalse(result_matches("customFieldValue", {"123": 1, "456": 0, "7": 2}, {"123": 1, "456": 0}))
        self.assertFalse(result_matches("customFieldValue", [{"a": 1, "b": 2}], [{"a": 1}]))
        self.assertFalse(
            result_matches("variableKeysMap", {"button.color": ["x"], "banner": ["z"]}, {"button.color": ["x"]})
        )
        self.assertTrue(result_matches("getUnits", {"session_id": "a"}, {"session_id": "a"}))

    def test_status_results_stay_partial(self):
        actual = {"contextId": "ctx-1", "ready": True, "failed": False, "finalized": False}
        for action in ("createContext", "createContextWith", "createContextFailed"):
            self.assertTrue(result_matches(action, actual, {"ready": True, "failed": False}), action)
        self.assertTrue(result_matches("readyError", {"isError": True, "message": "boom"}, {"isError": True}))


class ValidateStepTests(unittest.TestCase):
    def setUp(self):
        self.orch = make_orchestrator()

    def fields(self, failures):
        return [f.get("field", f.get("error")) for f in failures]

    def test_absent_result_fails_expected_null(self):
        failures = self.orch.validate_step(0, "track", {"events": []}, {"result": None, "events": []})
        self.assertEqual(self.fields(failures), ["result"])
        self.assertEqual(failures[0]["actual"], "<missing>")

    def test_absent_events_fails_expected_empty(self):
        failures = self.orch.validate_step(0, "track", {"result": None}, {"result": None, "events": []})
        self.assertEqual(self.fields(failures), ["events"])

    def test_unexpected_events_fail_when_step_omits_events(self):
        actual = {"result": None, "events": [{"type": "goal", "data": {}}]}
        failures = self.orch.validate_step(0, "track", actual, {"result": None})
        self.assertEqual(self.fields(failures), ["events"])
        self.assertIn("goal", failures[0]["actual"])

    def test_goal_properties_null_matches_omitted_member(self):
        actual = {"result": None, "events": [{"type": "goal", "data": {"name": "g"}}]}
        expected = {"result": None, "events": [{"type": "goal", "data": {"name": "g", "properties": None}}]}
        self.assertEqual(self.orch.validate_step(0, "track", actual, expected), [])

    def test_goal_properties_omitted_still_fails_for_non_null(self):
        actual = {"result": None, "events": [{"type": "goal", "data": {"name": "g"}}]}
        expected = {"result": None, "events": [{"type": "goal", "data": {"name": "g", "properties": {"a": 1}}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "track", actual, expected)), ["events[0].data.properties"])

    def test_null_exemption_is_limited_to_goal_properties(self):
        actual = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1}}]}
        expected = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1, "properties": None}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "treatment", actual, expected)), ["events[0].data.properties"])

    def test_no_events_ok_when_step_omits_events(self):
        self.assertEqual(self.orch.validate_step(0, "createContext", {"result": {"ready": True}, "events": []}, {"result": {"ready": True}}), [])
        self.assertEqual(self.fields(self.orch.validate_step(0, "createContext", {"result": {"ready": True}}, {"result": {"ready": True}})), ["events"])

    def test_event_count_mismatch(self):
        actual = {"result": 1, "events": [{"type": "exposure"}, {"type": "exposure"}]}
        failures = self.orch.validate_step(0, "treatment", actual, {"result": 1, "events": [{"type": "exposure"}]})
        self.assertEqual(self.fields(failures), ["events.length"])
        self.assertEqual(failures[0]["actual_types"], ["exposure", "exposure"])

    def test_event_data_subset_with_dynamic_fields(self):
        actual = {
            "result": None,
            "events": [
                {
                    "type": "publish",
                    "timestamp": 123,
                    "data": {"hashed": True, "publishedAt": 999, "units": [{"type": "session_id", "uid": "abc"}]},
                }
            ],
        }
        expected = {"result": None, "events": [{"type": "publish", "data": {"hashed": True, "units": [{"type": "session_id"}]}}]}
        self.assertEqual(self.orch.validate_step(0, "publish", actual, expected), [])

    def publish_units(self, actual_units, expected_units, unordered=True):
        actual = {"result": None, "events": [{"type": "publish", "data": {"hashed": True, "units": actual_units}}]}
        event = {"type": "publish", "data": {"hashed": True, "units": expected_units}}
        if unordered:
            event["unorderedUnits"] = True
        return self.fields(self.orch.validate_step(0, "publish", actual, {"result": None, "events": [event]}))

    def test_unordered_units_accept_any_order(self):
        a, b = {"type": "user_id", "uid": "u"}, {"type": "store_id", "uid": "s"}
        self.assertEqual(self.publish_units([b, a], [a, b]), [])
        self.assertEqual(self.publish_units([a, b], [a, b]), [])
        self.assertEqual(self.publish_units([b, a], [a, b], unordered=False), ["events[0].data.units"])

    def test_unordered_units_still_check_values_and_count(self):
        a, b = {"type": "user_id", "uid": "u"}, {"type": "store_id", "uid": "s"}
        wrong = {"type": "store_id", "uid": "x"}
        self.assertEqual(self.publish_units([wrong, a], [a, b]), ["events[0].data.units (unordered)"])
        self.assertEqual(self.publish_units([a], [a, b]), ["events[0].data.units (unordered)"])
        self.assertEqual(self.publish_units([a, a], [a, b]), ["events[0].data.units (unordered)"])
        self.assertEqual(self.publish_units([a, b, b], [a, b]), ["events[0].data.units (unordered)"])
        self.assertEqual(self.publish_units("x", [a, b]), ["events[0].data.units (unordered)"])

    def exposures(self, actual_ids, expected_ids, unordered=True):
        actual = {"result": None, "events": [{"type": "exposure", "data": {"id": i}} for i in actual_ids]}
        expected = {"result": None, "events": [{"type": "exposure", "data": {"id": i}} for i in expected_ids]}
        if unordered:
            expected["unorderedEvents"] = True
        return self.fields(self.orch.validate_step(0, "variableValue", actual, expected))

    def test_unordered_events_accept_any_order(self):
        self.assertEqual(self.exposures([2, 1, 3], [1, 2, 3]), [])
        self.assertEqual(self.exposures([2, 1], [1, 2], unordered=False),
                         ["events[0].data.id", "events[1].data.id"])
        explicit_false = {"result": None, "unorderedEvents": False,
                          "events": [{"type": "exposure", "data": {"id": i}} for i in (1, 2)]}
        actual = {"result": None, "events": [{"type": "exposure", "data": {"id": i}} for i in (2, 1)]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "variableValue", actual, explicit_false)),
                         ["events[0].data.id", "events[1].data.id"])

    def test_unordered_events_still_check_values_and_count(self):
        self.assertEqual(self.exposures([1, 4], [1, 2]), ["events[1].data.id"])
        self.assertEqual(self.exposures([1, 1], [1, 2]), ["events[1].data.id"])
        self.assertEqual(self.exposures([1], [1, 2]), ["events.length"])
        # One actual event matches at most one expected event.
        self.assertEqual(self.exposures([1, 2], [1, 1]), ["events[1].data.id"])

    def test_unordered_events_backtrack_to_a_full_match(self):
        # Expected data is a subset: {id: 1} also matches the event {id: 1, variant: 2} needs, so the
        # first pairing has to be undone for both to match.
        actual = {"result": None, "events": [{"type": "exposure", "data": {"id": 1, "variant": 2}},
                                             {"type": "exposure", "data": {"id": 1, "variant": 3}}]}
        expected = {"result": None, "unorderedEvents": True,
                    "events": [{"type": "exposure", "data": {"id": 1}},
                               {"type": "exposure", "data": {"id": 1, "variant": 2}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "variableValue", actual, expected)), [])

    def test_unordered_matching_checks_each_pair_once_when_a_specific_event_is_missing(self):
        actual = [{"type": "exposure", "data": {"id": i}} for i in range(12)]
        expected = [{"type": "exposure"} for _ in range(11)] + [
            {"type": "exposure", "data": {"id": 99}}]
        calls = []

        def matches(candidate, event, index):
            calls.append((id(candidate), index))
            # A call-count bound, not a wall-clock timeout, so a super-polynomial search fails deterministically.
            self.assertLessEqual(len(calls), len(actual) * len(expected))
            return values_match(candidate, event)

        ordered = test_runner.events_in_expected_order(actual, expected, matches)
        self.assertIs(ordered, actual, "a failed matching keeps wire order for diagnostics")
        self.assertEqual(len(calls), 144)
        self.assertEqual(len(set(calls)), 144)
        failures = self.orch.validate_step(0, "variableValue", {"result": None, "events": actual},
                                           {"result": None, "unorderedEvents": True, "events": expected})
        self.assertEqual(self.fields(failures), ["events[11].data.id"])

    def test_unordered_matching_detects_a_shared_candidate_shortage(self):
        # Every expectation has a compatible event, but the last two need the same event.
        actual = [{"type": "exposure", "data": {"id": i}} for i in range(12)]
        expected = [{"type": "exposure"} for _ in range(10)] + [
            {"type": "exposure", "data": {"id": 0}} for _ in range(2)]
        calls = 0

        def matches(candidate, event, index):
            nonlocal calls
            calls += 1
            self.assertLessEqual(calls, 144)
            return values_match(candidate, event)

        self.assertIs(test_runner.events_in_expected_order(actual, expected, matches), actual)
        self.assertEqual(calls, 144)

    def test_unordered_events_pair_by_type(self):
        actual = {"result": None, "events": [{"type": "goal", "data": {"id": 1}},
                                             {"type": "exposure", "data": {"id": 1}}]}
        expected = {"result": None, "unorderedEvents": True,
                    "events": [{"type": "exposure", "data": {"id": 1}}, {"type": "goal", "data": {"id": 1}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "variableValue", actual, expected)), [])

    def test_unordered_events_pair_by_the_positional_rules(self):
        # Java omits a goal's null properties; the pairing must allow it like the positional check.
        actual = {"result": None, "events": [{"type": "goal", "data": {"name": "b"}},
                                             {"type": "goal", "data": {"name": "a"}}]}
        expected = {"result": None, "unorderedEvents": True,
                    "events": [{"type": "goal", "data": {"name": "a", "properties": None}},
                               {"type": "goal", "data": {"name": "b", "properties": None}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "variableValue", actual, expected)), [])

    def test_unordered_events_pair_sameshapeas_by_expected_position(self):
        # sameShapeAs takes the baseline event at the expected event's position, so the pairing must too.
        baseline = {"result": None, "events": [{"type": "exposure", "data": {"id": 1}},
                                               {"type": "exposure", "data": {"id": 2, "variant": 1}}]}
        actual = {"result": None, "events": [{"type": "exposure", "data": {"id": 2, "variant": 1}},
                                             {"type": "exposure", "data": {"id": 1}}]}
        expected = {"result": None, "unorderedEvents": True,
                    "events": [{"type": "exposure", "sameShapeAs": 0, "data": {"id": 1}},
                               {"type": "exposure", "sameShapeAs": 0, "data": {"id": 2}}]}
        self.assertEqual(self.fields(self.orch.validate_step(1, "variableValue", actual, expected, [baseline])), [])

    def test_unordered_events_observation_ignores_order(self):
        expected = {"unorderedEvents": True}
        a = {"result": None, "events": [{"type": "exposure", "data": {"id": 1}}, {"type": "exposure", "data": {"id": 2}}]}
        b = {"result": None, "events": list(reversed(a["events"]))}
        self.assertEqual(test_runner.observation_for_step("variableValue", a, expected),
                         test_runner.observation_for_step("variableValue", b, expected))
        self.assertNotEqual(test_runner.observation_for_step("variableValue", a, {}),
                            test_runner.observation_for_step("variableValue", b, {}))

    def test_publish_observation_treats_an_absent_attribute_value_as_null(self):
        def publish(attribute):
            event = {"type": "publish", "data": {"hashed": True, "units": [], "attributes": [attribute]}}
            return test_runner.observation_for_step("publish", {"result": None, "events": [event]}, {})

        self.assertEqual(publish({"name": "v_null", "value": None, "setAt": 1}),
                         publish({"name": "v_null", "setAt": 2}))
        self.assertNotEqual(publish({"name": "v_null", "value": None}), publish({"name": "v_null", "value": ""}))
        self.assertNotEqual(publish({"name": "v_null"}), publish({"value": None}))

    def test_event_data_key_absent_vs_null(self):
        actual = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1}}]}
        expected = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1, "custom": None}}]}
        failures = self.orch.validate_step(0, "treatment", actual, expected)
        self.assertEqual(self.fields(failures), ["events[0].data.custom"])

    def test_event_data_bool_vs_int(self):
        actual = {"result": 1, "events": [{"type": "exposure", "data": {"assigned": 1}}]}
        expected = {"result": 1, "events": [{"type": "exposure", "data": {"assigned": True}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "treatment", actual, expected)), ["events[0].data.assigned"])

    def test_event_data_non_object(self):
        actual = {"result": 1, "events": [{"type": "exposure", "data": None}]}
        expected = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1}}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "treatment", actual, expected)), ["events[0].data"])

    def test_non_object_event(self):
        actual = {"result": 1, "events": ["exposure"]}
        expected = {"result": 1, "events": [{"type": "exposure"}]}
        self.assertEqual(self.fields(self.orch.validate_step(0, "treatment", actual, expected)), ["events[0]"])

    def test_events_not_a_list(self):
        actual = {"result": 1, "events": {"type": "exposure"}}
        failures = self.orch.validate_step(0, "treatment", actual, {"result": 1, "events": [{"type": "exposure"}]})
        self.assertEqual(self.fields(failures), ["events"])

    def test_body_not_object(self):
        failures = self.orch.validate_step(0, "treatment", [1], {"result": 1})
        self.assertIn("JSON object", failures[0]["error"])

    def test_expected_error_but_success(self):
        failures = self.orch.validate_step(0, "setUnit", {"result": None, "events": []}, {"error": "UID must not be blank"})
        self.assertEqual(self.fields(failures), ["error"])

    def test_matching_status_only_error_passes(self):
        """A step that pins only an error status passes on that status, with no message expectation."""
        import requests
        resp = requests.Response()
        resp.status_code = 400
        resp._content = b'{"error": "anything", "events": []}'
        resp.url = "http://alpha/context"
        scenario = {"name": "x", "contextData": {"experiments": []}, "steps": [
            {"action": "createContextWith", "params": {"units": {}}, "expect": {"status": 400, "events": []}}]}
        with mock.patch.object(test_runner.requests, "put", lambda *a, **k: mock.Mock()), \
                mock.patch.object(test_runner.requests, "post", lambda *a, **k: resp), \
                mock.patch.object(test_runner.requests, "delete", lambda *a, **k: None):
            result = self.orch.run_and_validate_sdk("alpha", "http://alpha", scenario)
        self.assertTrue(result["passed"], result)
        resp.status_code = 500
        with mock.patch.object(test_runner.requests, "put", lambda *a, **k: mock.Mock()), \
                mock.patch.object(test_runner.requests, "post", lambda *a, **k: resp), \
                mock.patch.object(test_runner.requests, "delete", lambda *a, **k: None):
            wrong = self.orch.run_and_validate_sdk("alpha", "http://alpha", scenario)
        self.assertEqual([f.get("field") for f in wrong["failures"]], ["status"])

    def test_expected_status_but_success(self):
        # A step that pins only an HTTP status still expects the call to fail.
        failures = self.orch.validate_step(0, "createContextWith", {"result": {"ready": True}, "events": []},
                                           {"status": 400, "events": []})
        self.assertEqual(self.fields(failures), ["status"])

    def test_numeric_float_result_equal_int(self):
        self.assertEqual(self.orch.validate_step(0, "getUnit", {"result": 99.0, "events": []}, {"result": 99, "events": []}), [])

    def test_method_values_match_backwards_compatible(self):
        self.assertTrue(self.orch.values_match(["b", "a"], ["a", "b"]))
        self.assertFalse(self.orch.values_match(["b", "a"], ["a", "b"], ordered=True))

    def test_report_is_json_serializable_with_missing(self):
        failures = self.orch.validate_step(0, "track", {}, {"result": None, "events": []})
        json.dumps(failures)


class ConstructorStateTests(unittest.TestCase):
    """run_scenario reads attributes the constructor must always set."""

    def test_verbose_flag_is_stored(self):
        self.assertTrue(make_orchestrator(verbose=True).verbose)
        self.assertFalse(make_orchestrator().verbose)

    def test_run_scenario_reaches_the_sdk_loop(self):
        orch = make_orchestrator(sdks={})
        with quiet():
            result = orch.run_scenario({"name": "x", "steps": []})
        self.assertIn("sdks", result)


class ErrorPathEventTests(unittest.TestCase):
    """An expected error must not hide events emitted by the failed call."""

    def run_error_step(self, body, expect=None):
        import requests

        resp = requests.Response()
        resp.status_code = 400
        resp._content = json.dumps(body).encode()
        resp.url = "http://alpha/context/x/treatment"
        orch = make_orchestrator(policy=make_policy({"alpha": {"required": ["diagnostics", "holdouts"], "unsupported": {}}}))
        scenario = {
            "name": "err",
            "steps": [
                {
                    "action": "treatment",
                    "params": {"experimentName": "e"},
                    "expect": expect or {"error": "not yet ready", "events": []},
                }
            ],
        }
        with mock.patch.object(test_runner.requests, "post", return_value=resp), mock.patch.object(
            test_runner.requests, "delete"
        ):
            return orch.run_and_validate_sdk("alpha", "http://alpha", scenario)

    def test_events_on_error_response_fail(self):
        result = self.run_error_step(
            {"error": "ABsmartly Context is not yet ready.", "events": [{"type": "exposure", "data": {}}]}
        )
        self.assertFalse(result["passed"])
        self.assertEqual(result["failures"][0]["field"], "events.length")

    def test_error_any_of_accepts_each_listed_wording(self):
        expect = {"errorAnyOf": ["Context finalized", "Context closed"], "events": []}
        for message in ("ABSmartly Context is closed", "ABsmartly Context is finalized."):
            result = self.run_error_step({"error": message, "events": []}, expect)
            self.assertTrue(result["passed"], (message, result))

    def test_error_any_of_rejects_unlisted_wording(self):
        expect = {"errorAnyOf": ["Context finalized", "Context closed"], "events": []}
        for message in ("ABSmartly Context is closing", "ABSmartly Context is not yet ready", "Context is not closed"):
            result = self.run_error_step({"error": message, "events": []}, expect)
            self.assertFalse(result["passed"], (message, result))
            self.assertEqual(result["failures"][0]["field"], "errorAnyOf")

    def test_error_any_of_fails_when_the_call_succeeds(self):
        import requests

        ok = requests.Response()
        ok.status_code = 200
        ok._content = json.dumps({"result": None, "events": []}).encode()
        scenario = {
            "name": "err",
            "steps": [{"action": "track", "params": {}, "expect": {"errorAnyOf": ["Context finalized", "Context closed"]}}],
        }
        orch = make_orchestrator(policy=make_policy({"alpha": {"required": ["diagnostics", "holdouts"], "unsupported": {}}}))
        with mock.patch.object(test_runner.requests, "post", return_value=ok), mock.patch.object(
            test_runner.requests, "delete"
        ):
            result = orch.run_and_validate_sdk("alpha", "http://alpha", scenario)
        self.assertFalse(result["passed"], result)
        self.assertEqual(result["failures"][0]["field"], "errorAnyOf")

    def test_post_finalize_scenarios_accept_closed_and_finalized(self):
        with open(SCENARIOS_PATH) as fh:
            data = json.load(fh)
        scenarios = data["scenarios"] if isinstance(data, dict) and "scenarios" in data else data
        wanted = [s for s in scenarios if s["name"].startswith(("147 -", "148 -", "149 -", "188 -", "189 -"))]
        self.assertEqual(len(wanted), 5)
        for scenario in wanted:
            expects = [st["expect"] for st in scenario["steps"] if "errorAnyOf" in st["expect"]]
            self.assertEqual(len(expects), 1, scenario["name"])
            self.assertEqual(expects[0]["errorAnyOf"], ["Context finalized", "Context closed"])

    def test_error_response_without_events_fails(self):
        result = self.run_error_step({"error": "ABsmartly Context is not yet ready."})
        self.assertFalse(result["passed"], result)
        self.assertEqual(result["failures"][0]["field"], "events")
        self.assertIn("<missing>", result["failures"][0]["actual"])

    def test_error_response_with_empty_events_passes(self):
        result = self.run_error_step({"error": "ABsmartly Context is not yet ready.", "events": []})
        self.assertTrue(result["passed"], result)

    def test_error_response_events_must_match_listed_events(self):
        expect = {"error": "Publish failed", "events": [{"type": "error"}]}
        ok = self.run_error_step({"error": "Publish failed", "events": [{"type": "error", "data": "x"}]}, expect)
        self.assertTrue(ok["passed"], ok)
        missing = self.run_error_step({"error": "Publish failed", "events": []}, expect)
        self.assertEqual(missing["failures"][0]["field"], "events.length")
        wrong = self.run_error_step({"error": "Publish failed", "events": [{"type": "publish"}]}, expect)
        self.assertEqual(wrong["failures"][0]["field"], "events[0].type")

    def test_non_object_error_body_fails(self):
        result = self.run_error_step(["oops"])
        self.assertFalse(result["passed"])


class ErrorMatchTests(unittest.TestCase):
    def test_existing_rules_unchanged(self):
        orch = make_orchestrator()
        self.assertTrue(orch.error_matches("Context finalized", "Context finalized"))
        self.assertTrue(orch.error_matches("ABSmartly Context is finalized.", "Context finalized"))
        self.assertTrue(orch.error_matches("Unit 'session_id' UID already set.", "Unit 'session_id' UID already set."))
        self.assertFalse(orch.error_matches("finalized", "Context finalized"))
        self.assertFalse(orch.error_matches("something else", "Context finalized"))

    def test_negation_is_significant(self):
        orch = make_orchestrator()
        self.assertFalse(orch.error_matches("context is not finalized", "Context finalized"))
        self.assertFalse(orch.error_matches("Context is finalized", "Context not finalized"))
        self.assertFalse(orch.error_matches("Context can't be finalized", "Context finalized"))
        self.assertFalse(orch.error_matches("UID must be blank", "UID must not be blank"))
        self.assertTrue(orch.error_matches("Unit 'x' UID must not be blank.", "UID must not be blank"))
        self.assertTrue(orch.error_matches("ABsmartly Context is not yet ready.", "not yet ready"))
        loose = make_orchestrator(loose_error_match=True)
        self.assertFalse(loose.error_matches("context is not finalized", "Context finalized"))


class CapabilityPolicyTests(unittest.TestCase):
    def test_checked_in_policy_is_valid(self):
        policy = test_runner.load_capability_policy()
        self.assertEqual(test_runner.validate_capability_policy(policy), [])

    def test_misuse_descriptions_keep_post_finalize_setters_separate(self):
        descriptions = test_runner.load_capability_policy()["capabilities"]
        misuse = descriptions["throwsOnMisuse"]
        self.assertIn("setUnit with a blank or already-set uid", misuse)
        self.assertIn("a mutation (track/treatment) after finalize", misuse)
        self.assertIn("a read before the context is ready", misuse)
        self.assertNotIn("attribute/setUnit", misuse)
        self.assertIn("setAttribute/setUnit called after finalize", descriptions["rejectsSettersAfterFinalize"])

    def test_checked_in_policy_covers_every_compose_sdk(self):
        policy = test_runner.load_capability_policy()
        with open(os.path.join(REPO_ROOT, "docker-compose.yml")) as src:
            services = re.findall(r"^  ([a-z0-9]+)-sdk:\s*$", src.read(), re.MULTILINE)
        self.assertTrue(services)
        self.assertEqual(sorted(set(services) - set(policy["sdks"])), [])

    def test_checked_in_policy_covers_every_scenario_requirement(self):
        policy = test_runner.load_capability_policy()
        with open(SCENARIOS_PATH) as src:
            scenarios = json.load(src)
        used = {cap for s in scenarios for cap in s.get("requires", [])}
        self.assertEqual(sorted(used - set(policy["capabilities"])), [])

    def test_holdouts_required_only_where_evidenced(self):
        policy = test_runner.load_capability_policy()
        holders = sorted(
            sdk for sdk, entry in policy["sdks"].items() if {"holdouts", "holdout_arms"} & set(entry["required"])
        )
        for sdk in holders:
            with self.subTest(sdk=sdk):
                self.assertLessEqual({"holdouts", "holdout_arms"}, set(policy["sdks"][sdk]["required"]))
        # php: php-wrapper/HoldoutSelfTest.php gates both flags on the built php-sdk's behaviour.
        self.assertEqual(holders, ["angular", "cpp", "dart", "dotnet", "elixir", "flutter", "go", "java", "java-v1", "javascript", "php", "python", "react", "ruby", "rust", "swift", "swift-v1", "vue2", "vue3"])
        ready_error_exceptions = sorted(
            sdk for sdk, entry in policy["sdks"].items() if "readyError" in entry["unsupported"]
        )
        self.assertEqual(ready_error_exceptions, [])
        semver_numeric_exceptions = sorted(
            sdk for sdk, entry in policy["sdks"].items() if "semverNumericOperands" in entry["unsupported"]
        )
        self.assertEqual(semver_numeric_exceptions, [])
        # Scenario 229: SDKs whose released 1.x refetches on refresh() of a failed context.
        refresh_exceptions = sorted(
            sdk for sdk, entry in policy["sdks"].items() if "refreshNoOpOnFailedContext" in entry["unsupported"]
        )
        self.assertEqual(refresh_exceptions, ["php", "python", "swift-v1"])

    def test_diagnostics_split_per_helper(self):
        with open(SCENARIOS_PATH) as src:
            scenarios = json.load(src)
        by_op = {}
        for s in scenarios:
            for st in s["steps"]:
                if st["action"] == "diagnostic":
                    by_op.setdefault(st["params"]["operation"], set()).update(s.get("requires", []))
        self.assertEqual(by_op["hashUnit"], {"diagnostics"})
        self.assertEqual(by_op["utf8Bytes"], {"diagnosticsUtf8"})
        self.assertEqual(set(by_op), {"hashUnit", "utf8Bytes"})

        policy = test_runner.load_capability_policy()
        expected_exceptions = {}
        helpers = {"diagnostics", "diagnosticsUtf8"}
        for sdk, entry in policy["sdks"].items():
            excepted = helpers & set(entry["unsupported"])
            self.assertEqual(excepted, expected_exceptions.get(sdk, set()), sdk)
            self.assertEqual(helpers - excepted, helpers & set(entry["required"]), sdk)
        for sdk, entry in policy["sdks"].items():
            for cap, reason in entry["unsupported"].items():
                self.assertTrue(reason.strip(), f"{sdk}.{cap} needs a reason")

    def test_removed_diagnostics_are_absent_from_policy(self):
        policy = test_runner.load_capability_policy()
        removed = {"diagnosticsBase64", "diagnosticsTypeChecks", "diagnosticsIsPromise"}
        self.assertFalse(removed & set(policy["capabilities"]))
        for sdk, entry in policy["sdks"].items():
            with self.subTest(sdk=sdk):
                self.assertFalse(removed & set(entry["required"]))
                self.assertFalse(removed & set(entry["unsupported"]))

    def test_java_requires_assignment_rules_semver_and_switchback(self):
        policy = test_runner.load_capability_policy()
        required = {"assignmentRules", "semverOperators", "switchback"}
        self.assertEqual(required & set(policy["sdks"]["java"]["required"]), required)

    def test_switchback_required_only_where_evidenced(self):
        policy = test_runner.load_capability_policy()
        holders = sorted(sdk for sdk, entry in policy["sdks"].items() if "switchback" in entry["required"])
        # cpp from cpp-sdk 1.2.0 (cpp-sdk#6), measured by the wrapper's switchback self-test.
        # java-v1 from java-sdk 1.10.2 (switchback since java-sdk#15), measured by java-v1-wrapper's self-test.
        self.assertEqual(holders, ["cpp", "dart", "dotnet", "elixir", "flutter", "go", "java", "java-v1", "javascript", "php",
                                   "python", "ruby", "rust", "swift"])
        self.assertNotIn("bucket", policy["capabilities"]["switchback"])

    def test_shared_variable_keys_required_only_where_evidenced(self):
        # The JS family requires it only at the javascript-sdk pin whose lanes were measured passing 340-368,
        # go at go-sdk v1.4.0, rust at rust-sdk v0.3.0 and cpp at cpp-sdk v1.2.0, each from the wrapper's
        # behavioural self-test, and ruby and liquid at the ruby-sdk#48 merge commit (ruby-sdk 1.5.0).
        policy = test_runner.load_capability_policy()
        holders = sorted(sdk for sdk, entry in policy["sdks"].items() if "sharedVariableKeys" in entry["required"])
        self.assertEqual(holders, ["angular", "cpp", "dart", "dart-v2", "dotnet", "elixir", "flutter", "flutter-v2", "go", "java", "java-v1", "javascript",
                                   "kotlin", "liquid", "php", "python", "react", "ruby", "rust", "swift", "vue2", "vue3"])

    def test_invalid_policies_rejected(self):
        self.assertTrue(test_runner.validate_capability_policy([]))
        bad = make_policy({"alpha": {"required": ["diagnostics"], "unsupported": {}}})
        self.assertTrue(any("neither required nor" in e for e in test_runner.validate_capability_policy(bad)))
        bad = make_policy({"alpha": {"required": ["diagnostics", "holdouts"], "unsupported": {"holdouts": "x"}}})
        self.assertTrue(any("both required and unsupported" in e for e in test_runner.validate_capability_policy(bad)))
        bad = make_policy({"alpha": {"required": ["diagnostics"], "unsupported": {"holdouts": " "}}})
        self.assertTrue(any("one-line reason" in e for e in test_runner.validate_capability_policy(bad)))
        bad = make_policy({"alpha": {"required": ["diagnostics", "holdouts", "nope"], "unsupported": {}}})
        self.assertTrue(any("not declared" in e for e in test_runner.validate_capability_policy(bad)))
        with self.assertRaises(test_runner.ConfigError):
            make_orchestrator(policy=make_policy({"alpha": {"required": [], "unsupported": {}}}))

    def test_load_policy_errors_are_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "nope.json")
            with self.assertRaisesRegex(test_runner.ConfigError, "not found"):
                test_runner.load_capability_policy(missing)
            broken = os.path.join(tmp, "broken.json")
            with open(broken, "w") as out:
                out.write("{")
            with self.assertRaisesRegex(test_runner.ConfigError, "not valid JSON"):
                test_runner.load_capability_policy(broken)


class CapabilitiesResponseTests(unittest.TestCase):
    known = {"diagnostics", "holdouts"}

    def test_valid_with_unrelated_extra_keys(self):
        payload = {"diagnostics": True, "holdouts": False, "attrsSeq": "whatever", "angularServiceAvailable": 1}
        self.assertIsNone(test_runner.validate_capabilities_response(payload, self.known))

    def test_non_object(self):
        self.assertIn("JSON object", test_runner.validate_capabilities_response([], self.known))

    def test_non_boolean_flag(self):
        self.assertIn("boolean", test_runner.validate_capabilities_response({"holdouts": "true"}, self.known))
        self.assertIn("boolean", test_runner.validate_capabilities_response({"diagnostics": 1}, self.known))

    def test_metadata_types(self):
        self.assertIsNotNone(test_runner.validate_capabilities_response({"isWrapper": "yes"}, self.known))
        self.assertIsNotNone(test_runner.validate_capabilities_response({"passThroughOperations": "peek"}, self.known))
        self.assertIsNotNone(test_runner.validate_capabilities_response({"passThroughOperations": [1]}, self.known))

    def test_fetch_marks_malformed_body_as_caps_failure(self):
        orch = make_orchestrator()
        response = mock.Mock(status_code=200)
        response.json.return_value = {"diagnostics": "yes"}
        with mock.patch.object(test_runner.requests, "get", return_value=response), quiet():
            orch.fetch_capabilities("alpha", "http://alpha")
        self.assertIn("alpha", orch.capabilities_fetch_failed)
        self.assertIn("boolean", orch.capabilities_fetch_failed["alpha"])

    def test_fetch_records_valid_body(self):
        orch = make_orchestrator()
        response = mock.Mock(status_code=200)
        response.json.return_value = {"diagnostics": True, "holdouts": True}
        with mock.patch.object(test_runner.requests, "get", return_value=response), quiet():
            orch.fetch_capabilities("alpha", "http://alpha")
        self.assertNotIn("alpha", orch.capabilities_fetch_failed)
        self.assertEqual(orch.capability_policy_violations, {})


class CapabilityGateTests(unittest.TestCase):
    holdout_scenario = {"name": "h", "requires": ["holdouts"], "steps": [{"action": "treatment", "expect": {}}]}

    def test_required_capability_false_is_violation_and_scenario_runs(self):
        orch = make_orchestrator()
        with quiet():
            orch.set_capabilities("alpha", {"diagnostics": True, "holdouts": False})
        self.assertEqual(len(orch.capability_policy_violations["alpha"]), 1)
        self.assertIn("holdouts", orch.capability_policy_violations["alpha"][0])
        self.assertIsNone(orch.capability_gate("alpha", self.holdout_scenario))

    def test_required_capability_missing_is_violation(self):
        orch = make_orchestrator()
        with quiet():
            orch.set_capabilities("alpha", {"diagnostics": True})
        self.assertIn("missing", orch.capability_policy_violations["alpha"][0])

    def test_reviewed_exception_skips_with_reason(self):
        orch = make_orchestrator()
        with quiet():
            orch.set_capabilities("beta", {"diagnostics": True, "holdouts": False})
        self.assertNotIn("beta", orch.capability_policy_violations)
        reason = orch.capability_gate("beta", self.holdout_scenario)
        self.assertIn("reviewed exception", reason)
        self.assertIn("beta SDK lacks holdouts", reason)

    def test_exception_advertised_true_runs_and_flags_policy(self):
        orch = make_orchestrator()
        with quiet():
            orch.set_capabilities("beta", {"diagnostics": True, "holdouts": True})
        self.assertIn("move it to 'required'", orch.capability_policy_violations["beta"][0])
        self.assertIsNone(orch.capability_gate("beta", self.holdout_scenario))

    def test_unknown_sdk_fails_closed(self):
        orch = make_orchestrator(sdks={"gamma": "http://gamma"})
        with quiet():
            orch.set_capabilities("gamma", {"diagnostics": True})
        self.assertIn("no entry", orch.capability_policy_violations["gamma"][0])
        self.assertIn("no capability policy entry", orch.capability_gate("gamma", self.holdout_scenario))

    def test_caps_fetch_failure_skips_gated(self):
        orch = make_orchestrator()
        orch.capabilities_fetch_failed["alpha"] = "HTTP 500"
        self.assertIn("capabilities fetch failed", orch.capability_gate("alpha", self.holdout_scenario))

    def test_ungated_scenario_runs(self):
        orch = make_orchestrator()
        self.assertIsNone(orch.capability_gate("beta", {"name": "x", "steps": []}))


class WrapperSkipTests(unittest.TestCase):
    caps = {
        "diagnostics": True,
        "holdouts": False,
        "isWrapper": True,
        "wrapsSDK": "alpha",
        "passThroughOperations": ["treatment", "holdoutThing"],
    }
    scenario = {"name": "s", "steps": [{"action": "createContext"}, {"action": "treatment"}]}

    def test_default_is_strict(self):
        orch = make_orchestrator()
        self.assertFalse(orch.allow_wrapper_skip)
        orch.capabilities["beta"] = self.caps
        self.assertEqual(orch.should_skip_wrapper_test("beta", self.scenario), (False, None))

    def test_opt_in_skips_pass_through(self):
        orch = make_orchestrator(allow_wrapper_skip=True)
        orch.capabilities["beta"] = self.caps
        skip, reason = orch.should_skip_wrapper_test("beta", self.scenario)
        self.assertTrue(skip)
        self.assertIn("Pass-through", reason)

    def test_capability_gate_checked_before_pass_through(self):
        orch = make_orchestrator(allow_wrapper_skip=True)
        orch.capabilities["beta"] = self.caps
        scenario = {"name": "s", "requires": ["holdouts"], "steps": [{"action": "treatment", "expect": {}}]}
        result = orch.run_and_validate_sdk("beta", "http://beta", scenario)
        self.assertTrue(result["skipped"])
        self.assertIn("reviewed exception", result["reason"])
        self.assertNotIn("passthrough", result)

    def test_cli_flags(self):
        parser = test_runner.build_arg_parser()
        self.assertFalse(parser.parse_args([]).wrapper_skip)
        self.assertFalse(parser.parse_args(["--no-wrapper-skip"]).wrapper_skip)
        self.assertTrue(parser.parse_args(["--wrapper-skip"]).wrapper_skip)
        with quiet(), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["--wrapper-skip", "--no-wrapper-skip"])

    def test_run_tests_sh_does_not_force_wrapper_skip(self):
        for script_name in ("run-tests.sh", "verify_sdk.sh"):
            with open(os.path.join(REPO_ROOT, script_name)) as src:
                script = src.read()
            self.assertNotIn("allow_wrapper_skip=True", script, script_name)
            self.assertNotIn("'steps' in s", script, script_name)
        with open(os.path.join(REPO_ROOT, "run-tests.sh")) as src:
            self.assertIn("orchestrator/test_runner.py", src.read())



class VerifySdkScriptTests(unittest.TestCase):
    """verify_sdk.sh's orchestrator block, run as the script runs it (docker steps left out)."""

    SCENARIOS = [
        {"name": "ungated", "steps": [{"action": "isReady", "expect": {"result": True}}]},
        {"name": "gated", "requires": ["contextFetchCompression"],
         "steps": [{"action": "isReady", "expect": {"result": True}}]},
        {"name": "gated br", "requires": ["contextFetchBrotli"],
         "steps": [{"action": "isReady", "expect": {"result": True}}]},
    ]

    def run_script(self, measurement_failed=None, scenario_result=None):
        """Exec the heredoc of verify_sdk.sh; return (exit code, stdout)."""
        with open(os.path.join(REPO_ROOT, "verify_sdk.sh")) as src:
            script = src.read()
        block = script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        policy = {
            "capabilities": {"contextFetchCompression": "measured", "contextFetchBrotli": "measured"},
            "measuredCapabilities": ["contextFetchCompression", "contextFetchBrotli"],
            "sdks": {"alpha": {"required": ["contextFetchCompression", "contextFetchBrotli"], "unsupported": {}}},
        }
        orch_cls = TestOrchestrator

        def wait_for_services(orch):
            if measurement_failed:
                orch.measurement_failed["alpha"] = dict(measurement_failed)
            orch.capabilities["alpha"] = {}
            return dict(orch.sdks), []

        def run_and_validate_sdk(orch, sdk_name, base_url, scenario):
            gate = orch.capability_gate(sdk_name, scenario)
            if gate:
                return {"passed": True, "skipped": True, "reason": gate}
            return dict(scenario_result or {"passed": True, "failures": []})

        out = io.StringIO()
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(REPO_ROOT)
            try:
                with mock.patch.object(test_runner, "load_capability_policy", return_value=policy), \
                        mock.patch.object(test_runner, "load_scenarios",
                                          return_value=(self.SCENARIOS, [], [])), \
                        mock.patch.object(orch_cls, "wait_for_services", wait_for_services), \
                        mock.patch.object(orch_cls, "run_and_validate_sdk", run_and_validate_sdk), \
                        mock.patch.object(orch_cls, "generate_report",
                                          self.report_into(tmp, orch_cls.generate_report)), \
                        mock.patch.dict(os.environ, {"SDK_URLS": "alpha=http://alpha;"}), \
                        mock.patch("builtins.open", self.redirect_open(tmp)), \
                        contextlib.redirect_stdout(out):
                    with self.assertRaises(SystemExit) as raised:
                        exec(compile(block, "verify_sdk.sh", "exec"), {"__name__": "__main__"})
            finally:
                os.chdir(cwd)
        return raised.exception.code, out.getvalue()

    @staticmethod
    def report_into(tmp, real):
        def generate_report(orch, output_file, failed_sdks=None):
            return real(orch, os.path.join(tmp, output_file), failed_sdks)
        return generate_report

    @staticmethod
    def redirect_open(tmp):
        real_open = open

        def patched(path, *args, **kwargs):
            if path == "test-results/report.json":
                path = os.path.join(tmp, path)
            return real_open(path, *args, **kwargs)
        return patched

    def status_line(self, out):
        return next(line for line in out.splitlines() if line.startswith("alpha: "))

    def test_measurement_failure_is_not_printed_as_pass(self):
        code, out = self.run_script(measurement_failed={"contextFetchCompression": "context server down"})
        self.assertEqual(code, 1)
        self.assertEqual(self.status_line(out), "alpha: 3/3 MEASURE FAIL")
        self.assertIn("  - MEASURE FAIL contextFetchCompression :: context server down", out)

    def test_brotli_measurement_failure_is_shown_like_compression(self):
        code, out = self.run_script(measurement_failed={"contextFetchBrotli": "served 'gzip' for 'br'"})
        self.assertEqual(code, 1)
        self.assertEqual(self.status_line(out), "alpha: 3/3 MEASURE FAIL")
        self.assertIn("  - MEASURE FAIL contextFetchBrotli :: served 'gzip' for 'br'", out)

    def test_both_measurement_failures_are_listed(self):
        code, out = self.run_script(measurement_failed={"contextFetchBrotli": "b", "contextFetchCompression": "c"})
        self.assertEqual(code, 1)
        self.assertIn("  - MEASURE FAIL contextFetchBrotli :: b", out)
        self.assertIn("  - MEASURE FAIL contextFetchCompression :: c", out)

    def test_clean_run_still_prints_pass(self):
        code, out = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(self.status_line(out), "alpha: 3/3 PASS")

    def test_measurement_failure_with_a_scenario_failure(self):
        failure = {"passed": False, "failures": [{"step": 0, "field": "result"}]}
        code, out = self.run_script({"contextFetchCompression": "x"}, failure)
        self.assertEqual(code, 1)
        self.assertEqual(self.status_line(out), "alpha: 1/3 FAIL + MEASURE FAIL")

    def test_harness_only_result_is_still_harness_error(self):
        harness = {"passed": False, "harness_error": "step 0 (createContext): reset", "failures": []}
        code, out = self.run_script(scenario_result=harness)
        self.assertEqual(code, 1)
        self.assertEqual(self.status_line(out), "alpha: 0/3 HARNESS ERROR")
        self.assertIn("  - HARNESS ERROR ungated :: step 0 (createContext): reset", out)

    def test_down_service_is_down(self):
        lines = results_aggregator.verify_status_lines(
            {"sdk_stats": {"alpha": {"service_failed": True, "measurement_failed": {"c": "x"}}}, "results": []},
            "alpha", 2)
        self.assertEqual(lines, ["\nalpha: DOWN"])

class ScenarioLoaderTests(unittest.TestCase):
    def test_repo_scenarios_valid(self):
        policy = test_runner.load_capability_policy()
        valid, empty, invalid = test_runner.load_scenarios(SCENARIOS_PATH, set(policy["capabilities"]))
        self.assertEqual(invalid, [])
        self.assertEqual(empty, [])
        self.assertGreater(len(valid), 200)
        self.assertTrue(any(s["name"] == test_runner.CREATE_WITH_SCENARIO for s in valid))

    def test_unknown_requires_is_invalid(self):
        scenarios = [{"name": "x", "requires": ["telepathy"], "steps": [{"action": "a", "expect": {}}]}]
        _, _, invalid = test_runner.validate_and_filter_scenarios(scenarios, {"holdouts"})
        self.assertEqual(len(invalid), 1)
        self.assertIn("telepathy", invalid[0]["reason"])

    def test_malformed_requires_is_invalid(self):
        for requires in ("holdouts", [], [1]):
            scenarios = [{"name": "x", "requires": requires, "steps": [{"action": "a", "expect": {}}]}]
            _, _, invalid = test_runner.validate_and_filter_scenarios(scenarios, {"holdouts"})
            self.assertEqual(len(invalid), 1, requires)

    def test_step_shape_errors(self):
        cases = [
            ({"name": "x", "steps": "nope"}, "steps must be an array"),
            ({"name": "x", "steps": [1]}, "not an object"),
            ({"name": "x", "steps": [{"expect": {}}]}, "missing 'action'"),
            ({"name": "x", "steps": [{"action": "a"}]}, "missing 'expect'"),
            ({"name": "x", "steps": [{"action": "a", "expect": []}]}, "'expect' must be an object"),
            ({"name": "x", "steps": [{"action": "a", "expect": {"events": {}}}]}, "'expect.events' must be an array"),
            ({"steps": [{"action": "a", "expect": {}}]}, "missing 'name'"),
        ]
        for scenario, reason in cases:
            _, _, invalid = test_runner.validate_and_filter_scenarios([scenario])
            self.assertEqual(len(invalid), 1, scenario)
            self.assertIn(reason, invalid[0]["reason"])

    def test_duplicate_names_invalid(self):
        s = {"name": "x", "steps": [{"action": "a", "expect": {}}]}
        _, _, invalid = test_runner.validate_and_filter_scenarios([s, dict(s)])
        self.assertEqual(invalid[0]["reason"], "duplicate scenario name")

    def test_empty_steps_excluded_and_params_defaulted(self):
        valid, empty, _ = test_runner.validate_and_filter_scenarios(
            [{"name": "e", "steps": []}, {"name": "v", "steps": [{"action": "a", "expect": {}}]}]
        )
        self.assertEqual([e["name"] for e in empty], ["e"])
        self.assertEqual(valid[0]["steps"][0]["params"], {})

    def test_load_errors_are_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(test_runner.ConfigError, "not found"):
                test_runner.load_scenarios(os.path.join(tmp, "x.json"))
            path = os.path.join(tmp, "bad.json")
            with open(path, "w") as out:
                out.write("[")
            with self.assertRaisesRegex(test_runner.ConfigError, "not valid JSON"):
                test_runner.load_scenarios(path)

    def test_sdk_urls_override(self):
        with mock.patch.dict(os.environ, {"SDK_URLS_OVERRIDE": "go=http://localhost:1,python=http://localhost:2/"}):
            self.assertEqual(
                test_runner.discover_sdks(), {"go": "http://localhost:1", "python": "http://localhost:2"}
            )


class HoldoutExposureContextTests(unittest.TestCase):
    CONTEXT = {"experiments": [{"id": 1, "name": "covered_session", "unitType": "session_id", "holdoutIds": [11]},
                               {"id": 2, "name": "covered_user", "unitType": "user_id", "holdoutIds": [11]},
                               {"id": 11, "name": "same_id_experiment", "unitType": "device_id"}],
               "holdouts": [{"id": 11, "name": "holdout", "unitType": "ignored_holdout_type"}]}

    def check(self, unit, expected, publish=False):
        exposure = {"id": 11, "name": "holdout", "variant": 0}
        if unit is not MISSING:
            exposure["unit"] = unit
        if publish:
            actual = [{"type": "publish", "data": {"exposures": [exposure]}}]
            want = {"events": [{"type": "publish", "data": {"exposures": [expected]}}]}
        else:
            actual, want = [{"type": "exposure", "data": exposure}], {"events": [{"type": "exposure", "data": expected}]}
        before = json.dumps(actual)
        failures = make_orchestrator().validate_events(0, "publish", actual, want, context_data=self.CONTEXT)
        self.assertEqual(json.dumps(actual), before)
        return not failures

    def test_a_holdout_exposure_takes_a_covered_experiments_type(self):
        partial = {"id": 11, "name": "holdout", "variant": 0}
        for publish in (False, True):
            for unit, ok in (("session_id", True), ("user_id", True), (None, False), ("", False),
                             ("wrong", False), ("device_id", False), ("ignored_holdout_type", False), (MISSING, False)):
                with self.subTest(publish=publish, unit=unit):
                    self.assertEqual(self.check(unit, partial, publish), ok)

    def test_an_explicit_holdout_unit_is_checked_and_never_an_absent_alias(self):
        for publish in (False, True):
            self.assertTrue(self.check("user_id", {"name": "holdout", "unit": "user_id"}, publish))
            self.assertFalse(self.check("session_id", {"name": "holdout", "unit": "user_id"}, publish))
            for unit in (None, ""):
                self.assertFalse(self.check(unit, {"name": "holdout", "unit": None}, publish))

    def test_a_holdout_exposure_unit_is_never_canonicalized_in_observations(self):
        # Consistency must keep null and "" apart for a holdout: it has a real covered type.
        def observe(unit, publish):
            exposure = {"id": 11, "name": "holdout", "unit": unit}
            event = {"type": "publish", "data": {"exposures": [exposure]}} if publish else {
                "type": "exposure", "data": exposure}
            return test_runner.observation_for_step("treatment", {"events": [event]}, {"events": [{"type": event["type"]}]},
                                                    context_data=self.CONTEXT)
        for publish in (False, True):
            self.assertNotEqual(observe(None, publish), observe("", publish))
        # Without an experiment sharing the holdout's id, the experiments lookup alone
        # would call it unknown (absent); the holdout check must still keep it strict.
        context = {key: value for key, value in self.CONTEXT.items()}
        context["experiments"] = [e for e in self.CONTEXT["experiments"] if e["id"] != 11]
        self.assertNotEqual(*(test_runner.observation_for_step(
            "treatment", {"events": [{"type": "exposure", "data": {"id": 11, "name": "holdout", "unit": unit}}]},
            {"events": [{"type": "exposure"}]}, context_data=context) for unit in (None, "")))

    def test_a_holdout_is_found_by_name_not_by_a_shared_id(self):
        # An unrelated holdout reusing experiment 1's id must not make experiment 1's
        # exposure a holdout exposure; experiment 1 keeps its own real session_id.
        context = {"experiments": [{"id": 1, "name": "experiment", "unitType": "session_id"}],
                   "holdouts": [{"id": 1, "name": "unrelated_holdout"}]}
        actual = [{"type": "exposure", "data": {"id": 1, "name": "experiment", "unit": "user_id"}}]
        self.assertTrue(make_orchestrator().validate_events(
            0, "treatment", actual, {"events": [{"type": "exposure", "data": {"id": 1}}]}, context_data=context))

    def test_holdout_ids_do_not_inherit_experiment_types(self):
        # Experiment 11 shares the holdout's id; the holdout is found by name.
        _, expected, _ = test_runner._exposure_comparison(
            {"id": 11, "name": "holdout", "unit": "device_id"}, {"id": 11, "name": "holdout"}, self.CONTEXT)
        self.assertNotEqual(expected.get("unit"), "device_id")


class AbsentExposureUnitTests(unittest.TestCase):
    def test_switchback_exposure_requires_explicit_serving_unit(self):
        identity = {"id": 1, "name": "switchback"}
        context = {"experiments": [{**identity, "randomizationType": "switchback",
                                    "unitType": "user_id", "switchbackClusters": {"store_id": "city"}}]}
        for publish in (False, True):
            for explicit in (False, True):
                for unit in ("store_id", "user_id", "", None):
                    with self.subTest(publish=publish, explicit=explicit, unit=unit):
                        expected = self.response({**identity, **({"unit": "store_id"} if explicit else {})}, publish)
                        actual = self.response({**identity, "unit": unit}, publish)
                        failures = make_orchestrator().validate_step(
                            0, "publish" if publish else "treatment", actual, expected, context_data=context)
                        self.assertEqual(not failures, explicit and unit == "store_id", failures)
                        if not explicit:
                            self.assertIn("explicit switchback serving unit", str(failures))

    def test_named_holdout_with_colliding_switchback_id_uses_holdout_units(self):
        identity = {"id": 11, "name": "holdout"}
        context = {
            "holdouts": [identity],
            "experiments": [
                {"id": 11, "name": "switchback", "randomizationType": "switchback", "unitType": "user_id"},
                {"id": 1, "name": "covered", "unitType": "session_id", "holdoutIds": [11]},
            ],
        }
        for publish in (False, True):
            expected = self.response(identity, publish)
            for unit in ("session_id", "user_id", "", None):
                with self.subTest(publish=publish, unit=unit):
                    actual = self.response({**identity, "unit": unit}, publish)
                    failures = make_orchestrator().validate_step(
                        0, "publish" if publish else "treatment", actual, expected, context_data=context)
                    self.assertEqual(not failures, unit == "session_id", failures)

    def test_only_null_and_empty_absent_exposure_types_are_equivalent(self):
        orch = make_orchestrator()
        absent = {"experiments": []}
        for expected_unit in (None, ""):
            expected = {"events": [{"type": "exposure", "data": {"name": "e", "unit": expected_unit}}]}
            for actual_unit in (None, "", "user_id", "wrong", 0, False, [], {}):
                with self.subTest(expected=expected_unit, actual=actual_unit):
                    event = {"type": "exposure", "data": {"name": "e", "unit": actual_unit}}
                    before = json.dumps(event)
                    failures = orch.validate_events(0, "treatment", [event], expected, context_data=absent)
                    self.assertEqual(not failures, actual_unit is None or actual_unit == "")
                    self.assertEqual(json.dumps(event), before)
            self.assertTrue(orch.validate_events(0, "treatment", [{"type": "exposure", "data": {"name": "e"}}],
                                                 expected, context_data=absent))
        for actual_unit in (None, "", "wrong"):
            self.assertTrue(orch.validate_events(0, "treatment",
                [{"type": "exposure", "data": {"name": "e", "unit": actual_unit}}],
                {"events": [{"type": "exposure", "data": {"name": "e", "unit": "user_id"}}]}, context_data=absent))
        self.assertFalse(values_match("", None))
        self.assertTrue(orch.validate_events(0, "track", [{"type": "goal", "data": {"unit": ""}}],
                                           {"events": [{"type": "goal", "data": {"unit": None}}]}))

    def test_consistency_normalizes_only_absent_exposure_types_without_mutation(self):
        def obs(data):
            return test_runner.observation_for_step(
                "treatment", {"events": [{"type": "exposure", "data": {"name": "e", **data}}]},
                {"events": [{"type": "exposure", "data": {"name": "e", "unit": None}}]},
                context_data={"experiments": []})
        raw = {"unit": ""}
        self.assertEqual(obs(raw), obs({"unit": None}))
        self.assertEqual(raw, {"unit": ""})
        for invalid in ({}, {"unit": "wrong"}, {"unit": "user_id"}, {"unit": False}, {"unit": 0}):
            self.assertNotEqual(obs(raw), obs(invalid))

    def test_an_explicitly_absent_expectation_alone_is_not_proof_of_absence(self):
        for context in (None, {}, {"experiments": None}, {"experiments": [None]}):
            for publish in (False, True):
                with self.subTest(context=context, publish=publish):
                    exposure = {"id": 2, "name": "b", "unit": ""}
                    expected = {"id": 2, "name": "b", "unit": None}
                    actual, want = (
                        ([{"type": "publish", "data": {"exposures": [exposure]}}],
                         {"events": [{"type": "publish", "data": {"exposures": [expected]}}]}) if publish else
                        ([{"type": "exposure", "data": exposure}], {"events": [{"type": "exposure", "data": expected}]}))
                    self.assertTrue(make_orchestrator().validate_events(
                        0, "treatment", actual, want, context_data=context))
                    observe = lambda unit: test_runner.observation_for_step(
                        "treatment", {"events": json.loads(json.dumps(actual).replace('"unit": ""', f'"unit": {json.dumps(unit)}'))},
                        want, context_data=context)
                    self.assertNotEqual(observe(""), observe(None))


    @staticmethod
    def scenario(number):
        with open(SCENARIOS_PATH) as src:
            return next(s for s in json.load(src) if s["name"].startswith(f"{number} -"))

    @staticmethod
    def response(exposure, publish=False):
        event = {"type": "publish", "data": {"exposures": [exposure]}} if publish else {
            "type": "exposure", "data": exposure}
        return {"result": None if publish else 1, "events": [event]}

    def test_scenario_138_real_type_is_not_an_absent_alias_event_or_publish(self):
        scenario = self.scenario(138)
        step = scenario["steps"][1]
        base = dict(step["expect"]["events"][0]["data"])
        for publish in (False, True):
            expected = {"events": [{"type": "publish"}]} if publish else step["expect"]
            action = "publish" if publish else step["action"]
            observations = []
            for unit in ("session_id", None, "", "wrong", MISSING):
                with self.subTest(publish=publish, unit=unit):
                    exposure = dict(base)
                    if unit is not MISSING:
                        exposure["unit"] = unit
                    actual = self.response(exposure, publish)
                    if not publish:
                        actual["result"] = "large"
                    before = json.dumps(actual)
                    failures = make_orchestrator().validate_step(
                        1, action, actual, expected, context_data=scenario["contextData"])
                    self.assertEqual(not failures, unit == "session_id", failures)
                    observations.append(test_runner.observation_for_step(
                        action, actual, expected, context_data=scenario["contextData"]))
                    self.assertEqual(json.dumps(actual), before)
            self.assertEqual(len(set(observations)), 5)

    def test_scenario_166_unknown_experiment_aliases_event_and_nested_publish(self):
        scenario = self.scenario(166)
        exposure = scenario["steps"][1]["expect"]["events"][0]["data"]
        for publish in (False, True):
            expected = {"events": [{"type": "publish", "data": {"exposures": [exposure]}}]} if publish else {
                "events": [{"type": "exposure", "data": exposure}]}
            observations = []
            for unit in (None, "", "wrong", MISSING):
                actual_exposure = dict(exposure)
                if unit is not MISSING:
                    actual_exposure["unit"] = unit
                actual = self.response(actual_exposure, publish)
                before = json.dumps(actual)
                failures = make_orchestrator().validate_step(
                    1, "publish" if publish else "treatment", actual, expected,
                    context_data=scenario["contextData"])
                self.assertEqual(not failures, unit is None or unit == "", failures)
                observations.append(test_runner.observation_for_step(
                    "publish" if publish else "treatment", actual, expected,
                    context_data=scenario["contextData"]))
                self.assertEqual(json.dumps(actual), before)
            self.assertEqual(observations[0], observations[1])
            self.assertNotEqual(observations[0], observations[2])
            self.assertNotEqual(observations[0], observations[3])

    def test_context_evidence_and_explicit_absence_only(self):
        expected = {"events": [{"type": "exposure", "data": {"name": "e"}}]}
        for context in (None, {}, {"experiments": None}, {"experiments": []},
                        {"experiments": [{"id": 1, "name": "e"}]},
                        {"experiments": [{"id": 1, "name": "e", "unitType": None}]},
                        {"experiments": [{"id": 1, "name": "e", "unitType": ""}]},
                        {"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}):
            absent = isinstance(context, dict) and isinstance(context.get("experiments"), list) and not any(
                e.get("unitType") == "session_id" for e in context["experiments"])
            obs = [test_runner.observation_for_step("treatment", self.response({"id": 1, "name": "e", "unit": unit}),
                                                   expected, context_data=context) for unit in (None, "")]
            self.assertEqual(obs[0] == obs[1], absent, context)
        # Match by either id or name; a known real type overrides even an
        # explicitly absent expectation, not merely an omitted one.
        context = {"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}
        for identity in ({"id": 1}, {"name": "e"}, {"id": 1, "name": "unknown"}):
            for unit in (None, ""):
                expected = {"events": [{"type": "exposure", "data": {**identity, "unit": None}}]}
                self.assertTrue(make_orchestrator().validate_step(
                    0, "treatment", self.response({**identity, "unit": unit}), expected, context_data=context))

    def test_unordered_and_same_shape_use_raw_baselines_and_context(self):
        context = {"experiments": [{"id": 1, "name": "real", "unitType": "session_id"}]}
        real = {"id": 1, "name": "real", "unit": "session_id"}
        unknown = {"id": 0, "name": "unknown", "unit": None}
        baseline = {"events": [{"type": "exposure", "data": real}, {"type": "exposure", "data": unknown}]}
        expected = {"unorderedEvents": True, "events": [
            {"type": "exposure", "sameShapeAs": 0, "data": {"id": 1}},
            {"type": "exposure", "sameShapeAs": 0, "data": {"name": "unknown"}}]}
        actual = {"events": [{"type": "exposure", "data": dict(unknown, unit="")}, baseline["events"][0]]}
        before = json.dumps([baseline, actual])
        references = []
        orch = make_orchestrator()
        self.assertEqual(orch.validate_step(1, "treatment", actual, expected, [baseline],
                                           context_data=context, reference_events=references), [])
        self.assertEqual(references[0]["data"], real)
        self.assertEqual(references[1]["data"]["unit"], "")
        self.assertEqual(json.dumps([baseline, actual]), before)
        actual["events"][1] = {"type": "exposure", "data": dict(real, unit="")}
        self.assertTrue(orch.validate_step(1, "treatment", actual, expected, [baseline], context_data=context))

    def run_scenario(self, scenario, bodies, status=200):
        import requests
        orch = make_orchestrator(sdks={"alpha": "http://alpha"})
        replies = []
        for index, body in enumerate(bodies):
            response = requests.Response()
            response.status_code = status[index] if isinstance(status, tuple) else status
            response._content = json.dumps(body).encode()
            replies.append(response)
        with mock.patch.object(test_runner.requests, "post", side_effect=replies), \
                mock.patch.object(test_runner.requests, "put", return_value=mock.Mock()), \
                mock.patch.object(test_runner.requests, "delete"):
            outcome = orch.run_and_validate_sdk("alpha", "http://alpha", scenario)
        return orch, outcome

    def test_runner_propagates_refresh_and_set_data_context(self):
        real = {"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}
        for action in ("refresh", "setData"):
            for initial, updated, alias in ((real, {"experiments": []}, True),
                                            ({"experiments": []}, real, False)):
                with self.subTest(action=action, alias=alias):
                    update_event = {"type": "refresh"}
                    scenario = {"name": "context update", "contextData": initial, "steps": [
                        {"action": action, "params": {"newData" if action == "refresh" else "data": updated},
                         "expect": {"result": None, "events": [update_event]}},
                        {"action": "treatment", "expect": {"events": [{"type": "exposure", "data": {"name": "e"}}]}}]}
                    observations = []
                    for unit in (None, ""):
                        orch, result = self.run_scenario(scenario, [
                            {"result": None, "events": [update_event]}, self.response({"id": 1, "name": "e", "unit": unit})])
                        self.assertEqual(result["passed"], alias, result)
                        observations.append(orch.step_observations[scenario["name"]]["alpha"][1])
                    self.assertEqual(observations[0] == observations[1], alias)

    def test_publish_keeps_the_queued_exposure_definition_after_refresh(self):
        identity = {"id": 1, "name": "e"}
        scenario = {"name": "queued exposure", "contextData": {
            "experiments": [{**identity, "unitType": "session_id"}]}, "steps": [
                {"action": "createContextWith", "params": {"units": {"session_id": "u"}}, "expect": {"events": []}},
                {"action": "treatment", "expect": {"events": [{"type": "exposure", "data": identity}]}},
                {"action": "refresh", "params": {"newData": {"experiments": []}}, "expect": {"events": []}},
                {"action": "publish", "expect": {"events": [{"type": "publish", "data": {"exposures": [identity]}}]}},
            ]}
        for unit in ("session_id", "", None):
            with self.subTest(unit=unit):
                orch, outcome = self.run_scenario(scenario, [
                    {"result": {"contextId": "c"}, "events": []},
                    self.response({**identity, "unit": "session_id"}),
                    {"result": None, "events": []},
                    self.response({**identity, "unit": unit}, publish=True),
                ])
                self.assertEqual(outcome["passed"], unit == "session_id", outcome)
                observed = json.loads(orch.step_observations[scenario["name"]]["alpha"][3][1])
                self.assertEqual(observed["events"][0]["data"]["exposures"][0]["unit"], unit)

    def test_two_publishes_consume_same_experiment_snapshots_in_wire_order(self):
        identity = {"id": 1, "name": "e"}
        real = {"experiments": [{**identity, "unitType": "session_id"}]}
        absent = {"experiments": []}
        queued = [(identity, real), (identity, absent)]
        for unordered in (False, True):
            expectations = [
                {"type": "publish", "data": {"exposures": [identity]}},
                {"type": "publish", "data": {"exposures": [identity]}},
            ]
            expected = {"events": expectations, "unorderedEvents": unordered}
            for unit in (None, "", "session_id"):
                with self.subTest(unordered=unordered, unit=unit):
                    events = [self.response({**identity, "unit": value}, publish=True)["events"][0]
                              for value in ("session_id", unit)]
                    contexts = test_runner._publish_contexts(events, list(queued), absent)
                    failures = make_orchestrator().validate_events(
                        0, "publish", events, expected, context_data=absent, publish_contexts=contexts)
                    self.assertEqual(not failures, unit != "session_id", failures)
                    observed = json.loads(test_runner.observation_for_step(
                        "publish", {"events": events}, expected, context_data=absent, publish_contexts=contexts))
                    self.assertCountEqual([event["data"]["exposures"][0]["unit"] for event in observed["events"]],
                                          ["session_id", "session_id" if unit == "session_id" else None])
                    self.assertEqual(len(queued), 2)

    def test_error_events_update_queued_exposures_before_later_publish(self):
        identity = {"id": 1, "name": "e"}
        real = {"experiments": [{**identity, "unitType": "session_id"}]}
        exposure = self.response({**identity, "unit": "session_id"})["events"][0]
        publish = {"type": "publish", "data": {"exposures": [identity]}}
        for prior_publish in (False, True):
            with self.subTest(prior_publish=prior_publish):
                scenario = {"name": "queued error", "contextData": real, "steps": []}
                replies, statuses = [], []

                def step(action, response, events, params=None, error=False):
                    expect = {"events": events, **({"error": "failed"} if error else {})}
                    scenario["steps"].append({"action": action, "params": params or {}, "expect": expect})
                    replies.append(response)
                    statuses.append(500 if error else 200)

                step("createContextWith", {"result": {"contextId": "c"}, "events": []}, [], {"units": {}})
                step("treatment", {"error": "failed", "events": [exposure]}, [exposure], error=True)
                if prior_publish:
                    step("treatment", {"error": "failed", "events": self.response(
                        {**identity, "unit": "session_id"}, publish=True)["events"]}, [publish], error=True)
                step("refresh", {"events": []}, [], {"newData": {"experiments": []}})
                step("publish", self.response({**identity, "unit": None if prior_publish else "session_id"},
                                              publish=True), [publish])
                _, outcome = self.run_scenario(scenario, replies, status=tuple(statuses))
                self.assertTrue(outcome["passed"], outcome)

                if not prior_publish:
                    # Even a failed publish must preserve the lost unit as a disagreement in the report.
                    scenario["steps"][-1]["expect"]["error"] = "failed"
                    replies[-1] = {"error": "failed", "events": self.response(
                        {**identity, "unit": ""}, publish=True)["events"]}
                    statuses[-1] = 500
                    orch, outcome = self.run_scenario(scenario, replies, status=tuple(statuses))
                    self.assertFalse(outcome["passed"], outcome)
                    self.assertTrue(any(failure.get("field") == "events[0].data.exposures[0]"
                                        for failure in outcome["failures"]), outcome)
                    observation = json.loads(orch.step_observations[scenario["name"]]["alpha"][len(replies) - 1][1])
                    self.assertEqual(observation["events"][0]["data"]["exposures"][0]["unit"], "")

    def test_published_holdout_and_experiment_with_same_id_keep_distinct_snapshots(self):
        holdout = {"id": 11, "name": "holdout"}
        experiment = {"id": 11, "name": "experiment"}
        old = {"holdouts": [holdout], "experiments": [
            {"id": 1, "name": "covered", "unitType": "session_id", "holdoutIds": [11]},
        ]}
        new = {"experiments": [{**experiment, "unitType": "user_id"}]}
        queued = [(holdout, old), (experiment, new)]
        exposures = [{**experiment, "unit": "user_id"}, {**holdout, "unit": "session_id"}]
        actual = self.response(exposures[0], publish=True)
        actual["events"][0]["data"]["exposures"] = exposures
        expected = {"events": [{"type": "publish", "data": {"exposures": [experiment, holdout]}}]}
        orch = make_orchestrator()

        def failures():
            contexts = test_runner._publish_contexts(actual["events"], list(queued), new)
            return orch.validate_step(0, "publish", actual, expected, context_data=new, publish_contexts=contexts)

        self.assertFalse(failures())
        exposures[1]["unit"] = "user_id"
        self.assertTrue(failures())

    def test_explicit_absent_nested_publish_is_scoped_and_units_stay_strict(self):
        expected = {"events": [{"type": "publish", "unorderedUnits": True, "data": {
            "units": [{"type": "session_id", "uid": "hashed-id"}],
            "exposures": [{"id": 1, "unit": None}, {"id": 2, "unit": "session_id"}]}}]}
        actual = {"events": [{"type": "publish", "data": {
            "units": [{"type": "session_id", "uid": "hashed-id"}],
            "exposures": [{"id": 1, "unit": ""}, {"id": 2, "unit": "session_id"}]}}]}
        orch = make_orchestrator()
        context = {"experiments": [{"id": 2, "name": "real", "unitType": "session_id"}]}
        self.assertEqual(orch.validate_step(0, "publish", actual, expected, context_data=context), [])
        canonical = json.loads(test_runner.observation_for_step("publish", actual, expected, context_data=context))
        self.assertIsNone(canonical["events"][0]["data"]["exposures"][0]["unit"])
        self.assertEqual(canonical["events"][0]["data"]["exposures"][1]["unit"], "session_id")
        for key, invalid in (("type", None), ("type", ""), ("type", "wrong"),
                             ("uid", None), ("uid", ""), ("uid", "wrong")):
            broken = json.loads(json.dumps(actual))
            broken["events"][0]["data"]["units"][0][key] = invalid
            self.assertTrue(orch.validate_step(0, "publish", broken, expected, context_data=context), (key, invalid))
        broken = json.loads(json.dumps(actual))
        broken["events"][0]["data"]["exposures"][1]["unit"] = ""
        self.assertTrue(orch.validate_step(0, "publish", broken, expected, context_data=context))

    def test_unordered_observation_matches_exposure_identity_not_position(self):
        expected = {"unorderedEvents": True, "events": [
            {"type": "exposure", "data": {"id": 1, "unit": None}},
            {"type": "exposure", "data": {"id": 2, "unit": "session_id"}}]}
        def response(unit):
            return {"events": [{"type": "exposure", "data": {"id": 2, "unit": "session_id"}},
                               {"type": "exposure", "data": {"id": 1, "unit": unit}}]}
        context = {"experiments": [{"id": 2, "name": "real", "unitType": "session_id"}]}
        first = test_runner.observation_for_step("treatment", response(None), expected, context_data=context)
        second = test_runner.observation_for_step("treatment", response(""), expected, context_data=context)
        self.assertEqual(first, second)
        wrong = response("")
        wrong["events"][0]["data"]["unit"] = None
        self.assertNotEqual(first, test_runner.observation_for_step("treatment", wrong, expected, context_data=context))
        self.assertTrue(make_orchestrator().validate_step(0, "treatment", wrong, expected, context_data=context))

    def test_failed_context_refresh_does_not_adopt_new_definitions(self):
        # Scenario 229: a failed context loaded nothing, and refreshing it cannot load the
        # real definition, so the experiment stays unknown (absent type, both aliases).
        real = {"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}
        scenario = {"name": "failed context", "contextData": real, "steps": [
            {"action": "createContextFailed", "params": {"units": {}}, "expect": {"events": []}},
            {"action": "refresh", "params": {"newData": real}, "expect": {"events": []}},
            {"action": "treatment", "expect": {"events": [{"type": "exposure", "data": {"name": "e"}}]}}]}
        observations = []
        for unit in (None, "", "session_id"):
            orch, result = self.run_scenario(scenario, [
                {"result": {"contextId": "c1"}, "events": []}, {"events": []},
                self.response({"name": "e", "unit": unit})])
            self.assertEqual(result["passed"], unit != "session_id", result)
            observations.append(orch.step_observations[scenario["name"]]["alpha"][2])
        self.assertEqual(observations[0], observations[1])
        self.assertNotEqual(observations[0], observations[2])

    def test_observations_use_the_matched_expected_exposure(self):
        # The SDK reports only id 5, which the context does not define, so on its own
        # the exposure looks unknown (absent type). Its matched expectation names the
        # typed experiment, so observations must keep "" and null apart.
        context = {"experiments": [{"name": "typed", "unitType": "session_id"}]}
        for publish in (False, True):
            def observe(unit):
                exposure = {"id": 5, "unit": unit}
                if publish:
                    actual = {"events": [{"type": "publish", "data": {"exposures": [exposure]}}]}
                    want = {"events": [{"type": "publish", "data": {"exposures": [{"id": 5, "name": "typed"}]}}]}
                else:
                    actual = {"events": [{"type": "exposure", "data": exposure}]}
                    want = {"events": [{"type": "exposure", "data": {"id": 5, "name": "typed"}}]}
                return test_runner.observation_for_step("treatment", actual, want, context_data=context)
            with self.subTest(publish=publish):
                self.assertNotEqual(observe(""), observe(None))

    def test_an_unidentified_expectation_is_used_only_when_it_is_the_only_one(self):
        self.assertEqual(test_runner._expected_exposure({"unit": ""}, [{"variant": 0}]), {"variant": 0})
        self.assertEqual(test_runner._expected_exposure({"unit": ""}, [{"variant": 0}, {"variant": 1}]), {})

    def test_creating_a_context_again_restores_its_definitions(self):
        # After a failed context (no definitions) a new createContextWith loads the
        # scenario's real session_id again, so "" is no longer an absent alias.
        real = {"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}
        scenario = {"name": "recreate", "contextData": real, "steps": [
            {"action": "createContextFailed", "params": {"units": {}}, "expect": {"events": []}},
            {"action": "createContextWith", "params": {"units": {"session_id": "u"}}, "expect": {"events": []}},
            {"action": "treatment", "expect": {"events": [{"type": "exposure", "data": {"name": "e"}}]}}]}
        for unit, passed in (("session_id", True), ("", False), (None, False)):
            with self.subTest(unit=unit):
                _, result = self.run_scenario(scenario, [
                    {"result": {"contextId": "c1"}, "events": []}, {"result": {"contextId": "c2"}, "events": []},
                    self.response({"name": "e", "unit": unit})])
                self.assertEqual(result["passed"], passed, result)

    def test_malformed_expectations_do_not_raise(self):
        actual = {"events": [{"type": "exposure", "data": {"name": "e", "unit": ""}},
                             {"type": "publish", "data": {"exposures": [{"name": "e", "unit": ""}]}}]}
        for expected in ({"events": [None]}, {"events": [1, None]}, {"events": None}, {"events": "x"},
                         {"events": [{"type": "exposure"}]},
                         {"events": [{"type": "publish", "data": {"exposures": None}}]},
                         {"events": [{"type": "publish", "data": None}]}, {"events": [{"type": "exposure", "data": 5}]}):
            with self.subTest(expected=expected):
                self.assertIsInstance(test_runner.observation_for_step(
                    "treatment", actual, expected, context_data={"experiments": []}), str)
                self.assertIsInstance(make_orchestrator().validate_step(
                    0, "treatment", actual, expected, context_data={"experiments": []}), list)

    def test_http_failed_update_keeps_prior_context(self):
        import requests
        real = {"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}
        for action in ("refresh", "setData"):
            for initial, updated, alias in ((real, {"experiments": []}, False),
                                            ({"experiments": []}, real, True)):
                scenario = {"name": "failed update", "contextData": initial, "steps": [
                    {"action": action, "params": {"newData" if action == "refresh" else "data": updated},
                     "expect": {"error": "Update failed", "events": []}},
                    {"action": "treatment", "expect": {"events": [{"type": "exposure"}]}}]}
                orch = make_orchestrator(sdks={"alpha": "http://alpha"})
                failed, success = requests.Response(), requests.Response()
                failed.status_code, success.status_code = 500, 200
                failed._content = json.dumps({"error": "Update failed", "events": []}).encode()
                success._content = json.dumps(self.response({"id": 1, "name": "e", "unit": ""})).encode()
                with mock.patch.object(test_runner.requests, "post", side_effect=[failed, success]):
                    outcome = orch.run_and_validate_sdk("alpha", "http://alpha", scenario)
                self.assertEqual(outcome["passed"], alias, (action, outcome))
                observed = json.loads(orch.step_observations[scenario["name"]]["alpha"][1][1])
                self.assertEqual(observed["events"][0]["data"]["unit"], None if alias else "")

    def test_runner_error_observations_use_context_and_validate_aliases(self):
        for context, alias in (({"experiments": []}, True),
                               ({"experiments": [{"id": 1, "name": "e", "unitType": "session_id"}]}, False)):
            for publish in (False, True):
                observations = []
                for unit in (None, ""):
                    actual = self.response({"id": 1, "name": "e", "unit": unit}, publish)
                    actual = {"error": "Publish failed", "events": actual["events"]}
                    scenario = {"name": "error", "contextData": context, "steps": [
                        {"action": "publish", "expect": {"error": "Publish failed", "events": [
                            {"type": "publish" if publish else "exposure"}]}}]}
                    orch, outcome = self.run_scenario(scenario, [actual], status=500)
                    self.assertEqual(outcome["passed"], alias, outcome)
                    observations.append(orch.step_observations["error"]["alpha"][0])
                self.assertEqual(observations[0] == observations[1], alias)

    def test_saved_reports_compare_new_contextual_observations(self):
        cases = ((166, (None, ""), 0), (138, (None, ""), 1),
                 (138, ("session_id", "session_id"), 0), (138, ("session_id", "wrong"), 1))
        for number, units, expected_code, publish in (
            (*case, publish) for case in cases for publish in (False, True)
        ):
            with self.subTest(number=number, units=units, publish=publish), tempfile.TemporaryDirectory() as tmp:
                paths = []
                for sdk, unit in zip(("alpha", "beta"), units):
                    scenario = self.scenario(number)
                    step = scenario["steps"][1]
                    exposure = dict(step["expect"]["events"][0]["data"], unit=unit)
                    ready = {"result": {**scenario["steps"][0]["expect"]["result"], "contextId": "c1"},
                             "events": scenario["steps"][0]["expect"]["events"]}
                    actual = {"result": step["expect"]["result"], "events": [{"type": "exposure", "data": exposure}]}
                    if publish:
                        scenario["steps"][1] = {"action": "publish", "expect": {"result": None, "events": [{"type": "publish"}]}}
                        actual = self.response(exposure, publish=True)
                    before = json.dumps([scenario, ready, actual])
                    orch, outcome = self.run_scenario(scenario, [ready, actual])
                    # Fresh observations come from the real runner, not hand-built
                    # legacy JSON strings. A saved report is already normalized.
                    orch.sdks = {sdk: "http://lane"}
                    observations = orch.step_observations[scenario["name"]].pop("alpha")
                    orch.step_observations[scenario["name"]][sdk] = observations
                    orch.record_outcome(scenario["name"], sdk, "pass" if outcome["passed"] else "fail")
                    orch.results = [{"name": scenario["name"], "sdks": {sdk: outcome}}]
                    path = os.path.join(tmp, f"{sdk}.json")
                    with quiet():
                        orch.generate_report(path)
                    paths.append(path)
                    self.assertEqual(json.dumps([scenario, ready, actual]), before)
                with quiet():
                    self.assertEqual(test_runner.compare_reports(paths), expected_code)


class ConsistencyTests(unittest.TestCase):
    def run_obs(self, orch, scenario, sdk, step, action, actual, expected):
        orch.record_outcome(scenario, sdk, "pass")
        orch.step_observations.setdefault(scenario, {}).setdefault(sdk, {})[step] = (
            action,
            test_runner.observation_for_step(action, actual, expected),
        )

    def test_volatile_fields_ignored(self):
        orch = make_orchestrator(sdks={"a": "", "b": ""})
        expected = {"result": {"ready": True}, "events": [{"type": "ready"}]}
        self.run_obs(orch, "s", "a", 0, "createContext",
                     {"result": {"contextId": "ctx-1", "ready": True}, "events": [{"type": "ready", "timestamp": 1, "data": {"experiments": [{"id": 1, "name": "e", "seedHi": 1}]}}]}, expected)
        self.run_obs(orch, "s", "b", 0, "createContext",
                     {"result": {"contextId": "ctx-2", "ready": True}, "events": [{"type": "ready", "timestamp": 2, "data": {"experiments": [{"id": 1, "name": "e"}]}}]}, expected)
        expected_pub = {"result": None, "events": [{"type": "publish"}]}
        pub_a = {"publishedAt": 1, "sdkVersion": "1.0", "hashed": True, "units": [{"type": "u", "uid": "h"}],
                 "exposures": [{"id": 1, "name": "e", "exposedAt": 3}],
                 "attributes": [{"name": "sdk_name", "value": "a", "setAt": 1}, {"name": "x", "value": 1, "setAt": 1}]}
        pub_b = {"publishedAt": 2, "sdkVersion": "2.0", "hashed": True, "units": [{"type": "u", "uid": "h"}],
                 "exposures": [{"id": 1, "name": "e", "exposedAt": 4}], "goals": [],
                 "attributes": [{"name": "x", "value": 1, "setAt": 9}, {"name": "sdk_name", "value": "b"}]}
        self.run_obs(orch, "s", "a", 1, "publish", {"result": None, "events": [{"type": "publish", "data": pub_a}]}, expected_pub)
        self.run_obs(orch, "s", "b", 1, "publish", {"result": None, "events": [{"type": "publish", "data": pub_b}]}, expected_pub)
        orch.check_cross_sdk_consistency()
        self.assertEqual(orch.consistency_report, [])
        self.assertEqual(orch.consistency_comparisons, 3)

    def test_payload_drift_detected(self):
        def obs(action, data, etype):
            return test_runner.observation_for_step(action, {"result": None, "events": [{"type": etype, "data": data}]}, {})

        base_pub = {"hashed": True, "units": [{"type": "u", "uid": "h"}], "goals": [{"name": "g", "properties": {"a": 1}}]}
        self.assertNotEqual(obs("publish", base_pub, "publish"), obs("publish", dict(base_pub, units=[{"type": "u", "uid": "H"}]), "publish"))
        self.assertNotEqual(obs("publish", base_pub, "publish"), obs("publish", dict(base_pub, goals=[{"name": "g", "properties": None}]), "publish"))
        self.assertNotEqual(obs("publish", base_pub, "publish"), obs("publish", dict(base_pub, attributes=[{"name": "x", "value": 1}]), "publish"))
        # A null attribute value equals an omitted one (Jackson NON_NULL drops it); other values still differ.
        null_attr = dict(base_pub, attributes=[{"name": "x", "value": None}])
        self.assertEqual(obs("publish", null_attr, "publish"), obs("publish", dict(base_pub, attributes=[{"name": "x"}]), "publish"))
        self.assertNotEqual(obs("publish", null_attr, "publish"), obs("publish", dict(base_pub, attributes=[{"name": "x", "value": ""}]), "publish"))
        # A null attribute value and an omitted one are the same (scenario 411: PHP/JS keep null, Java omits it); a
        # null and a present value are not.
        self.assertEqual(obs("publish", dict(base_pub, attributes=[{"name": "v", "value": None, "setAt": 1}]), "publish"),
                         obs("publish", dict(base_pub, attributes=[{"name": "v", "setAt": 2}]), "publish"))
        self.assertNotEqual(obs("publish", dict(base_pub, attributes=[{"name": "v", "value": None}]), "publish"),
                            obs("publish", dict(base_pub, attributes=[{"name": "v", "value": 0}]), "publish"))
        # A null attribute value published explicitly or omitted is the same record; other values differ.
        null_explicit = dict(base_pub, attributes=[{"name": "x", "value": None, "setAt": 1}])
        null_omitted = dict(base_pub, attributes=[{"name": "x", "setAt": 2}])
        self.assertEqual(obs("publish", null_explicit, "publish"), obs("publish", null_omitted, "publish"))
        self.assertNotEqual(obs("publish", null_omitted, "publish"), obs("publish", dict(base_pub, attributes=[{"name": "x", "value": ""}]), "publish"))
        self.assertNotEqual(obs("publish", null_omitted, "publish"), obs("publish", dict(base_pub, attributes=[{"name": "y"}]), "publish"))
        self.assertNotEqual(obs("publish", null_omitted, "publish"), obs("publish", base_pub, "publish"))
        ready = {"experiments": [{"id": 1, "name": "e"}]}
        self.assertNotEqual(obs("refresh", ready, "refresh"), obs("refresh", {"experiments": []}, "refresh"))
        self.assertNotEqual(obs("createContext", ready, "ready"), obs("createContext", {"experiments": [{"id": 2, "name": "e"}]}, "ready"))

    def test_publish_attribute_null_value_matches_an_omitted_value(self):
        # Java's Attribute is @JsonInclude(NON_NULL), so it omits a null value
        # that JS and Dart send; the two are the same observation. A real
        # value still differs from null.
        def obs(attribute):
            data = {"hashed": True, "units": [], "attributes": [attribute]}
            return test_runner.observation_for_step("publish", {"result": None, "events": [{"type": "publish", "data": data}]}, {})

        self.assertEqual(obs({"name": "x", "value": None}), obs({"name": "x"}))
        self.assertNotEqual(obs({"name": "x", "value": None}), obs({"name": "x", "value": 0}))

    def test_error_response_events_observed(self):
        orch = make_orchestrator(sdks={"a": "", "b": "", "c": ""})
        import requests

        def resp(body):
            r = requests.Response()
            r.status_code = 500
            r._content = json.dumps(body).encode()
            return r

        scenario = {"name": "s", "steps": [{"action": "publish", "params": {}, "expect": {"error": "Publish failed", "events": [{"type": "error"}]}}]}
        for sdk, events in (("a", [{"type": "error"}]), ("b", [{"type": "error"}]), ("c", [{"type": "publish"}])):
            with mock.patch.object(test_runner.requests, "post", return_value=resp({"error": "Publish failed", "events": events})), mock.patch.object(test_runner.requests, "delete"):
                outcome = orch.run_and_validate_sdk(sdk, "http://x", scenario)
            orch.record_outcome("s", sdk, "pass" if outcome["passed"] else "fail")
        orch.check_cross_sdk_consistency()
        self.assertIn("s [step 0 publish]", orch.consistency_failures.get("c", []))

    def test_compare_reports_across_lanes(self):
        def lane(sdk, variant):
            orch = make_orchestrator(sdks={sdk: ""})
            self.run_obs(orch, "s", sdk, 0, "treatment", {"result": variant, "events": []}, {"result": 1})
            path = os.path.join(self.tmp, f"{sdk}.json")
            with quiet():
                orch.generate_report(path)
            return path

        self.tmp = tempfile.mkdtemp()
        paths = [lane("a", 1), lane("b", 1), lane("c", 0)]
        with quiet():
            self.assertEqual(test_runner.compare_reports(paths[:2]), 0)
            self.assertEqual(test_runner.compare_reports(paths, os.path.join(self.tmp, "out.json")), 1)
            self.assertEqual(test_runner.compare_reports(paths[:1]), 1)
            self.assertEqual(test_runner.compare_reports([paths[0], paths[0]]), 1)
        with open(os.path.join(self.tmp, "out.json")) as src:
            self.assertEqual(json.load(src)["consistency_failures"], {"c": ["s [step 0 treatment]"]})

    def test_compare_reports_requires_expected_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for sdk in ("javascript", "python", "go"):
                orch = make_orchestrator(sdks={sdk: ""})
                self.run_obs(orch, "s", sdk, 0, "treatment", {"result": 1, "events": []}, {"result": 1})
                path = os.path.join(tmp, f"{sdk}.json")
                with quiet():
                    orch.generate_report(path)
                paths.append(path)
            expected = ["javascript", "python", "go"]
            with quiet():
                self.assertEqual(test_runner.compare_reports(paths, expected_sdks=expected), 0)
            with quiet() as out:
                self.assertEqual(test_runner.compare_reports(paths[:2], expected_sdks=expected), 1)
            self.assertIn("missing SDKs ['go']", out.getvalue())
            with quiet() as out:
                self.assertEqual(test_runner.compare_reports(paths, expected_sdks=expected[:2]), 1)
            self.assertIn("unexpected SDKs ['go']", out.getvalue())
            with quiet():
                self.assertEqual(test_runner.compare_reports(paths, expected_sdks=[]), 1)

    def test_expected_sdks_cli(self):
        args = test_runner.build_arg_parser().parse_args([
            "--expected-sdks", "javascript, python,go", "--compare-reports", "a.json", "b.json"
        ])
        self.assertEqual(args.expected_sdks, ["javascript", "python", "go"])
        with mock.patch.object(test_runner, "compare_reports", return_value=1) as compare:
            with self.assertRaises(SystemExit) as exc:
                test_runner.main([
                    "--expected-sdks", "javascript,python,go", "--report", "out.json",
                    "--compare-reports", "a.json", "b.json"
                ])
        self.assertEqual(exc.exception.code, 1)
        compare.assert_called_once_with(["a.json", "b.json"], "out.json", ["javascript", "python", "go"])

    def test_hyphenated_lanes_map_to_an_agent_language(self):
        """A lane named <lang>-<suffix> (e.g. swift-v1) sends X-Agent absmartly-<lang>-sdk/..., so the
        X-Agent scenarios need SDK_AGENT_LANGUAGE to map it, or they fail with `{lang}` = the lane."""
        with open(os.path.join(REPO_ROOT, ".github", "workflows", "cross-sdk.yml")) as src:
            matrix = json.loads(re.search(r"matrix='(.*?)'", src.read(), re.DOTALL).group(1))
        for lane in matrix["include"]:
            if "-" in lane["sdk"]:
                with self.subTest(lane=lane["sdk"]):
                    self.assertEqual(test_runner.SDK_AGENT_LANGUAGE[lane["sdk"]],
                                     ("dart" if lane["sdk"] == "flutter-v2" else lane["sdk"].split("-", 1)[0]))

    def test_lane_checkouts_have_pins_and_repo_sources(self):
        """Every lane repo has a pin, and checkout dirs that are not repo names (java-sdk-v1, swift-sdk-v1) are in
        SDK_REPO_SOURCES. SdkCheckoutTests checks what CI and setup-sdks.sh then fetch."""
        with open(os.path.join(REPO_ROOT, ".github", "workflows", "cross-sdk.yml")) as src:
            workflow = src.read()
        matrix = json.loads(re.search(r"matrix='(.*?)'", workflow, re.DOTALL).group(1))
        pins = sdk_pins("SDK_BRANCHES")
        for lane in matrix["include"]:
            for repo in lane["repos"].split():
                with self.subTest(repo=repo):
                    self.assertIn(repo, pins)
        self.assertEqual(sdk_pins("SDK_REPO_SOURCES"),
                         {"java-sdk-v1": "java-sdk", "swift-sdk-v1": "swift-sdk", "flutter-sdk-v2": "flutter-sdk"})


    def test_swift_v1_lane_is_pinned_to_an_immutable_1x_ref(self):
        """swift-sdk main is 2.x, so the 1.x lane must never track main:
        it is pinned to a full commit SHA (SDK_REVISIONS), a v1.* tag, or a release/1.* branch."""
        revision = sdk_pins("SDK_REVISIONS").get("swift-sdk-v1")
        branch = sdk_pins("SDK_BRANCHES").get("swift-sdk-v1")
        self.assertIsNotNone(branch, "swift-sdk-v1 has no pin, so CI would fall back to main")
        if revision is not None:
            self.assertRegex(revision, r"^[0-9a-f]{40}$")
        else:
            self.assertRegex(branch, r"^(?:v1\.[0-9.]+|release/1\.[0-9x.]*)$")

    def test_workflow_compares_every_lane(self):
        with open(os.path.join(REPO_ROOT, ".github", "workflows", "cross-sdk.yml")) as src:
            text = src.read()
        self.assertIn("--compare-reports", text)
        self.assertIn("pattern: report-*", text)
        self.assertIn('matrix: ${{ fromJSON(needs.harness.outputs.matrix) }}', text)
        self.assertIn("EXPECTED_SDKS: ${{ join(fromJSON(needs.harness.outputs.matrix).include.*.sdk, ',') }}", text)
        self.assertIn('--expected-sdks "$EXPECTED_SDKS"', text)
        self.assertIn("needs: [harness, cross-sdk]", text)
        matrix = json.loads(re.search(r"matrix='(.*?)'", text, re.DOTALL).group(1))
        self.assertEqual(len(matrix["include"]), 24)
        self.assertEqual(len({lane["sdk"] for lane in matrix["include"]}), 24)

    def test_data_results_compared_whole(self):
        a = test_runner.observation_for_step("getUnits", {"result": {"u": 1}, "events": []}, {"result": {"u": 1}})
        b = test_runner.observation_for_step("getUnits", {"result": {"u": 1, "v": 2}, "events": []}, {"result": {"u": 1}})
        self.assertNotEqual(a, b)

    def test_unasserted_exposure_drift_detected(self):
        orch = make_orchestrator(sdks={"a": "", "b": "", "c": ""})
        expected = {"result": 1, "events": [{"type": "exposure"}]}
        good = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1, "name": "e", "variant": 1, "assigned": True, "exposedAt": 5}}]}
        drift = {"result": 1, "events": [{"type": "exposure", "data": {"id": 1, "name": "e", "variant": 1, "assigned": False}}]}
        self.run_obs(orch, "s", "a", 0, "treatment", good, expected)
        self.run_obs(orch, "s", "b", 0, "treatment", json.loads(json.dumps(good)), expected)
        self.run_obs(orch, "s", "c", 0, "treatment", drift, expected)
        orch.check_cross_sdk_consistency()
        self.assertEqual(orch.consistency_failures, {"c": ["s [step 0 treatment]"]})

    def test_unordered_and_numeric_normalization(self):
        orch = make_orchestrator(sdks={"a": "", "b": ""})
        exp = {"result": ["x", "y"], "events": []}
        self.run_obs(orch, "s", "a", 0, "variableKeys", {"result": ["y", "x"], "events": []}, exp)
        self.run_obs(orch, "s", "b", 0, "variableKeys", {"result": ["x", "y"], "events": []}, exp)
        exp2 = {"result": 99, "events": []}
        self.run_obs(orch, "s", "a", 1, "getUnit", {"result": 99.0, "events": []}, exp2)
        self.run_obs(orch, "s", "b", 1, "getUnit", {"result": 99, "events": []}, exp2)
        orch.check_cross_sdk_consistency()
        self.assertEqual(orch.consistency_report, [])

    def test_bool_vs_int_observation_differs(self):
        a = test_runner.observation_for_step("customFieldValue", {"result": True, "events": []}, {"result": True})
        b = test_runner.observation_for_step("customFieldValue", {"result": 1, "events": []}, {"result": True})
        self.assertNotEqual(a, b)

    def test_outcome_disagreement_and_tie(self):
        orch = make_orchestrator(sdks={"a": "", "b": ""})
        orch.record_outcome("s", "a", "pass")
        orch.record_outcome("s", "b", "fail")
        orch.check_cross_sdk_consistency()
        self.assertEqual(sorted(orch.consistency_failures), ["a", "b"])
        self.assertIsNone(orch.consistency_report[0]["majority"])

    def test_zero_comparisons_fails_run(self):
        orch = make_orchestrator()
        orch.results = [{"name": "s", "sdks": {"alpha": {"passed": True, "failures": []}, "beta": {"passed": True, "skipped": True, "reason": "r"}}}]
        orch.record_outcome("s", "alpha", "pass")
        orch.record_outcome("s", "beta", "skip")
        with tempfile.TemporaryDirectory() as tmp, quiet() as out:
            code = orch.generate_report(os.path.join(tmp, "report.json"))
            with open(os.path.join(tmp, "report.json")) as src:
                report = json.load(src)
        self.assertEqual(code, 1)
        self.assertTrue(report["sdk_stats"]["alpha"]["consistency_unchecked"])
        self.assertEqual(report["consistency_comparisons"], 0)
        self.assertNotIn("all SDKs agree", out.getvalue())
        self.assertIn("NOT CHECKED", out.getvalue())

    def test_single_sdk_not_unchecked(self):
        orch = make_orchestrator(sdks={"alpha": ""})
        orch.results = [{"name": "s", "sdks": {"alpha": {"passed": True, "failures": []}}}]
        with tempfile.TemporaryDirectory() as tmp, quiet():
            code = orch.generate_report(os.path.join(tmp, "r", "report.json"))
        self.assertEqual(code, 0)


class ReportFlagTests(unittest.TestCase):
    def report_for(self, orch):
        with tempfile.TemporaryDirectory() as tmp, quiet():
            path = os.path.join(tmp, "report.json")
            code = orch.generate_report(path)
            with open(path) as src:
                return code, json.load(src)

    def test_policy_violation_fails_run(self):
        orch = make_orchestrator(sdks={"alpha": ""})
        orch.results = [{"name": "s", "sdks": {"alpha": {"passed": True, "failures": []}}}]
        orch.capability_policy_violations["alpha"] = ["required capability 'holdouts' is not advertised"]
        code, report = self.report_for(orch)
        self.assertEqual(code, 1)
        self.assertEqual(len(report["sdk_stats"]["alpha"]["capability_policy_violations"]), 1)
        self.assertFalse(report["wrapper_skip_enabled"])

    def test_clean_run_passes(self):
        orch = make_orchestrator(sdks={"alpha": ""})
        orch.results = [{"name": "s", "sdks": {"alpha": {"passed": True, "failures": []}}}]
        code, report = self.report_for(orch)
        self.assertEqual(code, 0)
        self.assertEqual(report["sdk_stats"]["alpha"]["capability_policy_violations"], [])


class AggregatorTests(unittest.TestCase):
    def load(self, stats):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.json")
            with open(path, "w") as out:
                json.dump({"sdk_stats": {"x": stats}}, out)
            return results_aggregator.load_cross_sdk_report(path)["x"]

    base = {"passed": 10, "failed": 0, "errors": 0, "skipped": 0, "tested": 10}

    def assert_forced(self, flag, value, status):
        row = self.load(dict(self.base, **{flag: value}))
        self.assertEqual(row["forced_status"], status)
        with quiet():
            any_failure = results_aggregator.print_results_table({}, {"x": row}, ["x"], False, True)
        self.assertTrue(any_failure, flag)

    def test_capability_policy_violation_flag(self):
        self.assert_forced("capability_policy_violations", ["v"], "CAPS POLICY")

    def test_measurement_failed_flag(self):
        stats = {"measurement_failed": {"contextFetchCompression": "context server down"}, "passed": 10, "failed": 0}
        self.assertEqual(results_aggregator.run_level_status(stats), "MEASURE FAIL")
        self.assert_forced("measurement_failed", {"contextFetchCompression": "x"}, "MEASURE FAIL")
        self.assert_forced("measurement_failed", {"contextFetchBrotli": "x"}, "MEASURE FAIL")

    def test_consistency_unchecked_flag(self):
        self.assert_forced("consistency_unchecked", True, "UNCHECKED")

    def test_harness_error_does_not_hide_sdk_failures(self):
        row = self.load(dict(self.base, passed=8, failed=1, tested=9, harness_errors=1))
        self.assertEqual(row["forced_status"], "HARNESS ERROR")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertTrue(results_aggregator.print_results_table({}, {"x": row}, ["x"], False, True))
        self.assertIn("8/9 FAIL + HARNESS ERROR", re.sub(r"\x1b\[[0-9;]*m", "", out.getvalue()))

    def test_harness_error_flag_is_distinct_from_sdk_failure(self):
        row = self.load(dict(self.base, passed=9, tested=9, harness_errors=1))
        self.assertEqual(row["forced_status"], "HARNESS ERROR")
        self.assertEqual(row["failed"], 0)
        self.assert_forced("harness_errors", 1, "HARNESS ERROR")

    def test_existing_flags(self):
        self.assert_forced("service_failed", True, "DOWN")
        self.assert_forced("capabilities_failed", True, "CAPS FAIL")
        self.assert_forced("no_tests_run", True, "NO TESTS RUN")
        self.assert_forced("consistency_failed", ["s"], "INCONSISTENT")

    def test_clean_row_passes(self):
        row = self.load(dict(self.base, capability_policy_violations=[], consistency_unchecked=False))
        self.assertIsNone(row["forced_status"])
        with quiet():
            self.assertFalse(results_aggregator.print_results_table({}, {"x": row}, ["x"], False, True))

    def test_no_typescript_parser(self):
        self.assertNotIn("typescript", results_aggregator.UNIT_TEST_PARSERS)


# Records, per directory, the origin and what FETCH_HEAD and HEAD hold, as "<url> <ref>"; no network. It knows only the
# exact calls the scripts make, so a changed option fails too. GIT_FAILS is a pattern of "<directory> <arguments>"
# calls to fail.
GIT_STUB = r"""#!/bin/bash
dir=.
if [ "$1" = -C ]; then dir=$2; shift 2; fi
if [[ -n "$GIT_FAILS" && "$dir $*" =~ $GIT_FAILS ]]; then exit 1; fi
state="$dir/.git"
clone() { mkdir -p "$3/.git" && touch "$3/.git/config" && echo "$2" > "$3/.git/origin" && echo "$2 $1" > "$3/.git/HEAD"; }
fetch() {
  local url=$1
  if [ "$url" = origin ]; then url=$(cat "$state/origin") || exit 1; fi
  echo "$url $2" > "$state/FETCH_HEAD"
}
case "$#:$*" in
  "3:init -q "*) mkdir -p "$3/.git"; touch "$3/.git/config" ;;
  "7:clone -b "*" --depth 1 "*) clone "$3" "$6" "$7" ;;
  "8:clone -q --depth 1 --branch "*) clone "$6" "$7" "$8" ;;
  "3:--git-dir=.git rev-parse --git-common-dir") echo .git ;;
  "3:remote get-url origin"|"4:config --local --get remote.origin.url") cat "$state/origin" ;;
  "4:config --local remote.origin.url "*) echo "$4" > "$state/origin" ;;
  "2:rev-parse --local-env-vars") ;;
  "4:remote add origin "*) echo "$4" > "$state/origin" ;;
  "6:fetch -q --depth 1 "*) fetch "$5" "$6" ;;
  "6:fetch origin "*" --depth 1 --update-shallow"|"3:fetch origin "*) fetch origin "$3" ;;
  "3:checkout -q FETCH_HEAD") cp "$state/FETCH_HEAD" "$state/HEAD" ;;
  "4:checkout -q "*" --") echo "local branch $3" > "$state/HEAD" ;;
  "4:reset -q --hard FETCH_HEAD") read -r head < "$state/HEAD"; read -r url ref < "$state/FETCH_HEAD"
    # A reset moves the local branch that is checked out, which must be the one of the fetched ref.
    if [[ "$head" == "local branch "* && "$head" != "local branch $ref" ]]; then echo "$head moved to $url $ref"
    else echo "$url $ref"; fi > "$state/HEAD" ;;
  "4:diff --quiet HEAD --") ;;
  *) echo "$dir $*" >> "$GIT_UNEXPECTED"; exit 1 ;;
esac
"""


class SdkCheckoutTests(unittest.TestCase):
    """What setup-sdks.sh and CI's checkout_sdk leave checked out: the repository and the ref, for every SDK input."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.unexpected = os.path.join(self.root, "unexpected")
        for name in ("bin", "cross-sdk-tests"):
            os.mkdir(os.path.join(self.root, name))
        for name in ("setup-sdks.sh", "sdk-branches.sh", "sdk-checkout.sh"):
            shutil.copy(os.path.join(REPO_ROOT, name), os.path.join(self.root, "cross-sdk-tests"))
        stub = os.path.join(self.root, "bin", "git")
        with open(stub, "w") as out:
            out.write(GIT_STUB)
        os.chmod(stub, 0o755)
        self.branches, self.revisions = sdk_pins("SDK_BRANCHES"), sdk_pins("SDK_REVISIONS")
        self.assertGreater(len(self.branches), 20)

    def bash(self, *arguments, fails="", **env):
        done = subprocess.run(
            ["bash", *arguments], cwd=self.root, capture_output=True, text=True,
            env={"PATH": os.path.join(self.root, "bin") + os.pathsep + os.environ["PATH"], "GIT_FAILS": fails,
                 "GIT_UNEXPECTED": self.unexpected, "LC_ALL": "C.UTF-8", **env})
        self.assertFalse(os.path.exists(self.unexpected), "the stub does not model a git call the script makes")
        return done

    def setup_sdks(self, *arguments, fails="", **env):
        return self.bash("cross-sdk-tests/setup-sdks.sh", *arguments, fails=fails, **env)

    def remove_checkouts(self):
        for repo in self.checked_out():
            shutil.rmtree(os.path.join(self.root, repo))

    def checked_out(self):
        heads = {}
        for repo in os.listdir(self.root):
            head = os.path.join(self.root, repo, ".git", "HEAD")
            if os.path.exists(head):
                with open(head) as src:
                    heads[repo] = src.read().strip()
        return heads

    def assert_checked_out(self, done, expected):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.checked_out(), expected)

    def expected(self, branch=None):
        repositories = {"flutter-sdk-v2": "flutter-sdk", "java-sdk-v1": "java-sdk", "swift-sdk-v1": "swift-sdk"}
        return {repo: f"https://github.com/absmartly/{repositories.get(repo, repo)}.git "
                      f"{branch or self.revisions.get(repo) or self.branches[repo]}" for repo in self.branches}

    def test_setup_checks_out_every_pin_from_its_repository(self):
        self.assert_checked_out(self.setup_sdks(), self.expected())
        self.assertEqual(os.readlink(os.path.join(self.root, "dart-sdk")), "flutter-sdk/packages/dart_sdk")

    def test_setup_moves_existing_checkouts_to_a_branch_and_back_to_their_pins(self):
        for arguments, branch in (((), None), (("-b", "topic"), "topic"), (("-b", "topic"), "topic"), ((), None)):
            with self.subTest(arguments=arguments):
                self.assert_checked_out(self.setup_sdks(*arguments), self.expected(branch))

    def test_setup_clones_every_repository_at_an_override_branch(self):
        for arguments, env in ((("-b", "topic"), {}), (("--branch", "topic"), {}), ((), {"BRANCH": "topic"}),
                               (("-b", "topic"), {"BRANCH": "other"})):
            with self.subTest(arguments=arguments, env=env):
                self.remove_checkouts()
                self.assert_checked_out(self.setup_sdks(*arguments, **env), self.expected("topic"))

    def test_setup_falls_back_to_a_full_fetch_and_to_the_fetched_ref(self):
        for fails in (" --update-shallow$", "checkout -q topic --$"):
            with self.subTest(fails=fails):
                self.remove_checkouts()
                self.setup_sdks()
                self.assert_checked_out(self.setup_sdks("-b", "topic", fails=fails), self.expected("topic"))

    def git(self, *arguments):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments],
                              cwd=self.root, env={"PATH": os.environ["PATH"]}, capture_output=True, text=True,
                              check=True).stdout.strip()

    def use_real_git(self):
        """x-sdk is the only input, with branches main and tests, and a tracked directory tests. Its URL, with or
        without the dummy credential, is a local repository."""
        os.remove(os.path.join(self.root, "bin", "git"))
        origin = os.path.join(self.root, "origin", "absmartly", "x-sdk.git")
        self.git("init", "-q", "-b", "main", origin)
        os.mkdir(os.path.join(origin, "tests"))
        for branch in ("main", "tests"):
            with open(os.path.join(origin, "tests", "file"), "w") as out:
                out.write(branch)
            self.git("-C", origin, "checkout", "-q", "-B", branch)
            self.git("-C", origin, "add", ".")
            self.git("-C", origin, "commit", "-q", "-m", branch)
        with open(os.path.join(self.root, ".gitconfig"), "w") as out:
            out.write(f'[url "file://{self.root}/origin/"]\n')
            out.writelines(f"insteadOf = {url}github.com/\n" for url in ("https://", self.CREDENTIAL_PREFIX))
        return origin

    def pin(self, revision=""):
        with open(os.path.join(self.root, "cross-sdk-tests", "sdk-branches.sh"), "w") as out:
            out.write("declare -A SDK_BRANCHES=([x-sdk]=main) SDK_REPO_SOURCES=()\n"
                      f"declare -A SDK_REVISIONS=({revision and f'[x-sdk]={revision}'})\n")

    def test_setup_checks_out_a_branch_named_like_a_tracked_path(self):
        """Checkout must not act on the path, nor reset move another branch."""
        origin = self.use_real_git()
        self.pin()
        for arguments, branch in (((), "main"), (("-b", "tests"), "tests")):
            done = self.setup_sdks(*arguments, HOME=self.root)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(self.git("-C", "x-sdk", "rev-parse", "HEAD"), self.git("-C", origin, "rev-parse", branch))
        self.assertEqual(self.git("-C", "x-sdk", "rev-parse", "main"), self.git("-C", origin, "rev-parse", "main"))

    CREDENTIAL_PREFIX = "https://dummy-user:dummy-secret@"

    def test_no_credential_stays_in_a_checkout(self):
        """The wrapper images are built from the checkouts. SDK_CLONE_PREFIX is how a credential used to get there."""
        origin = self.use_real_git()
        env = {"HOME": self.root, "SDK_CLONE_PREFIX": self.CREDENTIAL_PREFIX}
        ci = "source cross-sdk-tests/sdk-branches.sh; source cross-sdk-tests/sdk-checkout.sh; checkout_sdk x-sdk x-sdk"
        main = self.git("-C", origin, "rev-parse", "main")
        for script in (["cross-sdk-tests/setup-sdks.sh"], ["cross-sdk-tests/setup-sdks.sh", "-b", "tests"],
                       ["cross-sdk-tests/setup-sdks.sh", "-b", "missing"], ["-c", ci]):
            for revision in ("", main, "0" * 40):
                for existing in (False, True) if script[0] != "-c" else (False,):
                    with self.subTest(script=script, revision=revision, existing=existing):
                        self.pin(revision)
                        shutil.rmtree(os.path.join(self.root, "x-sdk"), ignore_errors=True)
                        if existing:
                            self.git("clone", "-q", origin, "x-sdk")
                            url = f"{self.CREDENTIAL_PREFIX}github.com/absmartly/x-sdk.git"
                            self.git("-C", "x-sdk", "remote", "set-url", "origin", url)
                            # As older Git records a clone.
                            for log in ("HEAD", "refs/heads/main"):
                                with open(os.path.join(self.root, "x-sdk", ".git", "logs", log), "w") as out:
                                    out.write(f"{'0' * 40} {main} t <t@example.com> 1 +0000\tclone: from {url}\n")
                        done = self.bash(*script, **env)
                        fails = "missing" in script or ("-b" not in script and revision == "0" * 40)
                        self.assertEqual(done.returncode != 0, fails, done.stdout + done.stderr)
                        self.assertNotIn("dummy-", done.stdout + done.stderr)
                        for directory, _, files in os.walk(os.path.join(self.root, "x-sdk")):
                            for name in files:
                                with open(os.path.join(directory, name), "rb") as src:
                                    self.assertNotIn(b"dummy-", src.read(), os.path.join(directory, name))
                        if existing:
                            self.assertIn("t@example.com", self.git("-C", "x-sdk", "log", "-g", "--format=%ge"))

    def credential_checkout(self, url):
        """A real checkout whose origin and clone reflog hold url. Returns its .git."""
        shutil.rmtree(os.path.join(self.root, "x-sdk"), ignore_errors=True)
        self.git("clone", "-q", os.path.join(self.root, "origin", "absmartly", "x-sdk.git"), "x-sdk")
        self.git("-C", "x-sdk", "remote", "set-url", "origin", url)
        git_dir = os.path.join(self.root, "x-sdk", ".git")
        with open(os.path.join(git_dir, "logs", "HEAD"), "w", errors="surrogateescape") as out:
            out.write(f"{'0' * 40} {self.git('-C', 'x-sdk', 'rev-parse', 'HEAD')} t <t@example.com> 1 +0000\tclone: from {url}\n")
        return git_dir

    def test_setup_removes_every_form_of_credential_it_could_have_stored(self):
        self.use_real_git()
        self.pin()
        for prefix in ("https://dummy-token@", "http://dummy-user:dummy-secret@", "HTTPS://dummy-user:dummy-secret@",
                       "https://dummy-user:dummy@secret@", "https://dummy-user:dummy/s?e#c r@", "https://dummy-user:dummy\udcf6@"):
            with self.subTest(prefix=prefix):
                git_dir = self.credential_checkout(f"{prefix}github.com/absmartly/x-sdk.git")
                done = self.setup_sdks(HOME=self.root)
                self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
                self.assertEqual(self.git("-C", "x-sdk", "config", "remote.origin.url"), "https://github.com/absmartly/x-sdk.git")
                with open(os.path.join(git_dir, "logs", "HEAD"), errors="surrogateescape") as src:
                    self.assertTrue(src.readline().endswith("\tclone: from https://github.com/absmartly/x-sdk.git\n"))

    def test_setup_cleans_a_linked_worktree_and_a_symlinked_configuration(self):
        self.use_real_git()
        self.pin()
        url = f"{self.CREDENTIAL_PREFIX}github.com/absmartly/x-sdk.git"
        self.credential_checkout(url)
        os.rename(os.path.join(self.root, "x-sdk"), os.path.join(self.root, "clone"))
        self.git("-C", "clone", "worktree", "add", "-q", "../x-sdk", "-b", "linked")
        config = os.path.join(self.root, "clone", ".git", "config")
        os.rename(config, os.path.join(self.root, "shared"))
        os.symlink(os.path.join(self.root, "shared"), config)
        done = self.setup_sdks(HOME=self.root)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        for path in ("shared", os.path.join("clone", ".git", "logs", "HEAD")):
            with open(os.path.join(self.root, path)) as src:
                self.assertNotIn("dummy-", src.read(), path)

    def test_setup_leaves_other_files_and_urls_alone(self):
        self.use_real_git()
        self.pin()
        git_dir = self.credential_checkout(f"{self.CREDENTIAL_PREFIX}github.com/absmartly/x-sdk.git")
        hook = os.path.join(git_dir, "hooks", "pre-push")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as out:
            out.write("git push https://$TOKEN@example.com/x\n")
        self.git("-C", "x-sdk", "remote", "add", "ssh", "ssh://git@github.com/absmartly/x-sdk.git")
        # Neither holds a credential, though each has a URL and an @.
        self.git("-C", "x-sdk", "config", "url.https://github.com/.insteadOf", "git@github.com:")
        self.git("-C", "x-sdk", "config", "credential.https://github.com.username", "me@example.com")
        done = self.setup_sdks(HOME=self.root, CDPATH=self.root)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(self.git("-C", "x-sdk", "config", "remote.ssh.url"), "ssh://git@github.com/absmartly/x-sdk.git")
        with open(hook) as src:
            self.assertEqual(src.read(), "git push https://$TOKEN@example.com/x\n")

    def test_setup_stops_at_a_credential_it_did_not_store(self):
        self.use_real_git()
        self.pin()
        clean, url = "https://github.com/absmartly/x-sdk.git", f"{self.CREDENTIAL_PREFIX}example.com/x"
        included = os.path.join(self.root, "included")
        with open(included, "w") as out:
            out.write(f'[remote "other"]\nurl = {url}\n')
        for settings in ([("remote.origin.pushurl", url)], [("remote.other.url", url.replace("https", "HTTPS"))],
                         [("remote.origin.url", url)], [("remote.other.url", url.replace("https", "http"))],
                         [("remote.other.url", url.replace("user", "\udcf6"))],
                         [(f"url.{url}.insteadOf", "x:")], [("include.path", included)],
                         [("extensions.worktreeConfig", "true"), ("--worktree", "remote.other.url", url)],
                         [("includeIf.onbranch:tests.path", included)], [("remote.other.url", url.replace("user", "us\ner"))]):
            with self.subTest(settings=settings):
                self.credential_checkout(clean)
                for setting in settings:
                    self.git("-C", "x-sdk", "config", *setting)
                before = self.git("-C", "x-sdk", "rev-parse", "HEAD")
                done = self.setup_sdks("-b", "tests", HOME=self.root)
                self.assertEqual(done.returncode, 1)
                self.assertRegex(done.stdout, r"(?m)^  FAIL x-sdk: its Git configuration or reflogs may hold")
                self.assertRegex(done.stdout, r"(?m)^Failed: x-sdk$")
                self.assertNotIn("dummy-", done.stdout + done.stderr)
                self.assertEqual(self.git("-C", "x-sdk", "rev-parse", "HEAD"), before)

    def test_setup_stops_at_a_credential_in_any_configuration_file_of_the_checkout(self):
        self.use_real_git()
        self.pin()
        text = f"[remote \"other\"]\n\turl = {self.CREDENTIAL_PREFIX}example.com/x\n"
        for name, content in (("worktrees/other/config.worktree", text), ("modules/m/config", text), ("config.worktree", text),
                              ("config.worktree", text.replace("dummy-user", "\\\ndummy-user"))):
            for linked in (False, True):
                with self.subTest(name=name, content=content, linked=linked):
                    shutil.rmtree(os.path.join(self.root, "clone"), ignore_errors=True)
                    git_dir = self.credential_checkout("https://github.com/absmartly/x-sdk.git")
                    if linked:
                        os.rename(os.path.join(self.root, "x-sdk"), os.path.join(self.root, "clone"))
                        self.git("-C", "clone", "worktree", "add", "-q", "../x-sdk", "-b", "linked")
                        git_dir = os.path.join(self.root, "clone", ".git")
                    path = os.path.join(git_dir, name)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "w") as out:
                        out.write(content)
                    done = self.setup_sdks(HOME=self.root)
                    self.assertEqual(done.returncode, 1)
                    self.assertRegex(done.stdout, r"(?m)^  FAIL x-sdk: its Git configuration or reflogs may hold")
                    self.assertNotIn("dummy-", done.stdout + done.stderr)

    def test_setup_fails_when_it_cannot_remove_a_stored_credential(self):
        self.use_real_git()
        self.pin()
        # A tool that cannot read a file; removing the permission would not stop root.
        tool = '#!/bin/bash\n[[ "$1" != %s ]] || exit 2\nPATH="${PATH#*:}" exec "${0##*/}" "$@"\n'
        for name, blocked in (("", "config.lock"), ("", os.path.join("logs", "HEAD.lock")), ("grep", tool % "-rlE"),
                              ("grep", tool % "-qiE"), ("sed", tool % "-E")):
            with self.subTest(name=name, blocked=blocked):
                git_dir = self.credential_checkout(f"{self.CREDENTIAL_PREFIX}github.com/absmartly/x-sdk.git")
                path = os.path.join(self.root, "bin", name) if name else os.path.join(git_dir, blocked)
                with open(path, "w") as out:
                    out.write(blocked)
                os.chmod(path, 0o755)
                done = self.setup_sdks(HOME=self.root)
                self.assertEqual(done.returncode, 1)
                self.assertRegex(done.stdout, r"(?m)^Failed: x-sdk$")
                self.assertNotIn("dummy-", done.stdout + done.stderr)
                with open(path) as src:
                    self.assertEqual(src.read(), blocked, "another process's lock")
                os.remove(path)

    def test_cleaning_a_reflog_leaves_the_other_branches_reflogs_alone(self):
        self.use_real_git()
        self.pin()
        git_dir = self.credential_checkout(f"{self.CREDENTIAL_PREFIX}github.com/absmartly/x-sdk.git")
        for branch in ("main.tmp", "main.bak"):
            self.git("-C", "x-sdk", "branch", branch)
        logs = os.path.join(git_dir, "logs", "refs", "heads")
        shutil.copy(os.path.join(git_dir, "logs", "HEAD"), os.path.join(logs, "main"))
        self.assertEqual(self.setup_sdks(HOME=self.root).returncode, 0)
        self.assertEqual(sorted(os.listdir(logs)), ["main", "main.bak", "main.tmp", "tests"])

    def test_setup_never_acts_on_a_repository_around_a_checkout(self):
        origin = self.use_real_git()
        url = f"{self.CREDENTIAL_PREFIX}github.com/absmartly/x-sdk.git"
        self.git("init", "-q", ".")
        self.git("remote", "add", "origin", url)
        self.git("commit", "-q", "--allow-empty", "-m", "outer")
        outer = self.git("rev-parse", "HEAD")
        main = self.git("-C", origin, "rev-parse", "main")
        checkout = os.path.join(self.root, "x-sdk")
        cases = [("no .git", "", {}, 1), ("empty .git", "", {}, 1), ("empty .git", main, {}, 1),
                 ("dangling .git", "", {}, 1), ("dangling .git", main, {}, 1)]
        cases += [("missing", revision, {"GIT_DIR": os.path.join(self.root, ".git"), "GIT_WORK_TREE": self.root}, 0)
                  for revision in ("", main)]
        for state, revision, env, code in cases:
            with self.subTest(state=state, revision=revision, env=env):
                shutil.rmtree(checkout, ignore_errors=True)
                self.pin(revision)
                if state != "missing":
                    os.mkdir(checkout)
                if state == "empty .git":
                    os.mkdir(os.path.join(checkout, ".git"))
                if state == "dangling .git":
                    os.symlink("/nonexistent/git", os.path.join(checkout, ".git"))
                done = self.setup_sdks(HOME=self.root, **env)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertNotIn("credential", done.stdout)
                self.assertEqual((self.git("rev-parse", "HEAD"), self.git("config", "remote.origin.url")), (outer, url))

    def test_setup_reports_each_failed_step_and_still_sets_up_the_others(self):
        cases = [((), existing, step) for existing in (False, True) for step in ("fetch", "checkout", "diff")]
        cases += [(("-b", "topic"), False, "clone"), (("-b", "topic"), True, "fetch"), (("-b", "topic"), True, "checkout"),
                  (("-b", "topic"), True, "reset")]
        for arguments, existing, step in cases:
            with self.subTest(arguments=arguments, existing=existing, step=step):
                self.remove_checkouts()
                if existing:
                    self.setup_sdks()
                fails = r"^\. clone .* go-sdk$" if step == "clone" else f"^go-sdk {step} "
                done = self.setup_sdks(*arguments, fails=fails)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertRegex(done.stdout, r"(?m)^Failed: go-sdk$")
                self.assertNotRegex(done.stdout, r"(?m)^  (PIN|UPDATE|CLONE) +go-sdk ")
                heads, expected = self.checked_out(), self.expected(arguments[-1] if arguments else None)
                heads.pop("go-sdk", None), expected.pop("go-sdk")
                self.assertEqual(heads, expected)

    def test_ci_checks_out_every_pin_from_its_repository(self):
        script = ("source cross-sdk-tests/sdk-branches.sh; source cross-sdk-tests/sdk-checkout.sh; "
                  'for repo in "${!SDK_BRANCHES[@]}"; do checkout_sdk "$repo" "$repo" || exit 1; done')
        self.assert_checked_out(self.bash("-c", script), self.expected())


class StaticRepoChecks(unittest.TestCase):
    """Cheap guards that keep docs and CI in sync with the canonical oracle."""

    def scenario_count(self):
        with open(SCENARIOS_PATH) as src:
            return len(json.load(src))

    # Scenarios 400 and 403 check the wrapper-wide error envelope, so every error response the handler
    # builds must carry `events`.
    SWITCHBACK_HANDLERS = {
        "javascript-wrapper/server.js": ("function switchbackCall(", "\n}\n", "error:"),
        "python-wrapper/server.py": ("def _switchback_call(", "\n\n\n", "'error'"),
        "go-wrapper/switchback.go": ("func writeSwitchbackError(", "\n}\n", '"error"'),
        "php-wrapper/server.php": ("$path === '/switchback/assign'", "\n    }\n", "'error'"),
        "dotnet-wrapper/Program.cs": ("async Task<IResult> SwitchbackCall(", "\n}\n", "error ="),
        "rust-wrapper/src/main.rs": ("fn switchback_response(", "\n}\n", '"error"'),
        "ruby-wrapper/server.rb": ("halt 501, { error: 'linked SDK has no switchback assigner'", "\n", "error:"),
        "dart-wrapper/server.dart": ("Future<shelf.Response> switchbackCall(", "\n  }\n", "'error'"),
        "flutter-wrapper/server.dart": ("Future<shelf.Response> switchbackCall(", "\n  }\n", "'error'"),
        "elixir-wrapper/lib/elixir_wrapper/router.ex": ("defp send_error(", "\n  end\n", "error:"),
        "cpp-wrapper/server.cpp": ("static json make_error_response(", "\n}\n", '"error"'),
        "java-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java": (
            "private static Map<String, Object> errorBody(", "\n    }\n", '"error"'),
        "java-v1-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java": (
            "private static Map<String, Object> errorBody(", "\n    }\n", '"error"'),
    }
    HELPER_EVENTS = {
        "elixir-wrapper/lib/elixir_wrapper/router.ex": r"%\{error: message, events: events\}",
        "cpp-wrapper/server.cpp": r'json\{\{"error", error\}, \{"events", ',
        "java-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java": r'body\.put\("events", events\);',
        "java-v1-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java": r'body\.put\("events", events\);',
    }
    SWITCHBACK_ERROR_HELPERS = {
        "elixir-wrapper/lib/elixir_wrapper/router.ex": ("defp switchback_call(", "send_error(conn"),
        "cpp-wrapper/server.cpp": ("const auto switchback_endpoint = ", "make_error_response("),
        "java-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java": (
            "private ResponseEntity<?> switchbackCall(", ".body(errorBody("),
        "java-v1-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java": (
            "private ResponseEntity<?> switchbackCall(", ".body(errorBody("),
    }

    def test_switchback_handlers_build_errors_through_their_helper(self):
        for path, (start, helper) in self.SWITCHBACK_ERROR_HELPERS.items():
            with self.subTest(path=path):
                with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as src:
                    text = src.read()
                body = text[text.index(start):][:2500]
                self.assertIn(helper, body)

    def test_switchback_error_responses_carry_events(self):
        for path, (start, end, marker) in self.SWITCHBACK_HANDLERS.items():
            with self.subTest(path=path):
                with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as src:
                    text = src.read()
                self.assertIn(start, text)
                body = text[text.index(start):]
                body = body[:body.index(end) + len(end)]
                errors = [line for line in body.splitlines() if marker in line]
                self.assertTrue(errors, "no error response found")
                if path in self.SWITCHBACK_ERROR_HELPERS:
                    self.assertRegex(body, self.HELPER_EVENTS[path])
                    continue
                for line in errors:
                    self.assertIn("events", line)

    @staticmethod
    def wrapper_dockerfile(wrapper):
        # newline="" keeps a carriage return, which would otherwise read as a line end that Docker does not see.
        with open(os.path.join(REPO_ROOT, wrapper, "Dockerfile"), encoding="utf-8", newline="") as src:
            return src.read()

    @staticmethod
    def dockerfile_instructions(text):
        """One line per instruction, as Docker reads them. Raises on syntax that could make a line something other
        than an instruction the default shell runs."""
        # Docker drops comment lines first, then joins a continued line to the next one as it is.
        code = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))
        joined = code.replace("\\\n", "")
        if (re.search(r"[^\t\n -~]", text) or re.search(r"(?i)#\s*(escape|syntax)\s*=", text)
                or re.search(r"\\\s*\n\s*(\n|$)|\\[^\S\n]+\n|\\\\\n", code)
                or re.search(r"(?im)<<|^\s*(ONBUILD|SHELL)\b", joined)):
            raise ValueError("not supported: characters other than printable ASCII, tabs and line feeds, heredocs, "
                             "ONBUILD, SHELL, parser directives, a line ending in two backslashes, and a "
                             "continuation followed by a blank line or trailing spaces")
        return [" ".join(line.split()) for line in joined.split("\n") if line.strip()]

    @classmethod
    def dockerfile_stages(cls, text):
        """[(name, stages or images it needs, RUN commands)] in file order. Raises on any FROM, COPY or RUN form
        the wrappers do not use, so nothing that only looks like a stage reference is counted as one."""
        stages = []
        for line in cls.dockerfile_instructions(text):
            instruction = line.split(" ", 1)[0].upper()
            if instruction == "FROM":
                match = re.fullmatch(r"(?i:FROM) ([a-z][\w.:/@-]*)(?: (?i:AS) ([a-z][a-z0-9_-]*))?", line)
                name = match and (match[2] or str(len(stages)))
                if not match or name in [stage[0] for stage in stages]:
                    raise ValueError(f"not supported: {line}")
                stages.append((name, {match[1]}, []))
            elif instruction == "COPY":
                # Options come before the first path; after it, --from=x is a path too.
                match = re.fullmatch(r"(?i:COPY)(?: --from=([a-z][\w.:/@-]*))?(?: --chown=[\w:]+)?"
                                     r"(?: (?!--)[^\s\"'\[\\]+){2,}", line)
                if not match:
                    raise ValueError(f"not supported: {line}")
                stages[-1][1].add(match[1])
            elif instruction == "RUN":
                if line[4:].startswith("--"):
                    raise ValueError(f"not supported: {line}")
                stages[-1][2].append(line[4:])
        return stages

    def test_no_wrapper_image_is_built_with_git_configuration(self):
        """An SDK checkout's .git can hold a credential. The java wrappers report the SDK commit they were built from,
        so their builds get the commit data, but no file that records a URL."""
        java = ["**/.git/*"] + [f"!**/.git/{name}" for name in ("HEAD", "index", "info", "objects", "packed-refs", "refs", "sharedindex.*", "shallow")]
        for wrapper in sorted(name for name in os.listdir(REPO_ROOT) if name.endswith("-wrapper")):
            with self.subTest(wrapper=wrapper):
                with open(os.path.join(REPO_ROOT, wrapper, "Dockerfile.dockerignore"), encoding="utf-8") as src:
                    patterns = [line.strip() for line in src if not line.startswith("#")]
                self.assertEqual(patterns, java if wrapper in ("java-wrapper", "java-v1-wrapper") else ["**/.git"])

    # The exact RUN lines that run each wrapper's own tests in its image build, so any change that could skip a
    # test or ignore its failure has to change this list too.
    IMAGE_BUILD_TESTS = {
        "cpp": ["cd /app/build && ctest --output-on-failure"],
        "dart": ["dart run test_switchback.dart"],
        "dotnet": ["dotnet run --project ./cross-sdk-tests/dotnet-wrapper/tests/ProbeTests.csproj"],
        "elixir": ["mix deps.get && MIX_ENV=test mix test && touch /wrapper-tests.passed"],
        "flutter": ["flutter pub get && flutter test test/widget_driver_test.dart test/switchback_self_test_test.dart"],
        "flutter-v2": ["flutter pub get && flutter test test/widget_driver_test.dart"],
        "go": ["go mod tidy && go vet ./... && go test ./... && go build -o server ."],
        "java": ["cd /build/java-wrapper && gradle test bootJar --no-daemon"],
        "java-v1": ["cd /build/java-wrapper && gradle test bootJar --no-daemon"],
        "javascript": ["node --test switchbackSelfTest.test.js sharedVariableKeysSelfTest.test.js preReadyGoals.test.js "
                       "server.test.js && touch /wrapper-tests.passed"],
        "kotlin": ["gradle test shadowJar --no-daemon"],
        "liquid": ["ruby capabilities_test.rb server.rb && touch /wrapper-tests.passed"],
        "php": ["php switchback_self_test_test.php /app/vendor/autoload.php",
                "php shared_variable_keys_self_test_test.php /app/vendor/autoload.php"],
        "python": ["python -m pytest -q test_pre_ready_goals.py",
                   "python -m unittest -v test_switchback_self_test && touch /wrapper-tests.passed"],
        "ruby": ["ruby server_test.rb && ruby probe_regression_test.rb && ruby capabilities_test.rb server.rb "
                 "&& touch /wrapper-tests.passed"],
        "rust": ["cargo test --release"],
        "swift": ["cd /app && swift test && swift build -c release"],
        "swift-v1": ["cd /app && swift test --filter 'EventCollectorTests|HoldoutSelfTestTests' && swift build -c release"],
    }

    @classmethod
    def image_build_runs(cls, text):
        """The RUN lines of the stages the image needs, without output redirections, which cannot hide a failure.
        BuildKit and buildah build only the last stage and the earlier ones it needs, through FROM or COPY --from."""
        stages = cls.dockerfile_stages(text)
        needed, runs = {stages[-1][0]}, []
        for name, needs, commands in reversed(stages):
            if name in needed:
                needed |= needs
                runs += [re.sub(r" [12]?>(&[12]|/dev/null)(?= |$)", "", command) for command in commands]
        return runs

    @staticmethod
    def runs_like_tests(runs):
        return [run for run in runs if re.search(r"(?i)(?<!la)test|jest|rspec", run.replace("cross-sdk-tests", ""))]

    def test_every_image_build_depends_on_its_wrapper_tests(self):
        for wrapper in sorted(name for name in os.listdir(REPO_ROOT) if name.endswith("-wrapper")):
            with self.subTest(wrapper=wrapper):
                text = self.wrapper_dockerfile(wrapper)
                runs, tests = self.image_build_runs(text), self.IMAGE_BUILD_TESTS.get(wrapper[:-len("-wrapper")])
                if tests is None:
                    self.assertEqual(self.runs_like_tests(runs), [], "list the wrapper's tests in IMAGE_BUILD_TESTS")
                    self.assertNotIn("wrapper-tests", text)
                else:
                    self.assertEqual([run for run in tests if run not in runs], [])

    def test_the_image_build_guard_reads_the_stage_graph_and_exact_lines(self):
        for run in sorted({run for runs in self.IMAGE_BUILD_TESTS.values() for run in runs}):
            attached = "FROM base AS tests\nRUN %s\nFROM base\nCOPY --from=tests /passed /passed\n"
            for same in (run, run + " 2>&1", run + " >/dev/null 2>&1", run.replace(" && ", " \\\n  && ")):
                self.assertIn(run, self.image_build_runs(attached % same), same)
            for ignored in (run + " || true", run + " &", run + " 2>&1 &", run + " | cat", run + " 2>&1 | cat",
                            run + "; true", "true || " + run, "echo " + run, "# " + run):
                self.assertNotIn(run, self.image_build_runs(attached % ignored), ignored)
            self.assertNotIn(run, self.image_build_runs(attached.replace("COPY --from=tests /passed /passed\n", "") % run))
        # Each of these keeps a listed RUN line in the file without running it as written.
        for unsupported in ("COPY <<EOF /notes\n%sEOF\n", "RUN <<EOF\n%sEOF\n", "COPY <\\\n<EOF /notes\n%sEOF\n",
                            "RUN echo \\\n\n%s", "RUN echo \\\n  \n%s", "RUN echo \\\n# note\n\n%s", "RUN echo \\ \n%s",
                            "RUN echo \\\r\n%s", 'RUN echo \\\\\nSHELL ["/bin/true"]\n%s',
                            'SHELL ["/bin/true"]\n%s', 'SHE\\\nLL ["/bin/true"]\n%s', "ONBUILD %s",
                            'ONBUILD SHELL ["/bin/true"]\n%s'):
            with self.subTest(unsupported=unsupported), self.assertRaises(ValueError):
                self.image_build_runs("FROM base\n" + unsupported % "RUN cargo test --release\n")
        # The shell does not split words on these; Python does for most of them.
        for character in "\u00a0\f\v\r\x1c\u2028\ufeff":
            with self.subTest(character=character), self.assertRaises(ValueError):
                self.image_build_runs(f"FROM base\nRUN node --test a.test.js{character}b.test.js\n")
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(globals(), REPO_ROOT=root):
            os.mkdir(os.path.join(root, "x-wrapper"))
            with open(os.path.join(root, "x-wrapper", "Dockerfile"), "wb") as out:
                out.write(b"FROM base\n# note\rRUN cargo test --release\n")
            with self.assertRaises(ValueError):
                self.image_build_runs(self.wrapper_dockerfile("x-wrapper"))
        for directive in ("# escape=`\n", "#syntax=example/other\n"):
            with self.subTest(directive=directive), self.assertRaises(ValueError):
                self.image_build_runs(directive + "FROM base\nRUN cargo test --release\n")
        detached = "FROM base AS tests\nRUN cargo test --release\nFROM base\n%s\n"
        for same in ("COPY --from=tests /passed /passed", "copy --from=tests --chown=app:app /passed /passed",
                     "COPY \\\n --from=tests /passed /passed", "FROM tests", "FROM tests as last\nFROM last"):
            self.assertIn("cargo test --release", self.image_build_runs(detached % same), same)
        # The guard refuses all of these. BuildKit counts some as a dependency (--from=0, --link, --mount), others not.
        for unsupported in ("COPY README.md --from=tests", "COPY README.md --from=tests /passed",
                            "COPY -- --from=tests /passed", "COPY --chown=app:app README.md --from=tests",
                            'COPY ["README.md", "--from=tests"]', 'COPY --from=tests ["/passed", "/passed"]',
                            'COPY "--from=tests" /passed', "COPY '--from=tests' /passed", 'COPY --from="tests" /passed /passed',
                            "COPY --from=0 /passed /passed", "COPY --from=$STAGE /passed /passed", "COPY --from=tests /passed",
                            "COPY --link --from=tests /passed /passed", "COPY --from=other --from=tests /passed /passed",
                            "RUN --mount=from=tests,target=/tests true", "RUN --mount=type=bind,from=tests,target=/tests true",
                            "FROM --platform=linux/amd64 tests", "FROM $STAGE", "FROM base AS tests\nCOPY --from=tests /a /a"):
            with self.subTest(unsupported=unsupported), self.assertRaises(ValueError):
                self.image_build_runs(detached % unsupported)
        for unneeded in ("RUN echo --from=tests", "RUN echo COPY --from=tests /passed /passed", "FROM base AS other",
                         "LABEL from=--from=tests", "COPY tests /tests", "ADD README.md --from=tests",
                         "COPY --from=tests:latest /passed /passed", "FROM base AS x\nCOPY --from=tests /a /a\nFROM base"):
            self.assertNotIn("cargo test --release", self.image_build_runs(detached % unneeded), unneeded)
        for swallowed in ("RUN echo \\\nRUN cargo test --release\n", "RUN echo \\\n# note\nRUN cargo test --release\n"):
            self.assertNotIn("cargo test --release", self.image_build_runs("FROM base\n" + swallowed))
        for run in ("sbt test", 'sbt "testOnly com.absmartly.*"', "sbt testQuick", "sbt Test/test", "npx jest", "pytest"):
            self.assertEqual(self.runs_like_tests(self.image_build_runs(f"FROM base\nRUN {run}\n")), [run])

    def test_the_javascript_image_build_names_every_wrapper_test(self):
        directory = os.path.join(REPO_ROOT, "javascript-wrapper")
        tests = sorted(name for name in os.listdir(directory) if name.endswith(".test.js"))
        self.assertTrue(tests)
        run, = self.IMAGE_BUILD_TESTS["javascript"]
        self.assertEqual(sorted(word for word in run.split() if word.endswith(".test.js")), tests)
        text = self.wrapper_dockerfile("javascript-wrapper")
        self.assertEqual([name for name, _, runs in self.dockerfile_stages(text) if self.runs_like_tests(runs)],
                         ["wrapper-tests"], "another stage that runs these tests could replace the checked one")
        lines = self.dockerfile_instructions(text)
        # The whole stage up to the tests, since node --test ignores a named file that is missing.
        stage = lines[lines.index("FROM server AS wrapper-tests"):lines.index("RUN " + run)]
        self.assertEqual(sorted(stage[1:]), [f"COPY cross-sdk-tests/javascript-wrapper/{name} ./" for name in tests])

    INTEGRAL_FLOAT_SOURCES = {
        "ruby-wrapper/server.rb": "integralFloatAttributes: SwitchbackSelfTest.switchback?",
        "python-wrapper/server.py": "'integralFloatAttributes': switchback\n",
        "php-wrapper/server.php": "'integralFloatAttributes' => SwitchbackSelfTest::run()",
        "go-wrapper/server.go": ('"integralFloatAttributes": switchback,', "switchback := switchbackSupported()"),
        "rust-wrapper/src/main.rs": '"integralFloatAttributes": tokio::task::block_in_place(state.switchback_probe)',
        "cpp-wrapper/server.cpp": '{"integralFloatAttributes", switchback_self_test::switchback()}',
        "elixir-wrapper/lib/elixir_wrapper/router.ex": "integralFloatAttributes: ElixirWrapper.SwitchbackSelfTest.switchback?()",
        "java-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java":
            'response.put("integralFloatAttributes", SwitchbackSelfTest.runIntegralFloat());',
        "dart-wrapper/server.dart": "'integralFloatAttributes': integralFloat,",
        "flutter-wrapper/server.dart": "'integralFloatAttributes': integralFloat,",
        "dotnet-wrapper/Program.cs": "integralFloatAttributes = SwitchbackSelfTest.RunIntegralFloat(),",
        "swift-wrapper/Sources/App/routes.swift": '"integralFloatAttributes": SwitchbackSelfTest.runIntegralFloat(),',
    }
    INTEGRAL_FLOAT_PROBES = {
        "ruby-wrapper/switchback_self_test.rb": "expect_served(context, log, 'float value', 'sb_float_value', 0)",
        "python-wrapper/switchback_self_test.py": "'sb_whole_float', 0",
        "php-wrapper/SwitchbackSelfTest.php": "'sb_integral_float', 0",
        "go-wrapper/switchback.go": '"sb_float_value"',
        "rust-wrapper/src/switchback_self_test.rs": '"sb_float_number", 0',
        "cpp-wrapper/switchback_self_test.h": '"sb_float_value", 0',
        "elixir-wrapper/lib/elixir_wrapper/switchback_self_test.ex": '"sb_float_value", 0',
        "java-wrapper/src/main/java/com/absmartly/wrapper/SwitchbackSelfTest.java": '"integral float", "sb_float", 0',
        "dart-wrapper/switchback_self_test.dart": "expectServed('integral float', 'sb_integral_float', 0)",
        "flutter-wrapper/lib/switchback_self_test.dart": "expectServed('integral float', 'sb_integral_float', 0)",
        "dotnet-wrapper/SwitchbackSelfTest.cs": '"integral float", "sb_integral_float", 0',
        "swift-wrapper/Sources/App/SwitchbackSelfTest.swift": 'guard float == 0, floatFired.isEmpty, int == 5,',
    }
    # The cached capability must gate the integral-float probe on the real switchback
    # battery, not on a stub that always passes.
    INTEGRAL_FLOAT_WIRING = {
        "dotnet-wrapper/SwitchbackSelfTest.cs": "IntegralFloatResult = new(() => RunIntegralFloatAfter(Run));",
        "dart-wrapper/switchback_self_test.dart": "_integralFloat ??= runIntegralFloatAfter(runSwitchback);",
        "flutter-wrapper/lib/switchback_self_test.dart": "_integralFloat ??= runIntegralFloatAfter(runSwitchback);",
        "swift-wrapper/Sources/App/SwitchbackSelfTest.swift": "guard run() else { return false }",
        "python-wrapper/server.py": ("switchback = switchback_self_test.run()", "'switchback': switchback,"),
    }

    def test_integral_float_attributes_comes_from_the_switchback_self_test(self):
        policy = test_runner.load_capability_policy()
        requiring = {sdk for sdk, e in policy["sdks"].items() if "integralFloatAttributes" in e["required"]}
        paths = {path.split("-wrapper/")[0] for path in self.INTEGRAL_FLOAT_SOURCES}
        self.assertEqual(requiring - {"java-v1"}, paths)
        for table in (self.INTEGRAL_FLOAT_SOURCES, self.INTEGRAL_FLOAT_PROBES, self.INTEGRAL_FLOAT_WIRING):
            for path, needles in table.items():
                with self.subTest(path=path):
                    with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as src:
                        source = src.read()
                    for needle in (needles if isinstance(needles, tuple) else (needles,)):
                        self.assertIn(needle, source)

    def test_java_wrapper_publishes_over_http_only_with_publish_to_endpoint(self):
        """An endpoint that serves the context (the context server, 270-274) need not accept a publish, so
        java-sdk 2.0's wrapper sends the SDK's own PUT only when a scenario sets publishToEndpoint."""
        path = os.path.join(REPO_ROOT, "java-wrapper", "src", "main", "java", "com", "absmartly", "wrapper",
                            "WrapperController.java")
        with open(path, encoding="utf-8") as src:
            text = src.read()
        construction = re.search(r"new WrapperTransport\(fetchOverHttp, ([^,]+),", text)
        self.assertIsNotNone(construction)
        self.assertEqual(construction.group(1).strip(), "publishToEndpoint")

    def test_php_shared_variable_keys_uses_a_probe_and_both_wrapper_tests_gate_the_build(self):
        with open(os.path.join(REPO_ROOT, "php-wrapper", "server.php"), encoding="utf-8") as src:
            server = src.read()
        self.assertIn("require __DIR__ . '/SharedVariableKeysSelfTest.php';", server)
        self.assertIn("'sharedVariableKeys' => SharedVariableKeysSelfTest::run()", server)
        with open(os.path.join(REPO_ROOT, "php-wrapper", "Dockerfile"), encoding="utf-8") as src:
            dockerfile = src.read()
        copy = "COPY cross-sdk-tests/php-wrapper /app"
        self.assertIn(copy, dockerfile)
        for name in ("switchback_self_test_test.php", "shared_variable_keys_self_test_test.php"):
            with self.subTest(test=name):
                gate = f"RUN php {name} /app/vendor/autoload.php"
                # IMAGE_BUILD_TESTS checks the line itself.
                self.assertLess(dockerfile.index(copy), dockerfile.index(gate))

    def test_python_dockerfile_copies_every_local_module_the_server_imports(self):
        wrapper = os.path.join(REPO_ROOT, "python-wrapper")
        local = {name[:-3] for name in os.listdir(wrapper) if name.endswith(".py") and not name.startswith("test_")}
        with open(os.path.join(wrapper, "server.py"), encoding="utf-8") as src:
            imported = set(re.findall(r"^(?:import|from) (\w+)", src.read(), re.M)) & local
        with open(os.path.join(wrapper, "Dockerfile"), encoding="utf-8") as src:
            dockerfile = src.read()
        self.assertTrue(imported)
        for module in sorted(imported):
            with self.subTest(module=module):
                self.assertIn(f"cross-sdk-tests/python-wrapper/{module}.py", dockerfile)

    # What each lane must build this round (sdk-branches.sh). A pin that moves back to `main` before its
    # SDK PR merges would silently drop the lane's holdouts/switchback coverage; update this table in
    # the change that re-pins.
    EXPECTED_PINS = {
        "flutter-sdk-v2": ("main", "5390f0bb9b6825785c0fc3cf3e783acc6a909dcf"),
        "angular-sdk": ("main", "451699bc71f9c7f1a8cb0af2d08ef1a656879eae"),
        "cpp-sdk": ("main", "92de015675515b29778461a7a57d9f8c95499868"),
        "dotnet-sdk": ("main", "e50fd49bbb7a7348eed922a09acd2deddda15609"),
        "elixir-sdk": ("main", "55487fa19618f9d21de315b3842aa122332ec50f"),
        "flutter-sdk": ("feat/switchbacks", None),
        "go-sdk": ("main", "40f665380a5755bc6391d4af886a661d3cb8e57b"),
        "java-sdk": ("next/major", None),
        "java-sdk-v1": ("v1.10.2", "19ecd84da24bd148a26f0d31f51046efdc005d5f"),
        "javascript-sdk": ("main", "afa248bc11b2f0f34545079d57644f7c6de224f2"),
        "php-sdk": ("main", "5082bc27c4f6a7b84a2530bab3db8e7d0b3aee86"),
        "python3-sdk": ("main", "d005bef480be4ed9ff8e1e610c3bb41609bff01f"),
        "ruby-sdk": ("main", "34a757d5a45acfa1dc884b02a8483beead1923f8"),
        "rust-sdk": ("main", "b49a006acb001f5eb4bb9e25ded5d89bdf3d46bb"),
        "swift-sdk": ("main", "a3d8f05131f373c2102d13d1f4e8217733b10c32"),
        "swift-sdk-v1": ("release/1.x", "ce06f74523cbcd8067f5b80a77395c24c0515ed8"),
    }

    def test_ci_wrapper_build_checkouts_do_not_persist_job_credentials(self):
        import yaml
        with open(os.path.join(REPO_ROOT, ".github/workflows/cross-sdk.yml")) as src:
            jobs = yaml.safe_load(src)["jobs"]
        for job in ("cross-sdk", "local-collector-gate"):
            with self.subTest(job=job):
                steps = jobs[job]["steps"]
                checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
                self.assertIs(checkout["with"]["persist-credentials"], False)
                sdk_checkout = next(step for step in steps if 'checkout_sdk "$repo"' in step.get("run", ""))
                self.assertNotRegex(json.dumps(sdk_checkout), r"(?i)token|secret|@github\.com")

    def test_ci_checks_that_the_image_build_gets_no_git_configuration(self):
        import yaml
        with open(os.path.join(REPO_ROOT, ".github/workflows/cross-sdk.yml")) as src:
            steps = yaml.safe_load(src)["jobs"]["cross-sdk"]["steps"]
        step = next(step for step in steps if step.get("name") == "Check that the image build gets no Git configuration")
        self.assertEqual(set(step), {"name", "run"})
        # Exports the files named in $EXPORTED, once it has the lane's own ignore file and the whole context.
        docker = """#!/bin/bash
set -e
[ "$*" = "buildx build -q -f $RUNNER_TEMP/context.Dockerfile --output $RUNNER_TEMP/context ." ]
[ "$PWD" = "$ROOT" ]
[ "$(cat "$RUNNER_TEMP/context.Dockerfile")" = $'FROM scratch\\nCOPY . /' ]
cmp "$RUNNER_TEMP/context.Dockerfile.dockerignore" "cross-sdk-tests/$LANE-wrapper/Dockerfile.dockerignore"
for path in $EXPORTED; do mkdir -p "$(dirname "$RUNNER_TEMP/context/$path")"; touch "$RUNNER_TEMP/context/$path"; done
exit "$DOCKER_EXIT"
"""
        marker = "cross-sdk-tests/docker-compose.yml x-sdk/.git/HEAD x-sdk/.git/refs/heads/config"
        cases = [(marker, 0, True), ("x-sdk/f", 0, False), (marker, 1, False)]
        cases += [(f"{marker} x-sdk/.git/{name}", 0, False) for name in ("config", "config.worktree", "logs/HEAD", "FETCH_HEAD", "modules/m/config", "worktrees/w/HEAD")]
        for lane in ("java", "go"):
            for exported, code, passes in cases:
                with self.subTest(lane=lane, exported=exported, code=code), tempfile.TemporaryDirectory() as root:
                    root = os.path.realpath(root)
                    os.makedirs(os.path.join(root, "bin"))
                    os.makedirs(os.path.join(root, "temp"))
                    for name in ("java", "go"):
                        os.makedirs(os.path.join(root, "cross-sdk-tests", f"{name}-wrapper"))
                        shutil.copy(os.path.join(REPO_ROOT, f"{name}-wrapper", "Dockerfile.dockerignore"),
                                    os.path.join(root, "cross-sdk-tests", f"{name}-wrapper"))
                    with open(os.path.join(root, "bin", "docker"), "w") as out:
                        out.write(docker)
                    os.chmod(out.name, 0o755)
                    done = subprocess.run(
                        ["bash", "-e", "-c", step["run"].replace("${{ matrix.sdk }}", lane)], cwd=root, capture_output=True,
                        text=True, env={"PATH": f"{root}/bin:{os.environ['PATH']}", "RUNNER_TEMP": f"{root}/temp",
                                        "ROOT": root, "LANE": lane, "EXPORTED": exported, "DOCKER_EXIT": str(code)})
                    self.assertEqual(done.returncode == 0, passes, done.stdout + done.stderr)

    def test_flutter_v2_collector_and_unit_registration(self):
        import yaml
        with open(os.path.join(REPO_ROOT, ".github/workflows/cross-sdk.yml")) as src:
            workflow = yaml.safe_load(src)
        collector_sdks = workflow["jobs"]["local-collector-gate"]["strategy"]["matrix"]["sdk"]
        with open(os.path.join(REPO_ROOT, "docker-compose.yml")) as src:
            services = yaml.safe_load(src)["services"]
        with open(os.path.join(REPO_ROOT, "docker-compose.local-collector.yml")) as src:
            overrides = yaml.safe_load(src)["services"]
        for lane in ("dart-v2", "flutter-v2"):
            with self.subTest(lane=lane):
                self.assertIn(lane, collector_sdks)
                self.assertIn(lane + "-sdk", services["orchestrator"]["depends_on"])
                self.assertIn("ABSMARTLY_E2E_ENDPOINT=http://local-collector:8090/v1",
                              overrides[lane + "-sdk"]["environment"])
                self.assertEqual(results_aggregator.parse_unit_test_output(
                    lane, "00:08 +17: All tests passed!"), (17, 0, 17))

    def test_flutter_v2_compatibility_lanes_remain_separate(self):
        policy = test_runner.load_capability_policy()
        for lane in ("dart", "flutter"):
            with self.subTest(lane=lane):
                self.assertIn("switchback", policy["sdks"][lane]["required"])
                compat = policy["sdks"][lane + "-v2"]
                for capability in ("holdouts", "holdout_arms", "switchback"):
                    self.assertIn(capability, compat["unsupported"])
                self.assertIn("sharedVariableKeys", compat["required"])
                with open(os.path.join(REPO_ROOT, "docker-compose.yml")) as src:
                    self.assertIn(lane + "-v2-unit:", src.read())
                with open(os.path.join(REPO_ROOT, lane + "-v2-wrapper", "pubspec.yaml")) as src:
                    manifest = src.read()
                self.assertIn("../../flutter-sdk-v2/packages/", manifest)
                self.assertNotIn("../../flutter-sdk/packages/", manifest)
                with open(os.path.join(REPO_ROOT, lane + "-v2-wrapper", "server.dart")) as src:
                    wrapper = src.read()
                for method in ("setUnitValues", "getUnitValue", "getUnitValues"):
                    self.assertIn(method, wrapper)
                with open(os.path.join(REPO_ROOT, lane + "-v2-wrapper", "Dockerfile")) as src:
                    self.assertIn("COPY flutter-sdk-v2/", src.read())

    def test_round_pins_match_the_expected_table(self):
        branches, revisions = sdk_pins("SDK_BRANCHES"), sdk_pins("SDK_REVISIONS")
        for repo, (branch, revision) in self.EXPECTED_PINS.items():
            with self.subTest(repo=repo):
                self.assertEqual(branches.get(repo), branch)
                self.assertEqual(revisions.get(repo), revision)
        self.assertEqual(set(revisions), {r for r, (_, rev) in self.EXPECTED_PINS.items() if rev})

    def test_pin_comment_table_matches_sdk_revisions(self):
        """The sdk-branches.sh comment table has one row per round input, matching the maps it documents."""
        with open(os.path.join(REPO_ROOT, "sdk-branches.sh"), encoding="utf-8") as src:
            text = src.read()
        rows = list(pin_comment_rows(text))
        revisions, branches = sdk_pins("SDK_REVISIONS"), sdk_pins("SDK_BRANCHES")
        repos = [repo for repo, _, _ in rows]
        self.assertEqual(len(repos), len(set(repos)), "a repo has more than one row")
        for repo, branch, sha in rows:
            with self.subTest(repo=repo):
                self.assertEqual(branches.get(repo), branch)
                revision = revisions.get(repo)
                if sha is not None:
                    self.assertTrue(revision and revision.startswith(sha), f"{repo}: {sha} is not a prefix of {revision}")
                else:
                    self.assertIsNone(revision)
        # Every pinned repo and every repo still on an open companion branch has a row. The JS-family
        # wrapper branches and the java-v1 tag have their own paragraphs.
        unmerged = {repo for repo, branch in branches.items() if repo not in revisions and branch != "main"
                    and (repo not in {"react-sdk", "vue2-sdk", "vue3-sdk", "java-sdk-v1"}
                         or branch.startswith("feat/switchbacks"))}
        self.assertEqual(set(repos), (set(revisions) - {"flutter-sdk-v2"}) | unmerged)

    def test_pin_comment_revision_annotations_must_be_complete(self):
        for annotation in ("@", "@ NOT-A-SHA", "@ 00eb80a-typo"):
            with self.subTest(annotation=annotation):
                with self.assertRaisesRegex(ValueError, "invalid revision annotation"):
                    list(pin_comment_rows(f"#   elixir-sdk main {annotation}"))
        self.assertEqual(list(pin_comment_rows("#   java-sdk next/major")), [("java-sdk", "next/major", None)])

    def test_readme_scenario_count(self):
        with open(os.path.join(REPO_ROOT, "README.md")) as src:
            counts = {int(n) for n in re.findall(r"\*\*(\d+) scenarios\*\*", src.read())}
        self.assertEqual(counts, {self.scenario_count()})

    def test_workflow_header_scenario_count(self):
        with open(os.path.join(REPO_ROOT, ".github", "workflows", "cross-sdk.yml")) as src:
            counts = {int(n) for n in re.findall(r"(\d+)-scenario", src.read())}
        self.assertEqual(counts, {self.scenario_count()})

    WRAPPER_CAPABILITY_FILES = {
        "dart-v2": "dart-v2-wrapper/server.dart",
        "flutter-v2": "flutter-v2-wrapper/server.dart",
        "javascript": "javascript-wrapper/server.js", "react": "react-wrapper/server.js",
        "vue2": "vue2-wrapper/server.js", "vue3": "vue3-wrapper/server.js",
        "angular": "angular-wrapper/server.js", "python": "python-wrapper/server.py",
        "ruby": "ruby-wrapper/server.rb", "liquid": "liquid-wrapper/server.rb",
        "php": "php-wrapper/server.php", "go": "go-wrapper/server.go", "rust": "rust-wrapper/src/main.rs",
        "java": "java-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java",
        "java-v1": "java-v1-wrapper/src/main/java/com/absmartly/wrapper/WrapperController.java",
        "kotlin": "kotlin-wrapper/src/main/kotlin/com/absmartly/wrapper/Application.kt",
        "scala": "scala-wrapper/src/main/scala/com/absmartly/wrapper/Server.scala",
        "swift": "swift-wrapper/Sources/App/routes.swift", "swift-v1": "swift-v1-wrapper/Sources/App/routes.swift", "dart": "dart-wrapper/server.dart",
        "flutter": "flutter-wrapper/server.dart", "dotnet": "dotnet-wrapper/Program.cs",
        "cpp": "cpp-wrapper/server.cpp", "elixir": "elixir-wrapper/lib/elixir_wrapper/router.ex",
    }

    def test_every_wrapper_names_its_required_capabilities(self):
        """Cheap static check before the Docker lanes: each wrapper's /capabilities source names every
        capability the policy requires of it, so adding a required capability to the policy without
        the wrappers fails here rather than in all lanes. `measuredCapabilities` are exempt: the
        orchestrator measures them and drops any value a wrapper reports."""
        policy = test_runner.load_capability_policy()
        measured = set(policy.get("measuredCapabilities") or [])
        self.assertEqual(set(self.WRAPPER_CAPABILITY_FILES), set(policy["sdks"]))
        for sdk, path in self.WRAPPER_CAPABILITY_FILES.items():
            with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as src:
                source = src.read()
            if "await selfTestCapabilities()" in source or "([selfTestCapabilities()," in source:
                self.assertEqual(source.count("...measured,"), 1, path)
                with open(os.path.join(REPO_ROOT, "javascript-wrapper", "selfTestCapabilities.js"), encoding="utf-8") as src:
                    source += src.read()
                for name, probe in (("holdouts", "holdoutSelfTest.runHoldouts"), ("holdout_arms", "holdoutSelfTest.runHoldoutArms"),
                                    ("assignmentRules", "assignmentRulesSelfTest.runAssignmentRules"),
                                    ("semverOperators", "assignmentRulesSelfTest.runSemverOperators"),
                                    ("sharedVariableKeys", "sharedVariableKeysSelfTest.runSharedVariableKeys")):
                    self.assertIn(f"    {name}: await {probe}(),\n", source)
                with open(os.path.join(REPO_ROOT, os.path.dirname(path), "Dockerfile"), encoding="utf-8") as src:
                    self.assertRegex(src.read(), r"(?m)^COPY .*javascript-wrapper/selfTestCapabilities\.js ")
            for cap in policy["sdks"][sdk]["required"]:
                if cap in measured:
                    continue
                with self.subTest(sdk=sdk, capability=cap):
                    self.assertRegex(source, rf"\b{re.escape(cap)}\b", f"{path} never names {cap}")
                    # A required capability must never be hard-coded false (only the lane run would notice).
                    self.assertNotRegex(source, rf"""["':]?\b{re.escape(cap)}\b["']?\s*(=>|->|[:=,]|\bto\b)\s*(Json\.fromBoolean\(\s*)?(false|False)\b""",
                                        f"{path} hard-codes required {cap} as false")

    # Wrapper opt-ins that make an SDK offer br on the context fetch (owner decisions for rust and python).
    # Without one the lane measures contextFetchBrotli false and fails its policy check, but only at run time.
    BROTLI_OPT_INS = {
        "python-wrapper/Dockerfile": ('RUN pip install --no-cache-dir -e ".[brotli]" && python -c "import brotli"', 1),
        "rust-wrapper/src/main.rs": (".accept_compressed(true)", 2),
        "ruby-wrapper/Gemfile": ("gem 'brotli'", 1),
        "liquid-wrapper/Gemfile": ("gem 'brotli'", 1),
        "elixir-wrapper/mix.exs": ('{:brotli, "~> 0.3"}', 1),
        "php-wrapper/Dockerfile": ("&& docker-php-ext-enable brotli", 1),
        "java-wrapper/build.gradle": ("implementation 'org.brotli:dec:", 1),
        "java-v1-wrapper/build.gradle": ("implementation 'org.brotli:dec:", 1),
    }

    def test_brotli_wrapper_opt_ins_are_wired(self):
        for path, (needle, count) in self.BROTLI_OPT_INS.items():
            with self.subTest(path=path):
                with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as src:
                    # Only live lines count: a commented-out opt-in is the same as a missing one.
                    live = [line.strip() for line in src if not line.strip().startswith(("#", "//"))]
                self.assertEqual(sum(line.startswith(needle) for line in live), count)

    def test_x_agent_header_required_everywhere(self):
        """Every SDK sends absmartly-<lang>-sdk/<version>: javascript-sdk since 1.14.1 (the first published 1.14.x), so no lane keeps an
        xAgentHeader exception, and the JS-family wrappers report it as true (naming it is not enough)."""
        policy = test_runner.load_capability_policy()
        for sdk, entry in policy["sdks"].items():
            with self.subTest(sdk=sdk):
                self.assertIn("xAgentHeader", entry["required"])  # the loader rejects required-and-unsupported
        for sdk in ("javascript", "react", "vue2", "vue3", "angular"):
            with self.subTest(wrapper=sdk):
                with open(os.path.join(REPO_ROOT, self.WRAPPER_CAPABILITY_FILES[sdk]), encoding="utf-8") as src:
                    # Exactly one xAgentHeader key, outside comments, and it is a literal true (a later key would win).
                    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", src.read(), flags=re.S)
                    values = re.findall(r"""['"]?\bxAgentHeader['"]?\s*:\s*([^,}\n]*)""", code)
                    self.assertEqual([v.strip() for v in values], ["true"])

    def test_no_wrapper_reports_a_measured_capability(self):
        """A measured capability is never self-reported: the orchestrator would drop the value, so a
        wrapper naming one is dead code that suggests the opposite."""
        policy = test_runner.load_capability_policy()
        measured = policy.get("measuredCapabilities") or []
        self.assertTrue(measured)
        for sdk, path in self.WRAPPER_CAPABILITY_FILES.items():
            with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as src:
                source = src.read()
            for cap in measured:
                with self.subTest(sdk=sdk, capability=cap):
                    self.assertNotRegex(source, rf"\b{re.escape(cap)}\b", f"{path} reports measured {cap}")

    def test_ruby_family_images_check_shared_variable_keys(self):
        # The response itself is checked when each wrapper image builds: capabilities_test.rb runs the
        # real /capabilities handler, so dropping the key fails the ruby or liquid lane.
        for dockerfile in ("ruby-wrapper/Dockerfile", "liquid-wrapper/Dockerfile"):
            with self.subTest(dockerfile=dockerfile):
                with open(os.path.join(REPO_ROOT, dockerfile), encoding="utf-8") as src:
                    self.assertIn("ruby capabilities_test.rb server.rb", src.read())
        with open(os.path.join(REPO_ROOT, "ruby-wrapper", "capabilities_test.rb"), encoding="utf-8") as src:
            self.assertIn("ADVERTISED = %w[sharedVariableKeys]", src.read())

    def test_finalize_scenarios_require_single_finalize_event(self):
        """Every scenario that seals a context asserts exactly one `finalize` event, so it is gated on
        singleFinalizeEvent: an SDK that logs a second lifecycle event is a reviewed exception, never
        hidden by its wrapper."""
        with open(SCENARIOS_PATH) as src:
            for s in json.load(src):
                if any(st["action"] == "finalize" for st in s["steps"]):
                    self.assertIn("singleFinalizeEvent", s.get("requires", []), s["name"])

    def test_misuse_error_scenarios_require_throws_on_misuse(self):
        """An ungated scenario that expects a context call to fail relies on the SDK throwing on misuse;
        it is gated on throwsOnMisuse so a non-throwing SDK skips it instead of its wrapper inventing the
        error."""
        gated_elsewhere = {"trackRejectsNonObjectProperties", "publishThrowsOnFailure", "publishFail",
                           "clientRejectsBlankApplication"}
        error_keys = ("error", "errorContains", "errorAnyOf")
        misuse = re.compile(r"already set|blank|finalized|closed|not yet ready")
        with open(SCENARIOS_PATH) as src:
            for s in json.load(src):
                requires = set(s.get("requires", []))
                if requires & gated_elsewhere:
                    continue
                finalized = False
                setter_after_finalize = False
                for st in s["steps"]:
                    if st["action"].startswith("createContext"):
                        finalized = False  # later steps go to the new context
                    finalized = finalized or st["action"] == "finalize"
                    expect = st["expect"]
                    messages = [expect[k] for k in error_keys if k in expect]
                    flat = " ".join(m if isinstance(m, str) else " ".join(m) for m in messages).lower()
                    if misuse.search(flat):
                        if finalized and st["action"] in ("attribute", "setUnit"):
                            # A setter after finalize has its own, narrower gate.
                            setter_after_finalize = True
                            self.assertIn("rejectsSettersAfterFinalize", requires, s["name"])
                        else:
                            self.assertIn("throwsOnMisuse", requires, s["name"])
                if "rejectsSettersAfterFinalize" in requires:
                    # The narrow gate skips a whole scenario, so it must only gate one that tests such a setter.
                    self.assertTrue(setter_after_finalize, s["name"])

    def test_scenario_names_are_numbered_and_unique(self):
        with open(SCENARIOS_PATH) as src:
            names = [s["name"] for s in json.load(src)]
        self.assertEqual(len(names), len(set(names)))

    def test_http_client_scenarios_do_not_claim_fault_injection(self):
        # No fault is injected by the harness; names must not claim
        # retry/timeout/abort coverage that is not exercised.
        with open(SCENARIOS_PATH) as src:
            names = [s["name"] for s in json.load(src)]
        for name in names:
            self.assertNotRegex(name, r"(?i)\bretry\b|\btimeout after\b|\babort signal\b", name)

    def test_audience_scenarios_assert_audience_mismatch(self):
        # Every treatment on an experiment with an audience must pin the
        # exposure's audienceMismatch, or a matcher that always returns null
        # (or always true/false) passes unnoticed.
        with open(SCENARIOS_PATH) as src:
            scenarios = json.load(src)
        for s in scenarios:
            with_audience = {
                e["name"] for e in s.get("contextData", {}).get("experiments", []) if e.get("audience") not in (None, "")
            }
            for st in s["steps"]:
                if st["action"] != "treatment" or st["params"].get("experimentName") not in with_audience:
                    continue
                for e in st["expect"].get("events", []):
                    if e.get("type") == "exposure":
                        self.assertIn("audienceMismatch", e.get("data", {}), s["name"])

    def test_generator_is_marked_non_canonical(self):
        with open(os.path.join(REPO_ROOT, "generate_scenarios.py")) as src:
            head = src.read(2000)
        self.assertIn("CANONICAL", head)
        self.assertIn("test_scenarios_complete.json", head)


if __name__ == "__main__":
    unittest.main()


class CapturedRequestsTest(unittest.TestCase):
    """validate_captured_requests: the X-Agent scenarios' check of a wrapper's recorded requests."""

    @classmethod
    def setUpClass(cls):
        with open(SCENARIOS_PATH) as src:
            scenario = next(s for s in json.load(src) if " - X-Agent - " in s["name"])
        # The exact expectation the X-Agent scenarios carry.
        cls.EXPECT = next(st["expect"] for st in scenario["steps"] if st["action"] == "capturedRequests")

    def check(self, body, method="GET", sdk="go"):
        return test_runner.validate_captured_requests(3, body, {"method": method}, self.EXPECT, sdk)

    def agent_failures(self, agent, sdk="go"):
        return self.check({"requests": [{"method": "GET", "headers": {"X-Agent": agent}}]}, sdk=sdk)

    def test_valid_semver_versions_pass(self):
        for agent in ("absmartly-go-sdk/0.0.0", "absmartly-go-sdk/1.2.3", "absmartly-go-sdk/10.20.30",
                      "absmartly-go-sdk/1.0.0-alpha", "absmartly-go-sdk/1.0.0-alpha.1",
                      "absmartly-go-sdk/1.0.0-0.3.7", "absmartly-go-sdk/1.0.0-x-y.0a",
                      "absmartly-go-sdk/1.0.0+20130313144700", "absmartly-go-sdk/1.0.0-beta+exp.sha.5114f85"):
            with self.subTest(agent=agent):
                self.assertEqual(self.agent_failures(agent), [])

    def test_malformed_versions_fail(self):
        for agent in ("absmartly-go-sdk/1.2.3-", "absmartly-go-sdk/1.2.3+", "absmartly-go-sdk/01.2.3",
                      "absmartly-go-sdk/1.02.3", "absmartly-go-sdk/1.2.03", "absmartly-go-sdk/1.2",
                      "absmartly-go-sdk/1.2.3-01", "absmartly-go-sdk/1.2.3-a..b", "absmartly-go-sdk/1.2.3+a..b",
                      "absmartly-go-sdk/1.2.3-.a", "absmartly-go-sdk/1.2.3.4", "absmartly-go-sdk/v1.2.3",
                      "absmartly-go-sdk/HEAD-20261113-1638", "absmartly-go-sdk/1.2.3 "):
            with self.subTest(agent=agent):
                self.assertEqual([f["field"] for f in self.agent_failures(agent)],
                                 ["requests[0].headers.X-Agent"])

    def test_agent_must_name_the_sdk_under_test(self):
        self.assertEqual([f["field"] for f in self.agent_failures("absmartly-wrong-sdk/1.2.3")],
                         ["requests[0].headers.X-Agent"])
        self.assertEqual([f["field"] for f in self.agent_failures("absmartly-java-sdk/1.2.3", sdk="kotlin")],
                         ["requests[0].headers.X-Agent"])
        self.assertEqual(self.agent_failures("absmartly-dart-sdk/3.0.0", sdk="flutter"), [])
        self.assertEqual(self.agent_failures("absmartly-ruby-sdk/1.2.0", sdk="liquid"), [])

    def test_versioned_agent_passes_any_header_case_and_list_value(self):
        body = {"requests": [{"method": "GET", "headers": {"x-agent": "absmartly-go-sdk/1.2.0"}},
                             {"method": "get", "headers": {"X-AGENT": ["absmartly-go-sdk/1.7.0-rc.1"]}}]}
        self.assertEqual(self.check(body), [])

    def test_unversioned_or_missing_agent_fails(self):
        for headers in ({"X-Agent": "absmartly-go-sdk"}, {"X-Agent": "go-client"},
                        {"User-Agent": "absmartly-go-sdk/1.2.0"}, {"X-Agent": ["a", "b"]}):
            with self.subTest(headers=headers):
                failures = self.check({"requests": [{"method": "GET", "headers": headers}]})
                self.assertEqual([f["field"] for f in failures], ["requests[0].headers.X-Agent"])

    def test_every_matching_request_is_checked(self):
        body = {"requests": [{"method": "GET", "headers": {"X-Agent": "absmartly-go-sdk/1.2.0"}},
                             {"method": "GET", "headers": {}}]}
        self.assertEqual([f["field"] for f in self.check(body)], ["requests[1].headers.X-Agent"])

    def test_scenario_method_is_case_insensitive(self):
        body = {"requests": [{"method": "GET", "headers": {"X-Agent": "absmartly-go-sdk/1.2.0"}}]}
        self.assertEqual(self.check(body, method="get"), [])

    def test_create_context_failed_forwards_client(self):
        posted = []

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"result": {"contextId": "c1", "ready": False, "failed": True, "finalized": False},
                        "events": []}

        def post(url, json=None, timeout=None):
            posted.append(json)
            return Response()

        client = {"application": "a", "environment": "e"}
        scenario = {"name": "x", "contextData": {"experiments": []}, "steps": [
            {"action": "createContextFailed", "params": {"units": {}, "client": client},
             "expect": {"result": {"failed": True}}}]}
        orch = TestOrchestrator({"go": "http://go"}, capability_policy=make_policy())
        with mock.patch.object(test_runner.requests, "post", post), \
                mock.patch.object(test_runner.requests, "delete", lambda *a, **k: None):
            result = orch.run_and_validate_sdk("go", "http://go", scenario)
        self.assertTrue(result["passed"], result)
        self.assertEqual(posted[0]["client"], client)

    def test_no_request_of_the_method_fails(self):
        body = {"requests": [{"method": "GET", "headers": {"X-Agent": "absmartly-go-sdk/1.2.0"}}]}
        failures = self.check(body, method="PUT")
        self.assertEqual([f["field"] for f in failures], ["requests.length"])

    def test_malformed_body_fails(self):
        for body in ({}, {"requests": "x"}, [], {"requests": ["GET"]}):
            with self.subTest(body=body):
                self.assertEqual([f["field"] for f in self.check(body)], ["requests"])

    def test_create_forwards_publish_to_endpoint_and_step_reads_payload_requests(self):
        calls = []

        class Response:
            def __init__(self, body):
                self.body = body

            def raise_for_status(self):
                pass

            def json(self):
                return self.body

        def put(url, json=None, timeout=None):
            calls.append(("PUT", url, json))
            return Response({"success": True})

        def post(url, json=None, timeout=None):
            calls.append(("POST", url, json))
            return Response({"result": {"contextId": "c1", "ready": True, "failed": False,
                                        "finalized": False}, "events": []})

        def get(url, timeout=None):
            calls.append(("GET", url, None))
            return Response({"requests": [{"method": "GET",
                                           "headers": {"X-Agent": "absmartly-go-sdk/1.2.0"}}]})

        scenario = {"name": "x", "contextData": {"experiments": []}, "steps": [
            {"action": "createContext", "params": {"units": {}, "publishToEndpoint": True},
             "expect": {"result": {"ready": True}}},
            {"action": "capturedRequests", "params": {"method": "GET"}, "expect": self.EXPECT},
        ]}
        orch = TestOrchestrator({"go": "http://go"}, capability_policy=make_policy())
        with mock.patch.object(test_runner.requests, "put", put), \
                mock.patch.object(test_runner.requests, "post", post), \
                mock.patch.object(test_runner.requests, "get", get), \
                mock.patch.object(test_runner.requests, "delete", lambda *a, **k: None):
            result = orch.run_and_validate_sdk("go", "http://go", scenario)
        self.assertTrue(result["passed"], result)
        create = next(body for method, url, body in calls if method == "POST" and url == "http://go/context")
        self.assertIs(create["publishToEndpoint"], True)
        payload_url = next(url for method, url, _ in calls if method == "PUT")
        self.assertIn(("GET", payload_url + "/requests", None), calls)


class ScenarioGeneratorsCoexistTest(unittest.TestCase):
    """The 2026-11 round generator (230-253) and the parity generator (300-332) share one canonical file;
    each must leave the other's groups where they are, numbered as they are."""

    ROUND = scenario_groups.ROUND_MARKERS
    PARITY = scenario_groups.PARITY_MARKERS

    def test_groups_keep_their_ranges_and_order(self):
        with open(SCENARIOS_PATH) as src:
            names = [s["name"] for s in json.load(src)]
        numbers = [int(n.split(" - ", 1)[0]) for n in names]
        round_ids = [n for n, name in zip(numbers, names) if any(m in name for m in self.ROUND)]
        parity_ids = [n for n, name in zip(numbers, names) if any(m in name for m in self.PARITY)]
        self.assertEqual(round_ids, list(range(230, 254)))
        self.assertEqual(parity_ids, list(range(300, 333)))
        self.assertEqual(numbers, sorted(numbers))

    @staticmethod
    def rebuilt(existing, markers):
        """A stub for a generator's group builder: the existing groups' scenarios, unchanged apart
        from being renumbered from first_number (what a regeneration from the reference yields)."""
        groups = [s for s in existing if any(m in s["name"] for m in markers)]

        def build(first_number=None):
            start = first_number if first_number is not None else int(groups[0]["name"].split(" - ", 1)[0])
            return [dict(s, name=f"{start + i} - {s['name'].split(' - ', 1)[1]}") for i, s in enumerate(groups)]
        return build

    def load(self):
        sys.path.insert(0, REPO_ROOT)
        with open(SCENARIOS_PATH) as src:
            return json.load(src)

    def test_round_generator_preserves_the_parity_groups(self):
        """Running the 2026-11 round generator's assembly on the canonical file reproduces it exactly:
        its groups keep 230-253 and the parity groups stay last with their numbers."""
        import generate_sdk_round_2026_11_scenarios as round2611
        existing = self.load()
        updated, groups = round2611.assemble(existing, self.rebuilt(existing, self.ROUND))
        self.assertEqual(groups[0]["name"].split(" - ", 1)[0], "230")
        self.assertEqual(updated, existing)

    def test_parity_generator_preserves_the_round_groups(self):
        import generate_parity_round_scenarios as parity
        existing = self.load()
        updated, _ = parity.assemble(existing, self.rebuilt(existing, self.PARITY))
        self.assertEqual(updated, existing)

    def test_round_generator_numbers_do_not_depend_on_other_scenarios(self):
        """The round groups always start at 230: a stray high-numbered scenario elsewhere in the file
        is kept after them and never shifts them toward the parity range."""
        import generate_sdk_round_2026_11_scenarios as round2611
        existing = self.load()
        stray = dict(existing[0], name="286 - Somebody Else - Numbered Just Below The Parity Range")
        updated, groups = round2611.assemble([stray] + existing, self.rebuilt(existing, self.ROUND))
        self.assertEqual([g["name"].split(" - ", 1)[0] for g in groups][:1], ["230"])
        self.assertLess(updated.index(groups[-1]), updated.index(stray))

    def test_round_generator_keeps_its_numbers_when_a_later_group_follows_it(self):
        """A group another generator appends after 253 (e.g. #16/#20 renumbered to 254+) must not push
        the round groups off 230-253 on regeneration."""
        import generate_sdk_round_2026_11_scenarios as round2611
        existing = self.load()
        follower = dict(existing[0], name="254 - Somebody Else - Appended After The Round Groups")
        position = next(i for i, s in enumerate(existing) if any(m in s["name"] for m in self.PARITY))
        with_follower = existing[:position] + [follower] + existing[position:]
        updated, groups = round2611.assemble(with_follower, self.rebuilt(existing, self.ROUND))
        self.assertEqual(groups[0]["name"].split(" - ", 1)[0], "230")
        self.assertEqual(updated, with_follower)

    def test_round_generator_rejects_a_scenario_inside_its_range(self):
        import generate_sdk_round_2026_11_scenarios as round2611
        existing = self.load()
        intruder = dict(existing[0], name="240 - Somebody Else - Numbered Inside The Round Range")
        with self.assertRaises(SystemExit):
            round2611.assemble(existing + [intruder], self.rebuilt(existing, self.ROUND))

    def test_parity_generator_rejects_a_scenario_in_its_range(self):
        import generate_parity_round_scenarios as parity
        existing = self.load()
        intruder = dict(existing[0], name="335 - Somebody Else - Appended Into The Parity Range")
        with self.assertRaises(SystemExit):
            parity.assemble(existing + [intruder], self.rebuilt(existing, self.PARITY))

    def test_parity_generator_rejects_growing_into_the_switchback_range(self):
        import generate_parity_round_scenarios as parity
        existing = [s for s in self.load() if scenario_groups.SWITCHBACK not in s["name"]]
        grown = dict(existing[-1], name=f"{scenario_groups.SWITCHBACK_FIRST_NUMBER} - Assignment Rules - Grown")
        with self.assertRaises(SystemExit):
            parity.assemble(existing, lambda: [s for s in existing if any(m in s["name"] for m in self.PARITY)]
                            + [grown])

    def test_holdout_conformance_generator_rejects_a_scenario_in_its_range(self):
        import generate_holdout_conformance_scenarios as holdout_conformance
        markers = (scenario_groups.HOLDOUT_CONFORMANCE,)
        existing = self.load()
        updated, _ = holdout_conformance.assemble(existing, self.rebuilt(existing, markers))
        self.assertEqual(updated, existing)
        intruder = dict(existing[0], name="505 - Somebody Else - Numbered Inside The Holdout Conformance Range")
        with self.assertRaises(SystemExit):
            holdout_conformance.assemble(existing + [intruder], self.rebuilt(existing, markers))

    def test_parity_generator_keeps_the_switchback_group_after_it(self):
        import generate_parity_round_scenarios as parity
        existing = self.load()
        updated, _ = parity.assemble(existing, self.rebuilt(existing, self.PARITY))
        self.assertEqual(updated, existing)


class BlankClientApplicationTest(unittest.TestCase):
    """Scenarios 322-323 catch a wrapper that repairs an explicitly blank client.application into its
    default instead of handing it to the SDK."""

    def scenario(self, capability):
        with open(SCENARIOS_PATH) as src:
            found = [s for s in json.load(src) if s.get("requires") == [capability]
                     and " - Client Application - " in s["name"]]
        self.assertEqual(len(found), 1, capability)
        return found[0]

    def run_scenario(self, scenario, responses):
        """Replay the scenario against a fake wrapper that answers each step with `responses` in order."""
        import requests

        posted = []
        replies = iter(responses)

        def call(url, json=None, timeout=None):
            posted.append((url, json))
            status, body = next(replies)
            resp = requests.Response()
            resp.status_code = status
            resp._content = test_runner.json.dumps(body).encode()
            resp.url = url
            return resp

        capability = scenario["requires"][0]
        policy = {"capabilities": {capability: "c"},
                  "sdks": {"alpha": {"required": [capability], "unsupported": {}}}}
        orch = TestOrchestrator({"alpha": "http://alpha"}, capability_policy=policy)
        orch.capabilities["alpha"] = {capability: True}
        with mock.patch.object(test_runner.requests, "post", call), \
                mock.patch.object(test_runner.requests, "get", call), \
                mock.patch.object(test_runner.requests, "put", lambda *a, **k: mock.Mock()), \
                mock.patch.object(test_runner.requests, "delete", lambda *a, **k: None):
            result = orch.run_and_validate_sdk("alpha", "http://alpha", scenario)
        self.assertNotIn("skipped", result)
        return result, posted

    READY = {"result": {"contextId": "c1", "ready": True, "failed": False, "finalized": False},
             "events": [{"type": "ready", "data": {"experiments": [{"id": 611, "name": "exp_blank_app_env"}]}}]}

    def test_blank_application_reaches_the_wrapper_unchanged(self):
        for capability in ("clientRejectsBlankApplication", "clientAcceptsBlankApplication"):
            create = self.scenario(capability)["steps"][0]
            self.assertEqual(create["params"]["client"]["application"], "", capability)

    def test_rejecting_lane_passes_on_the_sdk_error_and_fails_on_a_repaired_name(self):
        scenario = self.scenario("clientRejectsBlankApplication")
        for message in ("Invalid 'application' in options argument", "Missing Application configuration",
                        "requirement failed: application must not be empty",
                        "Configuration error: application cannot be empty"):
            result, posted = self.run_scenario(scenario, [(400, {"error": message, "events": []})])
            self.assertTrue(result["passed"], (message, result))
            self.assertEqual(posted[0][1]["client"]["application"], "")
        repaired, _ = self.run_scenario(scenario, [(200, self.READY)])
        self.assertFalse(repaired["passed"])
        for status in (401, 404, 500, 503):
            wrong_status, _ = self.run_scenario(
                scenario, [(status, {"error": "Missing Application configuration", "events": []})])
            self.assertFalse(wrong_status["passed"], status)
            self.assertEqual(wrong_status["failures"][0]["field"], "status")
        unrelated, _ = self.run_scenario(scenario, [(400, {"error": "Missing endpoint configuration",
                                                           "events": []})])
        self.assertFalse(unrelated["passed"])

    def test_accepting_lane_fails_when_the_default_application_leaks_into_the_map(self):
        scenario = self.scenario("clientAcceptsBlankApplication")
        steps = scenario["steps"]

        def reply(step, matched_present):
            expect = step["expect"]
            if step["action"] != "treatment":
                return 200, {"result": expect["result"], "events": expect["events"]}
            if not matched_present or step["params"]["experimentName"] != "exp_blank_app_present":
                return 200, {"result": expect["result"], "events": expect["events"]}
            exposure = dict(expect["events"][0]["data"], variant=1, assigned=True, audienceMismatch=False)
            return 200, {"result": 1, "events": [{"type": "exposure", "data": exposure}]}

        create = (200, dict(self.READY, events=steps[0]["expect"]["events"]))
        honest, _ = self.run_scenario(scenario, [create] + [reply(s, False) for s in steps[1:]])
        self.assertTrue(honest["passed"], honest)
        repaired, _ = self.run_scenario(scenario, [create] + [reply(s, True) for s in steps[1:]])
        self.assertFalse(repaired["passed"])
