from flask import Flask, request, jsonify
import os
import json
import re
import time
import uuid
from concurrent.futures import Future

from sdk.absmartly import ABSmartly
from sdk.absmartly_config import ABSmartlyConfig
from sdk.client import Client
from sdk.client_config import ClientConfig
from sdk.context_config import ContextConfig
from sdk.context_event_logger import ContextEventLogger
from sdk.context_publisher import ContextPublisher
from sdk.json.context_data import ContextData
from sdk.json.publish_event import PublishEvent
from sdk.default_context_event_serializer import DefaultContextEventSerializer
from sdk.default_http_client import DefaultHTTPClient
from sdk.default_http_client_config import DefaultHTTPClientConfig
from sdk.context_data_provider import ContextDataProvider
from sdk.default_context_data_provider import DefaultContextDataProvider
from sdk.default_context_publisher import DefaultContextPublisher
from sdk import utils as sdk_utils
import jsons
import threading

import holdout_self_test
import switchback_self_test
import shared_variable_keys_self_test

app = Flask(__name__)
# Serve payloads with their keys in the order received: Flask sorts keys by
# default, which would reorder switchbackClusters, whose order is semantic.
app.json.sort_keys = False

class DeferredContextDataProvider(ContextDataProvider):
    """Delays the SDK's own context-data fetch by throttle_ms.

    The fetch and deserialization are delegated to the wrapped SDK provider
    (the SDK's DefaultContextDataProvider over a real Client), so a throttled
    context exercises the same HTTP + parse path as a non-throttled one.
    """

    def __init__(self, delegate, throttle_ms):
        self.delegate = delegate
        self.throttle_ms = throttle_ms

    def get_context_data(self):
        future = Future()

        def fetch():
            time.sleep(self.throttle_ms / 1000.0)
            try:
                inner = self.delegate.get_context_data()
            except Exception as e:
                future.set_exception(e)
                return

            def relay(done):
                exc = done.exception()
                if exc is not None:
                    future.set_exception(exc)
                else:
                    future.set_result(done.result())

            inner.add_done_callback(relay)

        threading.Thread(target=fetch, daemon=True).start()
        return future

class GatedContextDataProvider(ContextDataProvider):
    """Keep SDK data pending until pre-ready tracking is complete."""

    def __init__(self, delegate):
        self.delegate = delegate
        self.future = Future()
        self.released = False

    def get_context_data(self):
        if self.released:
            return self.delegate.get_context_data()
        return self.future

    def release(self):
        self.released = True

        def relay(done):
            try:
                self.future.set_result(done.result())
            except Exception as error:
                self.future.set_exception(error)

        try:
            self.delegate.get_context_data().add_done_callback(relay)
        except Exception as error:
            self.future.set_exception(error)


class FailingContextDataProvider(ContextDataProvider):
    def get_context_data(self):
        future = Future()
        future.set_exception(Exception('Context load failed'))
        return future

class EventCollector(ContextEventLogger):
    def __init__(self):
        self.events = []
        self._lock = threading.Lock()

    def handle_event(self, event_type, data):
        event_type_str = event_type.value if hasattr(event_type, 'value') else str(event_type)
        serialized_data = self._serialize(data) if data is not None else None
        with self._lock:
            self.events.append({
                'type': event_type_str,
                'data': serialized_data,
                'timestamp': int(time.time() * 1000)
            })

    def since(self, index):
        with self._lock:
            return list(self.events[index:])

    def count(self):
        with self._lock:
            return len(self.events)

    def _serialize(self, data):
        if isinstance(data, PublishEvent):
            # Report a publish as the SDK sends it: its serializer leaves
            # out null fields (a null attribute value is not on the wire)
            # but keeps nulls inside goal properties and attribute values.
            return json.loads(DefaultContextEventSerializer().serialize(data))
        try:
            return jsons.dump(data)
        except Exception:
            try:
                return json.loads(json.dumps(data, default=str))
            except Exception:
                return str(data)

