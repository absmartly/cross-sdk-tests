"""Behavioural self-test for the `sharedVariableKeys` capability.

Mirrors php-wrapper/SharedVariableKeysSelfTest.php and
javascript-wrapper/sharedVariableKeysSelfTest.js: real python3-sdk contexts
must return the key's winner's value AND queue only the winner's exposure. A
winner whose variant lacks the key returns the default, never a later
candidate's value; peek_variable_value exposes nothing. A python3-sdk build
that exposes every candidate it visits (0.3.0) fails the checks, and the
capability reports false.

Runs once per process and fails closed: any exception makes the capability
false instead of breaking the endpoint.
"""
import json
import threading

from holdout_self_test import _create_context

KEY = 'shared.key'
DEFAULT_VALUE = 'caller-default'
UNIT_TYPE = 'session_id'

_lock = threading.Lock()
_result = None


def _experiment(id, name, configs, strict=False):
    return {
        'id': id, 'name': name, 'iteration': 1, 'unitType': UNIT_TYPE,
        'seedHi': 0, 'seedLo': 0, 'split': [0, 1],
        'trafficSeedHi': 0, 'trafficSeedLo': 0, 'trafficSplit': [0, 1],
        'fullOnVariant': 0, 'applications': [{'name': 'website'}],
        'variants': [{'name': 'arm', 'config': json.dumps(config)}
                     for config in configs],
        'audience': '{"filter":[{"eq":[{"var":"Country"},{"value":"US"}]}]}'
        if strict else None,
        'audienceStrict': strict, 'customFieldValues': None,
    }


def _verify(label, context, log, expected_value, expected_exposures):
    peeked = context.peek_variable_value(KEY, DEFAULT_VALUE)
    peek_exposures = list(log.exposures)
    peek_pending = context.get_pending_count()
    value = context.get_variable_value(KEY, DEFAULT_VALUE)
    exposures = [(id, variant) for id, _, variant in log.exposures]
    pending = context.get_pending_count()
    if peeked != expected_value or peek_exposures or peek_pending != 0 or \
            value != expected_value or exposures != expected_exposures or \
            pending != len(expected_exposures):
        print('[sharedVariableKeys probe] FAILED (%s): %s' % (label, {
            'peeked': peeked, 'peekExposures': peek_exposures,
            'peekPending': peek_pending, 'value': value,
            'exposures': exposures, 'pending': pending,
            'expectedValue': expected_value,
            'expectedExposures': expected_exposures}), flush=True)
        return False
    return True


def run_battery():
    assigned = _experiment(176, 'svk_assigned', [
        {KEY: 'assigned-control'}, {KEY: 'assigned-treatment'}])
    strict = _experiment(175, 'svk_strict', [
        {KEY: 'strict-control'}, {KEY: 'strict-treatment'}], strict=True)
    cases = [
        # Mirrors 341: the strict-mismatched candidate is visited first but
        # never exposed.
        ('strict mismatch skipped', [assigned, strict],
         'assigned-treatment', [(176, 1)]),
        # Mirrors 350: reversed payload order must not change the winner.
        ('visited in id order', [
            _experiment(191, 'svk_high_id', [
                {KEY: 'high-control'}, {KEY: 'high-treatment'}]),
            _experiment(190, 'svk_low_id', [
                {KEY: 'low-control'}, {KEY: 'low-treatment'}])],
         'low-treatment', [(190, 1)]),
        # Mirrors 351: the winning variant lacks the key; still expose only
        # that winner, and return the default.
        ('winner lacks key', [
            _experiment(195, 'svk_lacks_key', [
                {KEY: 'lacks-control'}, {'other.key': 'x'}]),
            _experiment(196, 'svk_after', [
                {KEY: 'after-control'}, {KEY: 'after-treatment'}])],
         DEFAULT_VALUE, [(195, 1)]),
        ('no winner', [strict], DEFAULT_VALUE, []),
    ]
    for label, experiments, value, exposures in cases:
        context, log = _create_context(
            {'experiments': experiments}, {UNIT_TYPE: 'svk-probe-unit'})
        context.set_attribute('Country', 'IE')
        if not _verify(label, context, log, value, exposures):
            return False
    print('[sharedVariableKeys probe] PASSED: %d checks' % len(cases),
          flush=True)
    return True


def run():
    global _result
    with _lock:
        if _result is None:
            try:
                _result = bool(run_battery())
            except Exception as exc:
                print('[sharedVariableKeys probe] FAILED with error: %r'
                      % (exc,), flush=True)
                _result = False
        return _result
