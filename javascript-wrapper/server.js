const express = require('express');
const absmartly = require('@absmartly/javascript-sdk');
const Client = require('@absmartly/javascript-sdk/lib/client').default;
const sdkUtils = require('@absmartly/javascript-sdk/lib/utils');
const holdoutSelfTest = require('./holdoutSelfTest');
const assignmentRulesSelfTest = require('./assignmentRulesSelfTest');
const switchbackSelfTest = require('./switchbackSelfTest');
const sharedVariableKeysSelfTest = require('./sharedVariableKeysSelfTest');

// Default client config for a test context. A scenario can override the
// application/environment names through the optional `client` field on
// POST /context (the 2026-11 system-attributes round), including the
// "no environment configured" case (client.environment omitted).
const DEFAULT_APPLICATION = 'test';
const DEFAULT_ENVIRONMENT = 'test';

// The real Client rejects an empty environment at construction, so for the
// "no environment configured" case we subclass it to report the environment as
// absent while still constructing with a placeholder. Audiences then see no
// `environment` key, exactly as the SDK intends.
class NoEnvironmentClient extends Client {
  getEnvironment() {
    return undefined;
  }
}

// Build an SDK with the requested client application/environment. When `client`
// is omitted entirely the wrapper uses its own defaults, so every pre-2026-11
// scenario is unaffected. When `client` is present, an explicitly provided
// application is used as-is so the SDK still validates it (e.g. rejects an empty
// string) — only an omitted application falls back to the default. The
// environment is used only when it is a non-empty string; an absent/blank
// environment means "no environment configured" (the spec treats a blank
// environment as valid, unlike a blank application).
function buildSdk(clientConfig, eventCollector, publisher, endpoint) {
  const eventLogger = (ctx, eventName, eventData) => {
    eventCollector.handleEvent(ctx, eventName, eventData);
  };
  let application = DEFAULT_APPLICATION;
  let hasEnvironment = true;
  let environment = DEFAULT_ENVIRONMENT;
  if (clientConfig != null) {
    if (clientConfig.application !== undefined) {
      // Explicitly provided: do not silently repair a rejected name. An empty
      // or otherwise invalid value is forwarded so the real SDK rejects it,
      // instead of masking the error behind the default application.
      if (typeof clientConfig.application !== 'string') {
        throw new Error("Invalid 'application' in client argument");
      }
      application = clientConfig.application;
    }
    hasEnvironment =
      typeof clientConfig.environment === 'string' && clientConfig.environment.length > 0;
    environment = hasEnvironment ? clientConfig.environment : undefined;
  }
  if (hasEnvironment) {
    return new absmartly.SDK({
      endpoint: endpoint || 'http://dummy',
      apiKey: 'dummy',
      application,
      environment,
      eventLogger,
      publisher,
    });
  }
  // Build the options through the SDK itself so its client option extraction
  // (agent included) applies, then re-create that client reporting no environment.
  const options = {
    endpoint: endpoint || 'http://dummy',
    apiKey: 'dummy',
    application,
    environment: 'placeholder',
  };
  const agent = new absmartly.SDK(options).getClient().getAgent();
  const client = new NoEnvironmentClient({ ...options, agent });
  return new absmartly.SDK({ client, eventLogger, publisher });
}

// The SDK's Client constructor rejects invalid configuration with
// `Invalid '<key>' in options argument` / `Missing '<key>' in options argument`.
// Such a rejection is a 400 (bad request), not a 500: the caller sent invalid
// client configuration that the SDK legitimately refuses.
function isSdkOptionsValidationError(error) {
  return typeof error?.message === 'string' &&
    /^(Invalid|Missing) '.*' in (options|client) argument$/.test(error.message);
}

process.on('uncaughtException', (err) => {
  console.error('Uncaught Exception:', err);
});

process.on('unhandledRejection', (reason, promise) => {
  console.error('Unhandled Rejection at:', promise, 'reason:', reason);
});

const app = express();
app.use(express.json());

app.use('/context/:contextId', (req, res, next) => {
  const entry = contexts.get(req.params.contextId);
  if (!entry) return next();
  const eventsBefore = entry.eventCollector.events.length;
  const json = res.json.bind(res);
  res.json = (body) => {
    if (body && typeof body === 'object' && !Array.isArray(body)) {
      body = { ...body, events: entry.eventCollector.events.slice(eventsBefore) };
    }
    return json(body);
  };
  next();
});

class EventCollector {
  constructor() {
    this.events = [];
  }