class CustomPublisher(ContextPublisher):
    # Test contexts publish nowhere: a publish succeeds without sending anything.
    # With publishToEndpoint the wrapper passes the SDK's own
    # DefaultContextPublisher as sdk_publisher, so the publish is the SDK's real
    # PUT {endpoint}/context. Either way /publishFail arms a one-shot failure.
    def __init__(self, event_collector, sdk_publisher=None):
        self.event_collector = event_collector
        self._should_fail = False
        self._sdk_publisher = sdk_publisher

    def publish(self, context, event):
        if self._should_fail:
            self._should_fail = False
            future = Future()
            future.set_exception(Exception('Publish failed'))
            return future
        if self._sdk_publisher is not None:
            return self._sdk_publisher.publish(context, event)
        future = Future()
        future.set_result(None)
        return future

contexts = {}
payload_store = {}

def translate_endpoint(endpoint):
    if endpoint is None:
        return None
    return re.sub(r'localhost:\d+', '127.0.0.1:3000', endpoint)

def ok(collector, since, result, status=200):
    return jsonify({'result': result, 'events': collector.since(since)}), status

def fail(collector, since, err, status=400):
    # The python3-sdk deliberately keeps its v1 error texts (e.g. "Unit already
    # set.") but carries the cross-SDK wording on ``canonical_message``
    # ("Unit 'session_id' UID already set."). Surface the canonical text so the
    # cross-SDK contract matches; this maps the wording rather than masking it.
    message = getattr(err, 'canonical_message', None) or str(err)
    return jsonify({'error': message, 'events': collector.since(since)}), status

@app.route('/health', methods=['GET'])
def health():
    return jsonify({
        'status': 'healthy',
        'sdk': 'python',
        'version': '1.0.0'
    })

@app.route('/capabilities', methods=['GET'])
def capabilities():
    # The switchback battery also checks that a whole float keys no cluster (switchback_self_test.py).
    switchback = switchback_self_test.run()
    return jsonify({'diagnostics': True,
        'diagnosticsUtf8': True,
        'attrsSeq': False,
        'publishFail': True,
        'variableKeysMap': True,
        'globalCustomFieldKeys': True,
        'getUnits': True,
        'getAttributes': True,
        'readyError': True,
        'numericUnitIds': True,
        'publishThrowsOnFailure': True,
        'trackRejectsNonObjectProperties': False,
        'refreshNoOpOnFailedContext': False,
        'throwsOnMisuse': True,
        'rejectsSettersAfterFinalize': True,
        'singleFinalizeEvent': False,
        'semverNumericOperands': True,
        'clientNoEnvironment': True,
        'clientRejectsBlankApplication': False,
        'clientAcceptsBlankApplication': True,
        'assignmentRules': True,
        'semverOperators': True,
        'xAgentHeader': True,
        'holdouts': holdout_self_test.run_holdouts(),
        'holdout_arms': holdout_self_test.run_holdout_arms(),
        'sharedVariableKeys': shared_variable_keys_self_test.run(),
        'switchback': switchback,
        'integralFloatAttributes': switchback
    })

@app.route('/context_payload/<payload_id>', methods=['PUT'])
def store_context_payload(payload_id):
    req_data = request.json
    payload_store[payload_id] = req_data.get('data', {'experiments': []})
    return jsonify({'success': True})

@app.route('/context_payload/<payload_id>', methods=['GET'])
def get_context_payload(payload_id):
    throttle = int(request.args.get('throttle', 0))
    data = payload_store.get(payload_id, {'experiments': []})

    if throttle > 0:
        time.sleep(throttle / 1000.0)

    return jsonify(data)

captured_requests = {}

def capture_request(payload_id):
    captured_requests.setdefault(payload_id, []).append({
        'method': request.method,
        'headers': dict(request.headers)
    })

@app.route('/context_payload/<payload_id>/context', methods=['GET'])
def mock_api_context(payload_id):
    capture_request(payload_id)
    # A never-stored payload id is a missing collector payload: answer 404 so
    # the SDK's own fetch fails the context, instead of serving an
    # empty-but-valid payload that would make it silently ready.
    if payload_id not in payload_store:
        return jsonify({'error': 'Payload not found'}), 404
    return jsonify(payload_store[payload_id])

# Mock collector - with publishToEndpoint the SDK publishes PUT {endpoint}/context here.
@app.route('/context_payload/<payload_id>/context', methods=['PUT'])
def mock_api_publish(payload_id):
    capture_request(payload_id)
    return jsonify({})

@app.route('/context_payload/<payload_id>/requests', methods=['GET'])
def captured_payload_requests(payload_id):
    return jsonify({'requests': captured_requests.get(payload_id, [])})

