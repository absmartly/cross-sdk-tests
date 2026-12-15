const express = require('express');
const absmartly = require('@absmartly/javascript-sdk');
const Client = require('@absmartly/javascript-sdk/lib/client').default;

// Optional client config (the 2026-11 system-attributes round): a scenario can set
// the application/environment names on POST /context so audiences can target them.
// When the `client` field is omitted the wrapper keeps the fixed test/test
// defaults, so every pre-2026-11 scenario is unchanged. When it is present, a
// blank/absent environment means "no environment configured": the SDK leaves
// environment out of the evaluation map. The real Client rejects an empty
// environment at construction, so NoEnvironmentClient reports it as absent instead.
class NoEnvironmentClient extends Client {
  getEnvironment() {
    return undefined;
  }
}

function buildSdk(clientConfig, eventCollector, publisher, endpoint) {
  const eventLogger = (ctx, eventName, eventData) => {
    eventCollector.handleEvent(ctx, eventName, eventData);
  };
  let application = 'test';
  let hasEnvironment = true;
  let environment = 'test';
  if (clientConfig != null) {
    // An explicitly provided application is forwarded as-is so the SDK still
    // validates it (e.g. rejects an empty string); only an omitted application
    // falls back to the default, instead of silently repairing a rejected name.
    if (clientConfig.application !== undefined) {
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
// Such a rejection is a 400 (bad request), not a 500.
function isSdkOptionsValidationError(error) {
  return typeof error?.message === 'string' &&
    /^(Invalid|Missing) '.*' in (options|client) argument$/.test(error.message);
}
const sdkUtils = require('@absmartly/javascript-sdk/lib/utils');
const holdoutSelfTest = require('./holdoutSelfTest');
const assignmentRulesSelfTest = require('./assignmentRulesSelfTest');
const sharedVariableKeysSelfTest = require('./sharedVariableKeysSelfTest');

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

let ABSmartlyService = null;
let renderTreatment = null;
let angularServiceAvailable = false;

async function initAngularSDK() {
  try {
    const angularSDK = await import('@absmartly/angular-sdk');
    ABSmartlyService = angularSDK.ABSmartlyService;
    ({ renderTreatment } = await import('./render.mjs'));
    angularServiceAvailable = true;
    console.log('Angular SDK service loaded - routing operations through ABSmartlyService');
  } catch (error) {
    console.error('Angular SDK service unavailable:', error.message);
    throw error;
  }
}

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

const SERVICE_PASSTHROUGH = [
  'customFieldKeys', 'refresh', 'diagnostic'
];

app.get('/health', (req, res) => {
  res.json({
    status: 'healthy',
    sdk: 'angular',
    version: '1.0.0'
  });
});

app.get('/capabilities', async (req, res) => {
  const [holdouts, holdoutArms, assignmentRules, semverOperators, sharedVariableKeys] = await Promise.all([
    holdoutSelfTest.runHoldouts(),
    holdoutSelfTest.runHoldoutArms(),
    assignmentRulesSelfTest.runAssignmentRules(),
    assignmentRulesSelfTest.runSemverOperators(),
    sharedVariableKeysSelfTest.runSharedVariableKeys(),
  ]);
  res.json({diagnosticsUtf8: true,
    holdouts,
    holdout_arms: holdoutArms,
    assignmentRules,
    semverOperators,
    sharedVariableKeys,
    diagnostics: true,
    attrsSeq: true,
    isWrapper: true,
    wrapsSDK: 'javascript',
    angularServiceAvailable,
    passThroughOperations: SERVICE_PASSTHROUGH,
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
    xAgentHeader: true
  });
});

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

function createService(context) {
  if (!ABSmartlyService) {
    throw new Error('Angular SDK service is not initialized');
  }
  try {
    const dummyConfig = {
      endpoint: 'http://dummy', apiKey: 'dummy',
      environment: 'test', application: 'test', units: {}
    };
    return new ABSmartlyService(dummyConfig, context);
  } catch (error) {
    throw new Error(`Failed to create ABSmartlyService instance: ${error.message}`);
  }
}

app.post('/context', async (req, res) => {
  try {
    if (req.body.mode === "e2e") {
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
      const context = e2eSdk.createContext(contextConfig, e2eOptions);
      await context.ready();

      if (req.body.attributes) {
        for (const [key, value] of Object.entries(req.body.attributes)) {
          context.attribute(key, value);
        }
      }

      const service = createService(context);
      contexts.set(contextId, { context, service, eventCollector, customPublisher });

      return res.json({
        result: { contextId, ready: context.isReady(), failed: context.isFailed(), finalized: context.isFinalized() },
        events: eventCollector.events
      });
    }

    let { data, endpoint, units, options } = req.body;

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

    const service = createService(context);
    contexts.set(contextId, { context, service, eventCollector, customPublisher });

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
    const status = isSdkOptionsValidationError(error) ? 400 : 500;
    res.status(status).json({ error: error.message, type: error.constructor.name, events: [] });
  }
});

// Renders the SDK's <abs-treatment> and reads which variant template it put in
// the DOM. While the context is not ready the component renders its loading
// template and performs no SDK read, so the SDK is asked directly for its own
// not-ready error.
async function renderedVariant(context, service, experimentName, peek) {
  const experiment = context.isReady()
    ? (context.data().experiments ?? []).find((e) => e.name === experimentName)
    : undefined;
  const { html, errors } = await renderTreatment(service, experimentName, peek, experiment?.variants.length);
  if (errors.length > 0) throw errors[0];
  if (html.includes('data-error')) {
    throw new Error(`Angular SDK <abs-treatment> rendered its error template for "${experimentName}"`);
  }
  if (html.includes('data-loading')) {
    if (context.isReady()) {
      throw new Error('Angular SDK <abs-treatment> rendered its loading template for a ready context');
    }
    return peek ? context.peek(experimentName) : context.treatment(experimentName);
  }
  if (html.includes('data-unmatched')) {
    throw new Error(`Angular SDK <abs-treatment> assigned a variant outside the ${experimentName} experiment's variants`);
  }
  const rendered = [...html.matchAll(/data-variant="(\d+)"/g)].map((m) => Number(m[1]));
  if (rendered.length !== 1) {
    throw new Error(`Angular SDK <abs-treatment> rendered ${rendered.length} variant templates (expected exactly 1): [${rendered.join(', ')}]`);
  }
  return rendered[0];
}

for (const [route, peek] of [['treatment', false], ['peek', true]]) {
  app.post(`/context/:contextId/${route}`, async (req, res) => {
    const data = contexts.get(req.params.contextId);
    if (!data) return res.status(404).json({ error: 'Context not found' });

    const { context, service } = data;
    try {
      const variant = await renderedVariant(context, service, req.body.experimentName, peek);
      res.json({ result: variant });
    } catch (error) {
      res.status(400).json({ error: error.message });
    }
  });
}

app.post('/context/:contextId/track', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    service.track(req.body.goalName, req.body.properties);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/attribute', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    service.attribute(req.body.name, req.body.value);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/getAttribute', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const result = service.getAttribute(req.body.name);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: result ?? null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/setAttributes', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const attributes = req.body.attributes || {};
    service.attributes(attributes);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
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

app.post('/context/:contextId/setUnits', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const units = req.body.units || {};
    for (const [unitType, uid] of Object.entries(units)) {
      context.unit(unitType, uid);
    }
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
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

app.post('/context/:contextId/variableValue', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const value = service.variableValue(req.body.key, req.body.defaultValue);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: value, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/peekVariableValue', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const value = service.peekVariableValue(req.body.key, req.body.defaultValue);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: value, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/override', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service } = data;

  try {
    service.override(req.body.experimentName, req.body.variant);
    res.json({ result: null });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/customAssignment', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service } = data;

  try {
    service.customAssignment(req.body.experimentName, req.body.variant);
    res.json({ result: null });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/customFieldValue', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const value = service.customFieldValue(req.body.experimentName, req.body.fieldName);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: value, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/variableKeys', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const keys = service.variableKeys();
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

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const valueType = service.customFieldValueType(req.body.experimentName, req.body.fieldName);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: valueType, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.get('/context/:contextId/pending', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { service, context } = data;
  const result = service.pending();
  res.json({ result });
});

app.get('/context/:contextId/isFinalized', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { service, context } = data;
  const result = service.isFinalized();
  res.json({ result });
});

app.get('/context/:contextId/isReady', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { service, context } = data;
  const result = service.isReady();
  res.json({ result });
});

app.get('/context/:contextId/isFailed', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { service, context } = data;
  const result = service.isFailed();
  res.json({ result });
});

app.get('/context/:contextId/experiments', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });


  try {
    const { service, context } = data;
    const experiments = service.experiments();
    res.json({ result: experiments });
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

  data.customPublisher._shouldFail = true;
  res.json({ result: null });
});

app.post('/context/:contextId/publish', async (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    await service.publish();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(500).json({ error: error.message });
  }
});