  handleEvent(context, eventName, data) {
    this.events.push({
      type: eventName,
      data: data !== undefined ? JSON.parse(JSON.stringify(data)) : undefined,
      timestamp: Date.now()
    });
  }
}

// Test contexts have no collector, so a publish succeeds without sending
// anything. e2e contexts pass forwardToSdk so the publish goes through the
// SDK's own ContextPublisher (real HTTP to the collector). Either way,
// /publishFail arms a one-shot failure of the next publish.
class CustomPublisher extends absmartly.ContextPublisher {
  constructor(eventCollector, { forwardToSdk = false } = {}) {
    super();
    this.eventCollector = eventCollector;
    this._shouldFail = false;
    this._forwardToSdk = forwardToSdk;
  }

  publish(request, sdk, context, requestOptions) {
    if (this._shouldFail) {
      this._shouldFail = false;
      return Promise.reject(new Error('Publish failed'));
    }
    if (this._forwardToSdk) {
      return super.publish(request, sdk, context, requestOptions);
    }
    return Promise.resolve();
  }
}

const contexts = new Map();
const payloadStore = {};

function normalizeAsyncEndpoint(endpoint) {
  if (!endpoint) return endpoint;
  try {
    const url = new URL(endpoint);
    if (url.pathname.startsWith('/context_payload/')) {
      url.hostname = '127.0.0.1';
      url.port = '3000';
      return url.toString();
    }
  } catch (error) {
    // Fallback to regex replacement below.
  }
  return endpoint.replace(/localhost:\d+/, '127.0.0.1:3000');
}

app.get('/health', (req, res) => {
  res.json({
    status: 'healthy',
    sdk: 'javascript',
    version: '1.0.0'
  });
});

app.get('/capabilities', async (req, res) => {
  const [holdouts, holdoutArms, assignmentRules, semverOperators, switchback, sharedVariableKeys] = await Promise.all([
    holdoutSelfTest.runHoldouts(),
    holdoutSelfTest.runHoldoutArms(),
    assignmentRulesSelfTest.runAssignmentRules(),
    assignmentRulesSelfTest.runSemverOperators(),
    switchbackSelfTest.runSwitchback(),
    sharedVariableKeysSelfTest.runSharedVariableKeys(),
  ]);

  res.json({diagnosticsUtf8: true,

    diagnostics: true,
    attrsSeq: true,
    publishFail: true,
    variableKeysMap: true,
    globalCustomFieldKeys: true,
    getUnits: true,
    getAttributes: true,
    readyError: true,
    numericUnitIds: true,
    publishThrowsOnFailure: true,
    trackRejectsNonObjectProperties: true,
    refreshNoOpOnFailedContext: true,
    throwsOnMisuse: true,
    rejectsSettersAfterFinalize: true,
    singleFinalizeEvent: true,
    semverNumericOperands: true,
    clientNoEnvironment: true,
    clientRejectsBlankApplication: true,
    clientAcceptsBlankApplication: false,
    // javascript-sdk >= 1.14.1 sends X-Agent: absmartly-javascript-sdk/<version>.
    xAgentHeader: true,
    holdouts,
    holdout_arms: holdoutArms,
    assignmentRules,
    semverOperators,
    switchback,
    sharedVariableKeys,
    // JavaScript parses 3.0 as 3, so a cluster attribute of 3.0 keys "3" (owner decision 2026-11-17).
    integralFloatAttributes: false
  });
});

// Store context payload for async retrieval
app.put('/context_payload/:payloadId', (req, res) => {
  payloadStore[req.params.payloadId] = req.body.data || { experiments: [] };
  res.json({ success: true });
});

app.get('/context_payload/:payloadId', (req, res) => {
  const throttle = parseInt(req.query.throttle || '0');
  const data = payloadStore[req.params.payloadId] || { experiments: [] };

  setTimeout(() => {
    res.json(data);
  }, throttle);
});

const capturedRequests = {};

function captureRequest(req) {
  const list = capturedRequests[req.params.payloadId] || (capturedRequests[req.params.payloadId] = []);
  list.push({ method: req.method, headers: req.headers });
}

// Mock ABsmartly API - SDK calls GET /context_payload/{payloadId}/context?application=...&environment=...
app.get('/context_payload/:payloadId/context', (req, res) => {
  captureRequest(req);
  const data = payloadStore[req.params.payloadId] || { experiments: [] };
  res.json(data);
});

// Mock collector - with publishToEndpoint the SDK publishes PUT {endpoint}/context here.
app.put('/context_payload/:payloadId/context', (req, res) => {
  captureRequest(req);
  res.json({});
});