def validate_pre_ready_goals(body):
    # Validate the complete batch before any context creation or track call.
    if not isinstance(body, dict):
        return 'Request body must be an object'
    if 'preReadyGoals' not in body:
        return None
    if body.get('mode') != 'e2e':
        return 'preReadyGoals is only supported in e2e mode'
    if not isinstance(body['preReadyGoals'], list):
        return 'preReadyGoals must be a list'
    for goal in body['preReadyGoals']:
        if not isinstance(goal, dict) or \
                not isinstance(goal.get('goalName'), str) or \
                not goal['goalName'].strip() or \
                set(goal) - {'goalName', 'properties'}:
            return 'Each preReadyGoals entry must contain a non-empty goalName and optional properties'
        if 'properties' in goal and not isinstance(goal['properties'], dict):
            return 'preReadyGoals properties must be an object'
    return None


@app.route('/context', methods=['POST'])
def create_context():
    req_data = request.json
    validation_error = validate_pre_ready_goals(req_data)
    if validation_error:
        return jsonify({'error': validation_error, 'events': []}), 400

    if req_data.get('mode') == 'e2e':
        for key in ('units', 'attributes', 'options'):
            if key in req_data and not isinstance(req_data[key], dict):
                return jsonify({'error': f'{key} must be an object', 'events': []}), 400
        e2e_endpoint = os.environ.get('ABSMARTLY_E2E_ENDPOINT')
        e2e_api_key = os.environ.get('ABSMARTLY_E2E_API_KEY')
        e2e_application = os.environ.get('ABSMARTLY_E2E_APPLICATION')
        e2e_environment = os.environ.get('ABSMARTLY_E2E_ENVIRONMENT')
        if not all([e2e_endpoint, e2e_api_key, e2e_application, e2e_environment]):
            return jsonify({'error': 'e2e mode not configured'}), 501

        context_id = f"ctx-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        event_collector = EventCollector()

        client_config = ClientConfig()
        client_config.endpoint = e2e_endpoint
        client_config.api_key = e2e_api_key
        client_config.application = e2e_application
        client_config.environment = e2e_environment

        http_client_config = DefaultHTTPClientConfig()
        http_client = DefaultHTTPClient(http_client_config)
        client = Client(client_config, http_client)

        sdk_config = ABSmartlyConfig()
        sdk_config.client = client
        sdk_config.context_event_logger = event_collector
        gated_provider = None
        if 'preReadyGoals' in req_data:
            gated_provider = GatedContextDataProvider(DefaultContextDataProvider(client))
            sdk_config.context_data_provider = gated_provider
        # Leave the publisher unset: ABSmartly installs its real SDK publisher.
        sdk = ABSmartly(sdk_config)

        context_config = ContextConfig()
        context_config.units = dict(req_data.get('units', {}))
        context_config.publish_delay = -1
        context_config.refresh_interval = 0

        context = sdk.create_context(context_config)
        pre_ready_tracked = False
        if gated_provider is not None:
            pre_ready_tracked = context.is_ready() is False
            if not pre_ready_tracked:
                return jsonify({'error': 'Expected a not-ready context before tracking', 'events': []}), 500
            for goal in req_data['preReadyGoals']:
                # Measure the real SDK immediately before each call, while the gate is closed.
                if context.is_ready() is not False:
                    return jsonify({'error': 'Context became ready before tracking', 'events': []}), 500
                context.track(goal['goalName'], goal.get('properties'))
            gated_provider.release()
        context.wait_until_ready()

        for name, value in (req_data.get('attributes') or {}).items():
            context.set_attribute(name, value)

        contexts[context_id] = {
            'context': context,
            'eventCollector': event_collector,
            'publisher': None
        }

        return jsonify({
            'result': {
                'contextId': context_id,
                'ready': context.is_ready(),
                'failed': context.is_failed(),
                'finalized': context.is_closed(),
                **({'preReadyTracked': True} if pre_ready_tracked else {})
            },
            'events': event_collector.since(0)
        })

    context_id = f"ctx-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"

    event_collector = EventCollector()

    client_config = ClientConfig()
    endpoint = req_data.get('endpoint')
    translated_endpoint = translate_endpoint(endpoint) if endpoint else 'http://dummy'
    client_config.endpoint = translated_endpoint
    client_config.api_key = 'dummy'
    # Optional client config (2026-11 system-attributes round): a scenario can set
    # the application/environment names so audiences can target them. When the
    # `client` field is omitted, keep the fixed test/test defaults so every
    # pre-2026-11 scenario is unchanged. When it is present, an explicitly supplied
    # application is forwarded as-is so the SDK validates it; only an omitted one
    # falls back to the default. The environment is used only when it is a non-empty
    # string — an absent/blank environment means "no environment configured", so
    # leave it unset and the SDK leaves environment out of the evaluation map.
    client_cfg = req_data.get('client')
    if client_cfg is None:
        client_config.application = 'test'
        client_config.environment = 'test'
    else:
        application = client_cfg.get('application', 'test')
        if not isinstance(application, str):
            return jsonify({'error': "Invalid 'application' in client argument", 'events': []}), 400
        client_config.application = application
        environment = client_cfg.get('environment')
        client_config.environment = environment if isinstance(environment, str) and environment else None

    http_client_config = DefaultHTTPClientConfig()
    http_client = DefaultHTTPClient(http_client_config)
    client = Client(client_config, http_client)

    # publishToEndpoint: publish through the SDK's own publisher to {endpoint}/context.
    sdk_publisher = None
    if req_data.get('publishToEndpoint') and endpoint:
        sdk_publisher = DefaultContextPublisher(client)
    publisher = CustomPublisher(event_collector, sdk_publisher)

    sdk_config = ABSmartlyConfig()
    sdk_config.client = client
    sdk_config.context_event_logger = event_collector
    sdk_config.context_event_handler = publisher

    sdk = ABSmartly(sdk_config)

    context_config = ContextConfig()
    context_config.units = dict(req_data['units'])
    context_config.publish_delay = -1
    context_config.refresh_interval = 0

    options = req_data.get('options', {})
    payload_throttle = int(options.get('payloadThrottle', 0))

    fail_load = req_data.get('failLoad', False)

    if 'data' in req_data:
        # Sync: createContextWith
        context_data = jsons.load(req_data['data'], ContextData)
        context = sdk.create_context_with(context_config, context_data)
    elif fail_load:
        failing_sdk_config = ABSmartlyConfig()
        failing_sdk_config.client = client
        failing_sdk_config.context_data_provider = FailingContextDataProvider()
        failing_sdk_config.context_event_logger = event_collector
        failing_sdk_config.context_event_handler = publisher
        failing_sdk = ABSmartly(failing_sdk_config)
        context = failing_sdk.create_context(context_config)
    elif payload_throttle > 0 and endpoint:
        # Delay the SDK's own fetch; the context stays not-ready until it lands.
        # Keep .client so the delayed context still evaluates audiences against
        # the configured names: the SDK reads them from the config client, not
        # from the custom (deferred) data provider (finding 2).
        deferred_provider = DeferredContextDataProvider(
            DefaultContextDataProvider(client), payload_throttle)
        deferred_sdk_config = ABSmartlyConfig()
        deferred_sdk_config.client = client
        deferred_sdk_config.context_data_provider = deferred_provider
        deferred_sdk_config.context_event_logger = event_collector
        deferred_sdk_config.context_event_handler = publisher
        deferred_sdk = ABSmartly(deferred_sdk_config)
        context = deferred_sdk.create_context(context_config)
    else:
        # Async: createContext (the SDK's Client fetches <endpoint>/context)
        context = sdk.create_context(context_config)
        context.wait_until_ready()

    contexts[context_id] = {
        'context': context,
        'eventCollector': event_collector,
        'publisher': publisher,
    }

    return jsonify({
        'result': {
            'contextId': context_id,
            'ready': context.is_ready(),
            'failed': context.is_failed(),
            'finalized': context.is_closed()
        },
        'events': event_collector.since(0)
    })