app.post('/context/:contextId/refresh', async (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    // Public SDK API: ABSmartlyService.refresh() -> context.refresh(), which
    // re-fetches through the SDK's data provider (the wrapper's mock
    // /context_payload endpoint, updated by the orchestrator beforehand).
    await service.refresh();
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

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    await service.finalize();
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    console.error('Finalize error:', error);
    res.status(500).json({ error: error.message, stack: error.stack });
  }
});

app.post('/context/:contextId/setUnit', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    service.setUnit(req.body.unitType, req.body.uid);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/getUnit', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    const result = service.getUnit(req.body.unitType);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: result ?? null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/setOverride', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    service.override(req.body.experimentName, req.body.variant);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
  }
});

app.post('/context/:contextId/setCustomAssignment', (req, res) => {
  const data = contexts.get(req.params.contextId);
  if (!data) return res.status(404).json({ error: 'Context not found' });

  const { context, service, eventCollector } = data;
  const eventsBefore = eventCollector.events.length;

  try {
    service.customAssignment(req.body.experimentName, req.body.variant);
    const newEvents = eventCollector.events.slice(eventsBefore);
    res.json({ result: null, events: newEvents });
  } catch (error) {
    res.status(400).json({ error: error.message });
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

const PORT = process.env.PORT || 3000;

initAngularSDK().then(() => {
  app.listen(PORT, '0.0.0.0', () => {
    console.log(`Angular SDK wrapper listening on port ${PORT}`);
  });
}).catch((error) => {
  console.error('Failed to initialize Angular SDK wrapper:', error.message);
  process.exit(1);
});