app.get('/context_payload/:payloadId/requests', (req, res) => {
  res.json({ requests: capturedRequests[req.params.payloadId] || [] });
});

// Validate the entire batch before creating a context or tracking any goals.
function validatePreReadyGoals(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return 'Request body must be an object';
  }
  if (!Object.prototype.hasOwnProperty.call(body, 'preReadyGoals')) return null;
  if (body.mode !== 'e2e') return 'preReadyGoals is only supported in e2e mode';
  if (!Array.isArray(body.preReadyGoals)) return 'preReadyGoals must be a list';
  for (const goal of body.preReadyGoals) {
    if (!goal || typeof goal !== 'object' || Array.isArray(goal) ||
        typeof goal.goalName !== 'string' || !goal.goalName.trim() ||
        Object.keys(goal).some(key => key !== 'goalName' && key !== 'properties')) {
      return 'Each preReadyGoals entry must contain a non-empty goalName and optional properties';
    }
    if (Object.prototype.hasOwnProperty.call(goal, 'properties') &&
        (!goal.properties || typeof goal.properties !== 'object' || Array.isArray(goal.properties))) {
      return 'preReadyGoals properties must be an object';
    }
  }
  return null;
}

app.post('/context', async (req, res) => {
  try {
    const validationError = validatePreReadyGoals(req.body);
    if (validationError) return res.status(400).json({ error: validationError, events: [] });
    if (req.body.mode === "e2e") {
      for (const key of ['units', 'attributes', 'options']) {
        if (Object.prototype.hasOwnProperty.call(req.body, key) &&
            (!req.body[key] || typeof req.body[key] !== 'object' || Array.isArray(req.body[key]))) {
          return res.status(400).json({ error: `${key} must be an object`, events: [] });
        }
      }
      const e2eEndpoint = process.env.ABSMARTLY_E2E_ENDPOINT;
      const e2eApiKey = process.env.ABSMARTLY_E2E_API_KEY;
      const e2eApp = process.env.ABSMARTLY_E2E_APPLICATION || "e2e-tests";
      const e2eEnv = process.env.ABSMARTLY_E2E_ENVIRONMENT || "production";

      if (!e2eEndpoint || !e2eApiKey) {
        return res.status(501).json({ error: "e2e mode not configured" });
      }

      const contextId = `ctx-${Date.now()}-${Math.random()}`;
      const eventCollector = new EventCollector();

      const customPublisher = new CustomPublisher(eventCollector, { forwardToSdk: true });
      const e2eSdk = new absmartly.SDK({
        endpoint: e2eEndpoint,
        apiKey: e2eApiKey,
        application: e2eApp,
        environment: e2eEnv,
        eventLogger: (ctx, eventName, eventData) => {
          eventCollector.handleEvent(ctx, eventName, eventData);
        },
        publisher: customPublisher
      });

      const contextConfig = { units: req.body.units || {} };
      const e2eOptions = { ...(req.body.options || {}), publishDelay: -1, refreshPeriod: 0 };
      let context;
      const preReadyTracked = Object.prototype.hasOwnProperty.call(req.body, 'preReadyGoals');
      if (preReadyTracked) {
        // Use the SDK's normal createContext/provider/client path, but hold the
        // provider's real client request until all tracks have been made.
        let releaseFetch;
        const deferredData = new Promise((resolve, reject) => { releaseFetch = { resolve, reject }; });
        let released = false;
        const gatedProvider = {
          getContextData(sdk, requestOptions) {
            if (released) return sdk.getClient().getContext(requestOptions);
            gatedProvider.request = () => {
              released = true;
              return sdk.getClient().getContext(requestOptions).then(releaseFetch.resolve, releaseFetch.reject);
            };
            return deferredData;
          }
        };
        e2eSdk.setContextDataProvider(gatedProvider);
        context = e2eSdk.createContext(contextConfig, e2eOptions);
        if (context.isReady() !== false) throw new Error('Expected a not-ready context before tracking');
        for (const goal of req.body.preReadyGoals) {
          // Measure the SDK itself immediately before every track; never spoof readiness.
          if (context.isReady() !== false) throw new Error('Context became ready before tracking');
          context.track(goal.goalName, goal.properties);
        }
        // Release the provider's real Client.getContext request only after tracking.
        gatedProvider.request();
      } else {
        context = e2eSdk.createContext(contextConfig, e2eOptions);
      }
      await context.ready();

      if (req.body.attributes) {
        for (const [key, value] of Object.entries(req.body.attributes)) {
          context.attribute(key, value);
        }
      }

      contexts.set(contextId, { context, eventCollector, customPublisher });

      return res.json({
        result: {
          contextId, ready: context.isReady(), failed: context.isFailed(), finalized: context.isFinalized(),
          ...(preReadyTracked ? { preReadyTracked: true } : {})
        },
        events: eventCollector.events
      });
    }

    let { data, endpoint, units, options } = req.body;

    units = units || {};

    if (endpoint) {
      endpoint = normalizeAsyncEndpoint(endpoint);
    }

    const contextId = `ctx-${Date.now()}-${Math.random()}`;

    const eventCollector = new EventCollector();
    // publishToEndpoint: publish through the SDK's own publisher to {endpoint}/context.
    const customPublisher = new CustomPublisher(eventCollector, {
      forwardToSdk: Boolean(req.body.publishToEndpoint && endpoint)
    });

    const sdk = buildSdk(req.body.client, eventCollector, customPublisher, endpoint);

    let context;
    const payloadThrottle = options?.payloadThrottle || 0;
    const failLoad = req.body.failLoad || false;

    if (data) {
      context = sdk.createContextWith(
        { units },
        data,
        { ...options, publishDelay: -1, refreshPeriod: 0 }
      );
    } else if (failLoad) {
      const failedData = Promise.reject(new Error('Context load failed'));
      failedData.catch(() => {});
      context = sdk.createContextWith(
        { units },
        failedData,
        { ...options, publishDelay: -1, refreshPeriod: 0 }
      );
      await context.ready();
    } else if (payloadThrottle > 0 && endpoint) {
      const deferredData = new Promise((resolve, reject) => {
        setTimeout(() => {
          fetch(endpoint)
            .then(r => { if (!r.ok) throw new Error('payload fetch HTTP ' + r.status); return r.json(); })
            .then(resolve)
            .catch(reject);
        }, payloadThrottle);
      });
      context = sdk.createContextWith(
        { units },
        deferredData,
        { ...options, publishDelay: -1, refreshPeriod: 0 }
      );
    } else {
      context = sdk.createContext(
        { units },
        { ...options, publishDelay: -1, refreshPeriod: 0 }
      );
      await context.ready();
    }

    contexts.set(contextId, { context, eventCollector, customPublisher });

    res.json({
      result: {
        contextId,
        ready: context.isReady(),
        failed: context.isFailed(),
        finalized: context.isFinalized()
      },
      events: eventCollector.events
    });
  } catch (error) {
    console.error('Context creation error:', error);
    // Invalid client configuration the SDK rejects is a 400, not a 500: the
    // caller sent bad input (e.g. an empty application), not a server fault.
    const status = isSdkOptionsValidationError(error) ? 400 : 500;
    res.status(status).json({ error: error.message, type: error.constructor.name, events: [] });
  }
});