@app.route('/context/<context_id>/setUnit', methods=['POST'])
def set_unit(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        unit_type = request.json['unitType']
        raw_uid = request.json['uid']

        context.set_unit(unit_type, raw_uid)
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/getUnit', methods=['POST'])
def get_unit(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        unit_type = request.json['unitType']
        result = context.get_unit(unit_type)
        new_events = collector.since(events_before)
        return jsonify({'result': result, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/attribute', methods=['POST'])
def attribute(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        context.set_attribute(request.json['name'], request.json['value'])
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/getAttribute', methods=['POST'])
def get_attribute(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        result = context.get_attribute(request.json['name'])
        new_events = collector.since(events_before)
        return jsonify({'result': result, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/treatment', methods=['POST'])
def treatment(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        variant = context.get_treatment(request.json['experimentName'])
        new_events = collector.since(events_before)
        return jsonify({'result': variant, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/peek', methods=['POST'])
def peek(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        variant = context.peek_treatment(request.json['experimentName'])
        new_events = collector.since(events_before)
        return jsonify({'result': variant, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/variableValue', methods=['POST'])
def variable_value(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        value = context.get_variable_value(request.json['key'], request.json['defaultValue'])
        new_events = collector.since(events_before)
        return jsonify({'result': value, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/peekVariableValue', methods=['POST'])
def peek_variable_value(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        value = context.peek_variable_value(request.json['key'], request.json['defaultValue'])
        new_events = collector.since(events_before)
        return jsonify({'result': value, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/track', methods=['POST'])
def track(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        goal_name = request.json['goalName']
        properties = request.json.get('properties')

        context.track(goal_name, properties)
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/override', methods=['POST'])
def override(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    context = ctx_data['context']

    try:
        context.set_override(request.json['experimentName'], request.json['variant'])
        return jsonify({'result': None, 'events': collector.since(events_before)})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/customAssignment', methods=['POST'])
def custom_assignment(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    context = ctx_data['context']

    try:
        context.set_custom_assignment(request.json['experimentName'], request.json['variant'])
        return jsonify({'result': None, 'events': collector.since(events_before)})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/customFieldValue', methods=['POST'])
def custom_field_value(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        value = context.get_custom_field_value(request.json['experimentName'], request.json['fieldName'])
        new_events = collector.since(events_before)
        return jsonify({'result': value, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/variableKeys', methods=['POST'])
def variable_keys(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        keys = context.get_variable_keys()
        # Python SDK returns dict, we want just the keys as array
        result = list(keys.keys()) if isinstance(keys, dict) else keys
        new_events = collector.since(events_before)
        return jsonify({'result': result, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/customFieldKeys', methods=['POST'])
def custom_field_keys(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        # Python SDK customFieldKeys() takes NO parameters
        keys = context.get_custom_field_keys()
        new_events = collector.since(events_before)
        return jsonify({'result': keys, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/customFieldValueType', methods=['POST'])
def custom_field_value_type(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        # Python SDK method is get_custom_field_type, not get_custom_field_value_type
        value_type = context.get_custom_field_type(request.json['experimentName'], request.json['fieldName'])
        new_events = collector.since(events_before)
        return jsonify({'result': value_type, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/setOverride', methods=['POST'])
def set_override(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        # Python SDK uses set_override method
        context.set_override(request.json['experimentName'], request.json['variant'])
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/setCustomAssignment', methods=['POST'])
def set_custom_assignment(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        # Python SDK uses set_custom_assignment method
        context.set_custom_assignment(request.json['experimentName'], request.json['variant'])
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/pending', methods=['GET'])
def pending(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    count = ctx_data['context'].get_pending_count()
    return jsonify({'result': count, 'events': collector.since(events_before)})

@app.route('/context/<context_id>/isFinalized', methods=['GET'])
def is_finalized(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    return jsonify({'result': ctx_data['context'].is_closed(), 'events': collector.since(events_before)})

@app.route('/context/<context_id>/isReady', methods=['GET'])
def is_ready(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    return jsonify({'result': ctx_data['context'].is_ready(), 'events': collector.since(events_before)})

@app.route('/context/<context_id>/isFailed', methods=['GET'])
def is_failed(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    return jsonify({'result': ctx_data['context'].is_failed(), 'events': collector.since(events_before)})

@app.route('/context/<context_id>/experiments', methods=['GET'])
def experiments(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    context = ctx_data['context']

    try:
        result = context.get_experiments()
        return jsonify({'result': result, 'events': collector.since(events_before)})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/getUnits', methods=['POST'])
def get_units(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        result = context.get_units()
        new_events = collector.since(events_before)
        return jsonify({'result': result, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/getAttributes', methods=['POST'])
def get_attributes(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        result = context.get_attributes()
        new_events = collector.since(events_before)
        return jsonify({'result': result, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/readyError', methods=['POST'])
def ready_error(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        error = getattr(context, 'ready_error', None)
        if callable(error):
            error = error()
        result = {'isError': True, 'message': str(error)} if error else None
        new_events = collector.since(events_before)
        return jsonify({'result': result, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/variableKeysMap', methods=['POST'])
def variable_keys_map(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        keys = context.get_variable_keys_all()
        new_events = collector.since(events_before)
        return jsonify({'result': keys, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/globalCustomFieldKeys', methods=['POST'])
def global_custom_field_keys(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        keys = context.get_custom_field_keys()
        new_events = collector.since(events_before)
        return jsonify({'result': keys, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 400)

@app.route('/context/<context_id>/publishFail', methods=['POST'])
def publish_fail(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    collector = ctx_data['eventCollector']
    events_before = collector.count()
    ctx_data['publisher']._should_fail = True
    return jsonify({'result': None, 'events': collector.since(events_before)})

@app.route('/context/<context_id>/publish', methods=['POST'])
def publish(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        context.publish()
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 500)

@app.route('/context/<context_id>/refresh', methods=['POST'])
def refresh(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        context.refresh()
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 500)

@app.route('/context/<context_id>/finalize', methods=['POST'])
def finalize(context_id):
    if context_id not in contexts:
        return jsonify({'error': 'Context not found'}), 404

    ctx_data = contexts[context_id]
    context = ctx_data['context']
    collector = ctx_data['eventCollector']
    events_before = collector.count()

    try:
        context.close()
        new_events = collector.since(events_before)
        return jsonify({'result': None, 'events': new_events})
    except Exception as e:
        return fail(collector, events_before, e, 500)

@app.route('/context/<context_id>', methods=['DELETE'])
def delete_context(context_id):
    if context_id in contexts:
        del contexts[context_id]
    return jsonify({'result': 'deleted'})

@app.route('/diagnostic', methods=['POST'])
def diagnostic():
    try:
        body = request.json or {}
        op = body.get('operation')
        value = body.get('value')

        if op == 'hashUnit':
            result = sdk_utils.hash_unit(value)
        elif op == 'utf8Bytes':
            result = list(sdk_utils.utf8_bytes(value))
        else:
            return jsonify({'error': f'Unsupported diagnostic operation: {op}'}), 400

        return jsonify({'result': result, 'events': []})
    except Exception as e:
        return jsonify({'error': str(e), 'events': []}), 500

def _switchback_long(body, name):
    # 64-bit values arrive as decimal strings and are parsed exactly.
    value = body.get(name)
    if not isinstance(value, str) or \
            re.fullmatch(r'[-+]?[0-9]+', value) is None:
        raise ValueError(f'{name} must be a decimal string')
    number = int(value)
    if not -(1 << 63) <= number < (1 << 63):
        raise ValueError(f'{name} is out of the signed 64-bit range')
    return number


def _switchback_call(compute):
    # Answers whenever the assigner exists, independent of the self-test
    # verdict, so a regressed assigner reports its actual outputs.
    if switchback_self_test.assigner() is None:
        return jsonify({'error': 'python3-sdk has no switchback assigner', 'events': []}), 501
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError('request body must be a JSON object')
        cluster_unit = body.get('clusterUnit')
        if not isinstance(cluster_unit, str):
            raise ValueError('clusterUnit must be a string')
        arm_count = body.get('armCount')
        if isinstance(arm_count, bool) or not isinstance(arm_count, int) or \
                arm_count < 2:
            raise ValueError(f'armCount must be an integer of at least 2, '
                             f'got {arm_count!r}')
        result = compute(body, cluster_unit, arm_count)
    except ValueError as e:
        return jsonify({'error': str(e), 'events': []}), 400
    return jsonify({'result': result, 'events': []})


# clusterUnit is the raw R33 cluster key, passed to the SDK unchanged (never
# hashed). See WRAPPER_API_SPEC.md, capability `switchback`.
@app.route('/switchback/assign', methods=['POST'])
def switchback_assign():
    return _switchback_call(lambda body, unit, arms: switchback_self_test.assign(
        unit, _switchback_long(body, 'periodIndex'),
        _switchback_long(body, 'seed'), arms))


@app.route('/switchback/permutation', methods=['POST'])
def switchback_permutation():
    return _switchback_call(
        lambda body, unit, arms: switchback_self_test.permutation(
            unit, _switchback_long(body, 'cycleIndex'),
            _switchback_long(body, 'seed'), arms))


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=3000, debug=False)
