# Capability test: GET /capabilities reports every self-test result as it is.
"""GET /capabilities must report each self-test's result as it is."""
from unittest import mock

import pytest

import holdout_self_test
import server
import shared_variable_keys_self_test
import switchback_self_test

PROBES = {
    'holdouts': (holdout_self_test, 'run_holdouts'),
    'holdout_arms': (holdout_self_test, 'run_holdout_arms'),
    'sharedVariableKeys': (shared_variable_keys_self_test, 'run'),
    'switchback': (switchback_self_test, 'run'),
    'integralFloatAttributes': (switchback_self_test, 'run'),
}


@pytest.mark.parametrize('failing', [None, *dict.fromkeys(PROBES.values())])
def test_every_self_test_result_is_reported_as_it_is(failing):
    patches = [mock.patch.object(*probe, return_value=probe != failing) for probe in set(PROBES.values())]
    for patch in patches:
        patch.start()
    try:
        reported = server.app.test_client().get('/capabilities').get_json()
    finally:
        mock.patch.stopall()
    assert {name: reported[name] for name in PROBES} == {name: probe != failing for name, probe in PROBES.items()}