app.post('/context/:contextId/setUnit', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    context.unit(req.body.unitType, req.body.uid);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/getUnit', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const result = context.getUnit(req.body.unitType);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: result ?? null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/attribute', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    context.attribute(req.body.name, req.body.value);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/getAttribute', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const result = context.getAttribute(req.body.name);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: result ?? null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/treatment', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;


  try {
    const variant = context.treatment(req.body.experimentName);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: variant, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/peek', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const variant = context.peek(req.body.experimentName);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: variant, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/variableValue', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const value = context.variableValue(req.body.key, req.body.defaultValue);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: value, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/peekVariableValue', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const value = context.peekVariableValue(req.body.key, req.body.defaultValue);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: value, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/track', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    context.track(req.body.goalName, req.body.properties);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/override', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context } = data;

  try {
    context.override(req.body.experimentName, req.body.variant);
    res.json({ result: null });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/customAssignment', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context } = data;

  try {
    context.customAssignment(req.body.experimentName, req.body.variant);
    res.json({ result: null });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/setOverride', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    context.override(req.body.experimentName, req.body.variant);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/setCustomAssignment', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    context.customAssignment(req.body.experimentName, req.body.variant);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/customFieldValue', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const value = context.customFieldValue(req.body.experimentName, req.body.fieldName);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: value, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/variableKeys', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const keys = context.variableKeys();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: Object.keys(keys), events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/customFieldKeys', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const keys = context.customFieldKeys();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: keys, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/customFieldValueType', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const valueType = context.customFieldValueType(req.body.experimentName, req.body.fieldName);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: valueType, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.get('/context/:contextId/pending', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  res.json({ result: data.context.pending() });
});

app.get('/context/:contextId/isFinalized', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  res.json({ result: data.context.isFinalized() });
});

app.get('/context/:contextId/isReady', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  res.json({ result: data.context.isReady() });
});

app.get('/context/:contextId/isFailed', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  res.json({ result: data.context.isFailed() });
});

app.get('/context/:contextId/experiments', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });


  try {
    const experiments = data.context.experiments();
    res.json({ result: experiments });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/getUnits', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const result = context.getUnits();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/getAttributes', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const result = context.getAttributes();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/readyError', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const error = context.readyError();
    const result = error ? { isError: true, message: error.message || String(error) } : null;
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/variableKeysMap', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const keys = context.variableKeys();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: keys, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/globalCustomFieldKeys', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const keys = context.customFieldKeys();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: keys, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/publishFail', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  data.publishFail = true;
  data.customPublisher._shouldFail = true;
  res.json({ result: null });
});

app.post('/context/:contextId/publish', async (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    await context.publish();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(500).json({ error: error.message });
  }
});

app.post('/context/:contextId/refresh', async (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    // Public SDK API: context.refresh() re-fetches through the SDK's data
    // provider (the wrapper's mock /context_payload endpoint, which the
    // orchestrator updates before calling this) and rejects on failure.
    await context.refresh();
  } catch (error) {
    const newEvents = eventCollector.events.slice(eventsBefore);
    return res.status(500).json({ error: error.message, events: newEvents });
  }

  const newEvents = eventCollector.events.slice(eventsBefore);
  res.json({ result: null, events: newEvents });
});

app.post('/context/:contextId/finalize', async (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    await context.finalize();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    console.error('Finalize error:', error);
    res.status(500).json({ error: error.message, stack: error.stack });
  }
});

app.delete('/context/:contextId', (req, res) => {
  contexts.delete(req.params.contextId);
  res.json({ result: 'deleted' });
});

app.post('/diagnostic', (req, res) => {
  try {
    const body = req.body || {};
    const op = body.operation;
    let result;

    switch (op) {
      case 'hashUnit':
        result = sdkUtils.hashUnit(body.value);
        break;
      case 'utf8Bytes': {
        const input = body.value == null ? '' : String(body.value);
        result = Array.from(sdkUtils.stringToUint8Array(input));
        break;
      }
      default:
        return res.status(400).json({ error: `Unsupported diagnostic operation: ${op}` });
    }

    res.json({ result, events: [] });
  } catch (error) {
    res.status(500).json({ error: error.message });
  }
});

// The switchback pure functions (WRAPPER_API_SPEC.md, capability `switchback`). The 64-bit fields are
// decimal strings, passed to the SDK unparsed so they are never read through a double. They answer
// whenever the SDK has the functions, independent of the self-test verdict.
function switchbackCall(res, exportName, call) {
  const functions = switchbackSelfTest.loadFunctions();
  if (functions == null || typeof functions[exportName] !== 'function') {
    return res.status(501).json({ error: `linked SDK has no switchback ${exportName}`, events: [] });
  }
  try {
    return res.json({ result: call(functions[exportName]), events: [] });
  } catch (error) {
    return res.status(400).json({ error: error.message, events: [] });
  }
}

const MAX_SWITCHBACK_ARMS = 1000;

function switchbackParams(body, indexName) {
  const request = body || {};
  for (const name of ['clusterUnit', indexName, 'seed']) {
    if (typeof request[name] !== 'string') throw new Error(`${name} must be a string`);
  }
  // WRAPPER_API_SPEC.md: the same bound in every wrapper, so no request builds a huge permutation. A
  // JSON 3.0 parses as 3 here, as the spec allows.
  if (!Number.isInteger(request.armCount) || request.armCount < 2 || request.armCount > MAX_SWITCHBACK_ARMS) {
    throw new Error(`armCount must be an integer between 2 and ${MAX_SWITCHBACK_ARMS}`);
  }
  return [request.clusterUnit, request[indexName], request.seed, request.armCount];
}

app.post('/switchback/assign', (req, res) =>
  switchbackCall(res, 'assignSwitchback', (assign) => assign(...switchbackParams(req.body, 'periodIndex'))));

app.post('/switchback/permutation', (req, res) =>
  switchbackCall(res, 'switchbackPermutation', (permutation) =>
    permutation(...switchbackParams(req.body, 'cycleIndex'))));

// Errors raised outside a handler, such as a body express.json() rejects, use the same envelope.
app.use((error, req, res, next) => {
  if (res.headersSent) return next(error);
  return res.status(error.status || 500).json({ error: error.message, events: [] });
});

const PORT = process.env.PORT || 3000;
app.listen(PORT, '0.0.0.0', () => {
  console.log(`JavaScript SDK wrapper listening on port ${PORT}`);
});
