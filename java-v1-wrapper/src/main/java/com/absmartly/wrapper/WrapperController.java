package com.absmartly.wrapper;

import com.absmartly.sdk.*;
import com.absmartly.sdk.ABSmartly;
import com.absmartly.sdk.ABSmartlyConfig;
import com.absmartly.sdk.internal.Buffers;
import com.absmartly.sdk.internal.hashing.Hashing;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.annotation.*;

import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.*;
import java.util.function.Supplier;

@RestController
public class WrapperController {
    private final Map<String, ContextWrapper> contexts = new ConcurrentHashMap<>();
    private final Map<String, com.absmartly.sdk.json.ContextData> payloadStore = new ConcurrentHashMap<>();
    private final ObjectMapper objectMapper = new ObjectMapper();
    private final Map<String, List<Map<String, Object>>> capturedRequests = new ConcurrentHashMap<>();

    private void captureRequest(String payloadId, String method, Map<String, String> headers) {
        Map<String, Object> entry = new HashMap<>();
        entry.put("method", method);
        entry.put("headers", new LinkedHashMap<>(headers));
        capturedRequests.computeIfAbsent(payloadId, k -> Collections.synchronizedList(new ArrayList<>())).add(entry);
    }

    private final SwitchbackFunctions switchback;
    private final java.util.function.Function<String, String> environment;

    public WrapperController() {
        this(SwitchbackFunctions.LINKED);
    }

    WrapperController(SwitchbackFunctions switchback) {
        this(switchback, System::getenv);
    }

    WrapperController(SwitchbackFunctions switchback, java.util.function.Function<String, String> environment) {
        this.switchback = switchback;
        this.environment = environment;
    }

    private String translateEndpoint(String endpoint) {
        if (endpoint == null) return null;
        try {
            java.net.URI uri = new java.net.URI(endpoint);
            String host = uri.getHost();
            if ("localhost".equals(host) || "127.0.0.1".equals(host)) {
                return new java.net.URI(uri.getScheme(), uri.getUserInfo(), "localhost", 3000,
                    uri.getPath(), uri.getQuery(), uri.getFragment()).toString();
            }
        } catch (Exception e) {
        }
        return endpoint;
    }

    /**
     * Unwraps async wrapper exceptions (CompletionException, ExecutionException)
     * so the reported message is
     * the SDK/publisher's own error, not "java.lang.RuntimeException: ...".
     */
    private static Throwable rootCause(Throwable error) {
        Throwable current = error;
        while ((current instanceof java.util.concurrent.CompletionException
                || current instanceof java.util.concurrent.ExecutionException)
            && current.getCause() != null) {
            current = current.getCause();
        }
        return current;
    }

    private String errorMessage(Throwable error) {
        Throwable root = rootCause(error);
        String message = root.getMessage();
        return message != null ? message : root.toString();
    }

    private static Map<String, Object> errorBody(String message, List<Map<String, Object>> events) {
        Map<String, Object> body = new HashMap<>();
        body.put("error", message);
        body.put("events", events);
        return body;
    }

    // A body Spring cannot bind (null, a scalar, malformed JSON) never reaches a handler; without this it
    // answers its own 400, which has no events.
    @ExceptionHandler(HttpMessageNotReadableException.class)
    public ResponseEntity<?> unreadableBody(HttpMessageNotReadableException e) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
            .body(errorBody("the request body must be a JSON object", Collections.emptyList()));
    }

    // The java-sdk commit this wrapper was built from (written by the Dockerfile), so a recording
    // can prove which reference produced it.
    private static final String SDK_COMMIT = readSdkCommit();

    private static String readSdkCommit() {
        try (java.io.InputStream in = WrapperController.class.getResourceAsStream("/sdk-commit.txt")) {
            if (in == null) return null;
            String commit = new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).trim();
            return commit.isEmpty() ? null : commit;
        } catch (java.io.IOException e) {
            return null;
        }
    }

    @GetMapping("/health")
    public Map<String, Object> health() {
        Map<String, Object> response = new HashMap<>();
        response.put("status", "healthy");
        response.put("sdk", "java");
        response.put("version", "1.0.0");
        response.put("sdkCommit", SDK_COMMIT);
        return response;
    }

    @GetMapping("/capabilities")
    public Map<String, Object> capabilities() {
        Map<String, Object> response = new HashMap<>();
        response.put("diagnostics", true);
        response.put("diagnosticsUtf8", true);
        response.put("attrsSeq", false);
        response.put("publishFail", true);
        response.put("variableKeysMap", true);
        response.put("globalCustomFieldKeys", true);
        response.put("getUnits", true);
        response.put("getAttributes", true);
        response.put("readyError", true);
        response.put("numericUnitIds", true);
        response.put("publishThrowsOnFailure", true);
        response.put("trackRejectsNonObjectProperties", true);
        response.put("refreshNoOpOnFailedContext", true);
        response.put("throwsOnMisuse", true);
        response.put("rejectsSettersAfterFinalize", true);
        response.put("singleFinalizeEvent", true);
        response.put("semverNumericOperands", true);
        response.put("sharedVariableKeys", true);
        response.put("clientNoEnvironment", true);
        response.put("clientRejectsBlankApplication", true);
        response.put("clientAcceptsBlankApplication", false);
        response.put("holdouts", HoldoutSelfTest.run());
        response.put("holdout_arms", HoldoutArmsSelfTest.run());
        response.put("switchback", SwitchbackSelfTest.run());
        response.put("integralFloatAttributes", SwitchbackSelfTest.runIntegralFloat());
        response.put("assignmentRules", AssignmentRulesSelfTest.runAssignmentRules());
        response.put("semverOperators", AssignmentRulesSelfTest.runSemverOperators());
        response.put("xAgentHeader", true);
        return response;
    }

    @PostMapping("/diagnostic")
    public ResponseEntity<?> diagnostic(@RequestBody Map<String, Object> request) {
        try {
            String operation = (String) request.get("operation");
            Object value = request.get("value");
            Object result;
            switch (operation) {
                case "hashUnit":
                    result = new String(Hashing.hashUnit(value), java.nio.charset.StandardCharsets.US_ASCII);
                    break;
                case "utf8Bytes": {
                    String text = (String) value;
                    byte[] buffer = new byte[text.length() * 4];
                    int length = Buffers.encodeUTF8(buffer, 0, text);
                    List<Integer> out = new ArrayList<>(length);
                    for (int i = 0; i < length; i++) {
                        out.add(buffer[i] & 0xff);
                    }
                    result = out;
                    break;
                }
                default:
                    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                        .body(errorBody("Unsupported diagnostic operation: " + operation, Collections.emptyList()));
            }

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", Collections.emptyList());
            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(errorBody(errorMessage(e), Collections.emptyList()));
        }
    }

    // clusterUnit is the assigner input (the raw R33 cluster key) and is not hashed; 64-bit
    // values arrive as decimal strings. See WRAPPER_API_SPEC.md, capability `switchback`.
    @PostMapping("/switchback/assign")
    public ResponseEntity<?> switchbackAssign(@RequestBody Map<String, Object> request) {
        return switchbackCall(() -> switchback.assign(stringParam(request, "clusterUnit"),
            longParam(request, "periodIndex"), longParam(request, "seed"), armCountParam(request)));
    }

    @PostMapping("/switchback/permutation")
    public ResponseEntity<?> switchbackPermutation(@RequestBody Map<String, Object> request) {
        return switchbackCall(() -> {
            int[] permutation = switchback.permutation(stringParam(request, "clusterUnit"),
                longParam(request, "cycleIndex"), longParam(request, "seed"), armCountParam(request));
            List<Integer> result = new ArrayList<>(permutation.length);
            for (int arm : permutation) {
                result.add(arm);
            }
            return result;
        });
    }

    // Answers whenever the assigner links, independent of the self-test verdict, so a regressed
    // assigner reports its actual outputs rather than a blanket refusal.
    private ResponseEntity<?> switchbackCall(Supplier<Object> call) {
        if (!switchback.isAvailable()) {
            return ResponseEntity.status(HttpStatus.NOT_IMPLEMENTED)
                .body(errorBody("linked SDK has no switchback assigner", Collections.emptyList()));
        }
        try {
            Map<String, Object> response = new HashMap<>();
            response.put("result", call.get());
            response.put("events", Collections.emptyList());
            return ResponseEntity.ok(response);
        } catch (IllegalArgumentException e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(String.valueOf(e.getMessage()), Collections.emptyList()));
        }
    }

    private static String stringParam(Map<String, Object> request, String name) {
        if (!(request.get(name) instanceof String value)) {
            throw new IllegalArgumentException(name + " must be a string");
        }
        return value;
    }

    private static long longParam(Map<String, Object> request, String name) {
        return Long.parseLong(stringParam(request, name));
    }

    // The 400-on-armCount<2 contract is the wrapper's, so it must not depend on how the linked
    // assigner reacts (a regressed one could return a value or throw something unexpected).
    static final int MAX_SWITCHBACK_ARMS = 1000;

    private static int armCountParam(Map<String, Object> request) {
        int armCount = intParam(request, "armCount");
        // WRAPPER_API_SPEC.md: the same bound in every wrapper, so no request builds a huge permutation.
        if (armCount < 2 || armCount > MAX_SWITCHBACK_ARMS) {
            throw new IllegalArgumentException("armCount must be between 2 and " + MAX_SWITCHBACK_ARMS + ", got " + armCount);
        }
        return armCount;
    }

    private static int intParam(Map<String, Object> request, String name) {
        if (!(request.get(name) instanceof Integer value)) {
            throw new IllegalArgumentException(name + " must be an integer");
        }
        return value;
    }

    @PutMapping("/context_payload/{payloadId}")
    public ResponseEntity<?> storePayload(@PathVariable String payloadId, @RequestBody Map<String, Object> request) {
        try {
            com.absmartly.sdk.json.ContextData contextData = objectMapper.convertValue(
                request.get("data"),
                com.absmartly.sdk.json.ContextData.class
            );

            payloadStore.put(payloadId, contextData);

            Map<String, Object> response = new HashMap<>();
            response.put("success", true);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(errorBody(errorMessage(e), Collections.emptyList()));
        }
    }

    @GetMapping("/context_payload/{payloadId}")
    public ResponseEntity<?> getPayload(
        @PathVariable String payloadId,
        @RequestParam(defaultValue = "0") int throttle
    ) {
        if (throttle > 0) {
            try {
                Thread.sleep(throttle);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }

        com.absmartly.sdk.json.ContextData data = payloadStore.getOrDefault(
            payloadId,
            new com.absmartly.sdk.json.ContextData()
        );

        return ResponseEntity.ok(data);
    }

    @GetMapping("/context_payload/{payloadId}/context")
    public ResponseEntity<?> mockApiContext(@PathVariable String payloadId, @RequestHeader Map<String, String> headers) {
        captureRequest(payloadId, "GET", headers);
        // A never-stored payload id is a missing collector payload: answer 404
        // so the SDK's own fetch fails the context, instead of serving an
        // empty-but-valid payload that would make it silently ready.
        com.absmartly.sdk.json.ContextData data = payloadStore.get(payloadId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Payload not found"));
        }
        return ResponseEntity.ok(data);
    }

    // Mock collector - with publishToEndpoint the SDK publishes PUT {endpoint}/context here.
    @PutMapping("/context_payload/{payloadId}/context")
    public Map<String, Object> mockApiPublish(@PathVariable String payloadId, @RequestHeader Map<String, String> headers) {
        captureRequest(payloadId, "PUT", headers);
        return Collections.emptyMap();
    }

    @GetMapping("/context_payload/{payloadId}/requests")
    public Map<String, Object> capturedRequests(@PathVariable String payloadId) {
        List<Map<String, Object>> requests = capturedRequests.get(payloadId);
        List<Map<String, Object>> snapshot = new ArrayList<>();
        if (requests != null) {
            synchronized (requests) {
                snapshot.addAll(requests);
            }
        }
        return Collections.singletonMap("requests", snapshot);
    }

    @PostMapping("/context")
    public ResponseEntity<?> createContext(@RequestBody Map<String, Object> request) {
        EventCollector createCollector = null;
        try {
            String mode = (String) request.get("mode");
            if ("e2e".equals(mode)) {
                String e2eEndpoint = environment.apply("ABSMARTLY_E2E_ENDPOINT");
                String e2eApiKey = environment.apply("ABSMARTLY_E2E_API_KEY");
                String e2eApplication = environment.apply("ABSMARTLY_E2E_APPLICATION");
                String e2eEnvironment = environment.apply("ABSMARTLY_E2E_ENVIRONMENT");
                if (e2eEndpoint == null || e2eEndpoint.isBlank() || e2eApiKey == null || e2eApiKey.isBlank()
                    || e2eApplication == null || e2eApplication.isBlank()
                    || e2eEnvironment == null || e2eEnvironment.isBlank()) {
                    return ResponseEntity.status(501).body(Collections.singletonMap("error", "e2e mode not configured"));
                }

                @SuppressWarnings("unchecked")
                Map<String, Object> e2eUnits = (Map<String, Object>) request.get("units");
                @SuppressWarnings("unchecked")
                Map<String, Object> e2eAttrs = (Map<String, Object>) request.get("attributes");

                EventCollector e2eCollector = new EventCollector();
                createCollector = e2eCollector;
                ContextConfig e2eContextConfig = ContextConfig.create();
                // Never auto-publish or auto-refresh in e2e mode; the test drives
                // publishing explicitly (SDK default publishDelay is 100ms).
                e2eContextConfig.setPublishDelay(-1);
                e2eContextConfig.setRefreshInterval(0);
                if (e2eUnits != null) {
                    e2eContextConfig.setUnits(e2eUnits);
                }

                ClientConfig e2eClientConfig = ClientConfig.create()
                    .setEndpoint(e2eEndpoint)
                    .setAPIKey(e2eApiKey)
                    .setApplication(e2eApplication)
                    .setEnvironment(e2eEnvironment);
                Client e2eClient = Client.create(e2eClientConfig);
                // Until the registry holds the wrapper, this request owns e2eClient (and the SDK built on it): a
                // failure creating or loading the context releases them as deleteContext would.
                ABSmartly e2eSdk = null;
                Context e2eContext = null;
                ContextWrapper e2eWrapper;
                String e2eContextId;
                try {
                    ABSmartlyConfig e2eSdkConfig = ABSmartlyConfig.create()
                        .setClient(e2eClient)
                        .setContextEventLogger(e2eCollector);
                    e2eSdk = ABSmartly.create(e2eSdkConfig);
                    e2eContext = e2eSdk.createContext(e2eContextConfig);

                    if (e2eAttrs != null) {
                        for (Map.Entry<String, Object> entry : e2eAttrs.entrySet()) {
                            e2eContext.setAttribute(entry.getKey(), entry.getValue());
                        }
                    }

                    e2eContext.waitUntilReady();

                    e2eContextId = "ctx-" + System.currentTimeMillis() + "-" + Math.random();
                    e2eWrapper = new ContextWrapper(e2eContext, e2eCollector, null, null);
                    e2eWrapper.setSdk(e2eSdk);
                    e2eWrapper.setClient(e2eClient);
                } catch (Exception e) {
                    ContextWrapper partial = new ContextWrapper(e2eContext, e2eCollector, null);
                    partial.setSdk(e2eSdk);
                    partial.setClient(e2eClient);
                    partial.closeClient();
                    throw e;
                }
                contexts.put(e2eContextId, e2eWrapper);

                Map<String, Object> e2eResult = new HashMap<>();
                e2eResult.put("contextId", e2eContextId);
                e2eResult.put("ready", e2eContext.isReady());
                e2eResult.put("failed", e2eContext.isFailed());
                e2eResult.put("finalized", e2eContext.isClosed());

                Map<String, Object> e2eResponse = new HashMap<>();
                e2eResponse.put("result", e2eResult);
                e2eResponse.put("events", e2eCollector.getEvents());
                return ResponseEntity.ok(e2eResponse);
            }

            com.absmartly.sdk.json.ContextData contextData = null;
            if (request.containsKey("data")) {
                contextData = objectMapper.convertValue(
                    request.get("data"),
                    com.absmartly.sdk.json.ContextData.class
                );
            }

            String endpoint = (String) request.get("endpoint");

            @SuppressWarnings("unchecked")
            Map<String, Object> units = (Map<String, Object>) request.get("units");

            @SuppressWarnings("unchecked")
            Map<String, Object> options = (Map<String, Object>) request.getOrDefault("options", new HashMap<>());

            // Optional client config (the 2026-11 system-attributes round): a scenario
            // can set the application/environment names so audiences can target them.
            // When the `client` field is omitted, the fixed test-app/test-env defaults
            // keep every pre-2026-11 scenario unchanged. An explicitly supplied
            // application is forwarded as-is so the SDK validates it; only an omitted
            // one falls back to test-app. A blank/absent environment means
            // "no environment configured": a null
            // environment leaves it out of the SDK's evaluation map (buildAttributesMap
            // calls putIfNotEmpty).
            @SuppressWarnings("unchecked")
            Map<String, Object> clientConfigRequest = (Map<String, Object>) request.get("client");
            String clientApplication = "test-app";
            String clientEnvironment = "test-env";
            if (clientConfigRequest != null) {
                if (clientConfigRequest.containsKey("application")) {
                    Object app = clientConfigRequest.get("application");
                    if (!(app instanceof String)) {
                        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                            .body(errorBody("Invalid 'application' in client argument", Collections.emptyList()));
                    }
                    clientApplication = (String) app;
                }
                Object env = clientConfigRequest.get("environment");
                clientEnvironment = (env instanceof String && !((String) env).isEmpty()) ? (String) env : null;
            }

            EventCollector eventCollector = new EventCollector();
            createCollector = eventCollector;

            ContextConfig contextConfig = ContextConfig.create();

            if (units != null) {
                contextConfig.setUnits(units);
            }

            Integer publishDelay = (Integer) options.getOrDefault("publishDelay", -1);
            Integer refreshPeriod = (Integer) options.getOrDefault("refreshPeriod", 0);

            contextConfig.setPublishDelay(publishDelay);
            contextConfig.setRefreshInterval(refreshPeriod);

            Context context = null;
            ABSmartly sdk = null;
            DummyContextDataProvider contextDataProvider = null;

            // Build a client carrying the requested system names once, so every
            // creation path (inline-data, delayed and immediate endpoint) seeds
            // the evaluating context with the same application/environment. The
            // SDK reads these from the config Client independently of the data
            // provider, so a custom/deferred provider must not drop them.
            ClientConfig namedClientConfig = ClientConfig.create()
                .setEndpoint(endpoint != null ? translateEndpoint(endpoint) : "http://localhost")
                .setAPIKey("test-api-key")
                .setApplication(clientApplication)
                .setEnvironment(clientEnvironment != null ? clientEnvironment : "placeholder");
            // When no environment is configured, use a client that reports it as
            // absent so Context leaves `environment` out of the evaluation map
            // (Client.create would reject a null/empty environment outright).
            Client namedClient;
            try {
                namedClient = clientEnvironment != null
                    ? Client.create(namedClientConfig)
                    : new com.absmartly.sdk.NoEnvironmentClient(
                        namedClientConfig,
                        com.absmartly.sdk.DefaultHTTPClient.create(com.absmartly.sdk.DefaultHTTPClientConfig.create()));
            } catch (IllegalArgumentException e) {
                return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                    .body(errorBody(e.getMessage(), Collections.emptyList()));
            }

            // Until the registry holds the wrapper, this request owns namedClient (and any SDK built on it): a
            // failure creating the context (e.g. a blank unit uid) releases them as deleteContext would.
            ContextWrapper wrapper;
            String contextId;
            try {
                // publishToEndpoint: publish through the SDK's own DefaultContextEventHandler
                // (its real HTTP client) to {endpoint}/context.
                boolean publishToEndpoint = Boolean.TRUE.equals(request.get("publishToEndpoint")) && endpoint != null;
                CustomPublisher publisher = new CustomPublisher(eventCollector,
                    publishToEndpoint ? new DefaultContextEventHandler(namedClient) : null);

                if (contextData != null) {
                    // Sync: createContextWith - use dummy data provider, but keep the
                    // configured client so the inline-data context still evaluates
                    // audiences against the requested application/environment.
                    contextDataProvider = new DummyContextDataProvider();
                    ABSmartlyConfig sdkConfig = ABSmartlyConfig.create()
                        .setClient(namedClient)
                        .setContextDataProvider(contextDataProvider)
                        .setContextEventHandler(publisher)
                        .setContextEventLogger(eventCollector);
                    sdk = ABSmartly.create(sdkConfig);
                    context = sdk.createContextWith(contextConfig, contextData);
                } else if (endpoint != null) {
                    // createContext with endpoint: a real SDK Client fetches and
                    // deserializes the payload from <endpoint>/context.
                    Integer payloadThrottle = (Integer) options.getOrDefault("payloadThrottle", 0);

                    Client client = namedClient;

                    if (payloadThrottle > 0) {
                        // Delay the SDK's own fetch; the context stays not-ready until it lands.
                        // Keep .setClient(client) so the delayed context still evaluates
                        // against the configured names: the SDK reads them from the
                        // config client, not from the custom data provider.
                        DeferredContextDataProvider deferredProvider = new DeferredContextDataProvider(
                            new DefaultContextDataProvider(client), payloadThrottle);
                        ABSmartlyConfig sdkConfig = ABSmartlyConfig.create()
                            .setClient(client)
                            .setContextDataProvider(deferredProvider)
                            .setContextEventHandler(publisher)
                            .setContextEventLogger(eventCollector);
                        sdk = ABSmartly.create(sdkConfig);
                        context = sdk.createContext(contextConfig);
                    } else {
                        ABSmartlyConfig sdkConfig = ABSmartlyConfig.create()
                            .setClient(client)
                            .setContextEventHandler(publisher)
                            .setContextEventLogger(eventCollector);
                        sdk = ABSmartly.create(sdkConfig);
                        context = sdk.createContext(contextConfig);
                        context.waitUntilReady();
                        eventCollector.awaitEvent(0, 2000, "ready", "error");
                    }
                } else if (Boolean.TRUE.equals(request.get("failLoad"))) {
                    ContextDataProvider failingProvider = new ContextDataProvider() {
                        @Override
                        public java.util.concurrent.CompletableFuture<com.absmartly.sdk.json.ContextData> getContextData() {
                            java.util.concurrent.CompletableFuture<com.absmartly.sdk.json.ContextData> f = new java.util.concurrent.CompletableFuture<>();
                            f.completeExceptionally(new RuntimeException("Context load failed"));
                            return f;
                        }
                    };
                    ABSmartlyConfig sdkConfig = ABSmartlyConfig.create()
                        .setClient(namedClient)
                        .setContextDataProvider(failingProvider)
                        .setContextEventHandler(publisher)
                        .setContextEventLogger(eventCollector);
                    sdk = ABSmartly.create(sdkConfig);
                    context = sdk.createContext(contextConfig);
                    context.waitUntilReady();
                    eventCollector.awaitEvent(0, 2000, "ready", "error");
                } else {
                    DummyContextDataProvider dataProvider = new DummyContextDataProvider();
                    ABSmartlyConfig sdkConfig = ABSmartlyConfig.create()
                        .setClient(namedClient)
                        .setContextDataProvider(dataProvider)
                        .setContextEventHandler(publisher)
                        .setContextEventLogger(eventCollector);
                    sdk = ABSmartly.create(sdkConfig);
                    context = sdk.createContext(contextConfig);
                }

                contextId = "ctx-" + System.currentTimeMillis() + "-" + Math.random();
                wrapper = new ContextWrapper(context, eventCollector, contextDataProvider, publisher);
                wrapper.setClient(namedClient);
                wrapper.setSdk(sdk);
            } catch (Exception e) {
                ContextWrapper partial = new ContextWrapper(context, eventCollector, contextDataProvider);
                partial.setSdk(sdk);
                partial.setClient(namedClient);
                partial.closeClient();
                throw e;
            }
            contexts.put(contextId, wrapper);

            Map<String, Object> result = new HashMap<>();
            result.put("contextId", contextId);
            result.put("ready", context.isReady());
            result.put("failed", context.isFailed());
            result.put("finalized", context.isClosed());

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            // Return exactly what the SDK emitted through its ContextEventLogger
            // during creation. Never filter, dedupe or synthesize ready/error
            // events: the conformance suite attributes these to the SDK.
            List<Map<String, Object>> createEvents = eventCollector.getEvents();
            response.put("events", createEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(errorBody(errorMessage(e), createCollector != null ? createCollector.getEvents() : Collections.emptyList()));
        }
    }

    @PostMapping("/context/{contextId}/setUnit")
    public ResponseEntity<?> setUnit(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String unitType = (String) request.get("unitType");
            Object uid = request.get("uid");

            if (uid instanceof Number) {
                data.getContext().setUnit(unitType, (Number) uid);
            } else {
                data.getContext().setUnit(unitType, (String) uid);
            }

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/getUnit")
    public ResponseEntity<?> getUnit(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String unitType = (String) request.get("unitType");
            Object result = data.getContext().getUnitValue(unitType);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/attribute")
    public ResponseEntity<?> setAttribute(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String name = (String) request.get("name");
            Object value = request.get("value");

            data.getContext().setAttribute(name, value);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/getAttribute")
    public ResponseEntity<?> getAttribute(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String name = (String) request.get("name");
            Object result = data.getContext().getAttribute(name);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/treatment")
    public ResponseEntity<?> getTreatment(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            int variant = data.getContext().getTreatment(experimentName);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", variant);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/peek")
    public ResponseEntity<?> peekTreatment(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            int variant = data.getContext().peekTreatment(experimentName);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", variant);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/variableValue")
    public ResponseEntity<?> getVariableValue(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String key = (String) request.get("key");
            Object defaultValue = request.get("defaultValue");

            Object result = data.getContext().getVariableValue(key, defaultValue);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/peekVariableValue")
    public ResponseEntity<?> peekVariableValue(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String key = (String) request.get("key");
            Object defaultValue = request.get("defaultValue");

            Object result = data.getContext().peekVariableValue(key, defaultValue);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/track")
    public ResponseEntity<?> track(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String goalName = (String) request.get("goalName");
            Object propertiesObj = request.get("properties");
            Map<String, Object> properties = null;

            if (propertiesObj != null) {
                if (!(propertiesObj instanceof Map)) {
                    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                        .body(errorBody("Goal '" + goalName + "' properties must be of type object.", Collections.emptyList()));
                }
                @SuppressWarnings("unchecked")
                Map<String, Object> propsMap = (Map<String, Object>) propertiesObj;
                properties = propsMap;
            }

            data.getContext().track(goalName, properties);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/override")
    public ResponseEntity<?> setOverride(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            Integer variant = (Integer) request.get("variant");

            data.getContext().setOverride(experimentName, variant);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/customAssignment")
    public ResponseEntity<?> setCustomAssignment(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            Integer variant = (Integer) request.get("variant");

            data.getContext().setCustomAssignment(experimentName, variant);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/customFieldValue")
    public ResponseEntity<?> getCustomFieldValue(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            String fieldName = (String) request.get("fieldName");

            Object result = data.getContext().getCustomFieldValue(experimentName, fieldName);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/variableKeys")
    public ResponseEntity<?> getVariableKeys(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            Map<String, List<String>> keys = data.getContext().getVariableKeys();
            List<String> result = new ArrayList<>(keys.keySet());

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/customFieldKeys")
    public ResponseEntity<?> getCustomFieldKeys(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String[] keys = data.getContext().getCustomFieldKeys();
            List<String> result = Arrays.asList(keys);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/customFieldValueType")
    public ResponseEntity<?> getCustomFieldValueType(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            String fieldName = (String) request.get("fieldName");

            Object valueType = data.getContext().getCustomFieldValueType(experimentName, fieldName);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", valueType);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/setOverride")
    public ResponseEntity<?> setOverrideEndpoint(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            Integer variant = (Integer) request.get("variant");

            data.getContext().setOverride(experimentName, variant);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/setCustomAssignment")
    public ResponseEntity<?> setCustomAssignmentEndpoint(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            String experimentName = (String) request.get("experimentName");
            Integer variant = (Integer) request.get("variant");

            data.getContext().setCustomAssignment(experimentName, variant);

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @GetMapping("/context/{contextId}/pending")
    public ResponseEntity<?> getPendingCount(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        int pendingCount = data.getContext().getPendingCount();

        Map<String, Object> response = new HashMap<>();
        response.put("result", pendingCount);
        response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

        return ResponseEntity.ok(response);
    }

    @GetMapping("/context/{contextId}/isFinalized")
    public ResponseEntity<?> isFinalized(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        Object result = data.getContext().isClosed();
        Map<String, Object> response = new HashMap<>();
        response.put("result", result);
        response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

        return ResponseEntity.ok(response);
    }

    @GetMapping("/context/{contextId}/isReady")
    public ResponseEntity<?> isReady(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        Object result = data.getContext().isReady();
        Map<String, Object> response = new HashMap<>();
        response.put("result", result);
        response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

        return ResponseEntity.ok(response);
    }

    @GetMapping("/context/{contextId}/isFailed")
    public ResponseEntity<?> isFailed(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        Object result = data.getContext().isFailed();
        Map<String, Object> response = new HashMap<>();
        response.put("result", result);
        response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

        return ResponseEntity.ok(response);
    }

    @GetMapping("/context/{contextId}/experiments")
    public ResponseEntity<?> getExperiments(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            List<String> experiments = Arrays.asList(data.getContext().getExperiments());

            Map<String, Object> response = new HashMap<>();
            response.put("result", experiments);
            response.put("events", data.getEventCollector().getNewEvents(eventsBefore));

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/getUnits")
    public ResponseEntity<?> getUnits(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }
        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            Map<String, Object> result = data.getContext().getUnitValues();
            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);
            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);
            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/getAttributes")
    public ResponseEntity<?> getAttributes(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }
        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            Map<String, Object> result = data.getContext().getAttributes();
            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);
            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", newEvents);
            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/readyError")
    public ResponseEntity<?> readyError(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }
        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            Throwable error = data.getContext().readyError();
            Map<String, Object> result = error != null
                ? Map.of("isError", true, "message", error.getMessage() != null ? error.getMessage() : error.toString())
                : null;
            Map<String, Object> response = new HashMap<>();
            response.put("result", result);
            response.put("events", data.getEventCollector().getNewEvents(eventsBefore));
            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/variableKeysMap")
    public ResponseEntity<?> variableKeysMap(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }
        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            Map<String, List<String>> keys = data.getContext().getVariableKeys();
            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);
            Map<String, Object> response = new HashMap<>();
            response.put("result", keys);
            response.put("events", newEvents);
            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/globalCustomFieldKeys")
    public ResponseEntity<?> globalCustomFieldKeys(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }
        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            List<String> keys = Arrays.asList(data.getContext().getCustomFieldKeys());
            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);
            Map<String, Object> response = new HashMap<>();
            response.put("result", keys);
            response.put("events", newEvents);
            return ResponseEntity.ok(response);
        } catch (Exception e) {
            return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/publishFail")
    public ResponseEntity<?> publishFail(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }
        data.setPublishFail(true);
        Map<String, Object> response = new HashMap<>();
        response.put("result", null);
        response.put("events", Collections.emptyList());
        return ResponseEntity.ok(response);
    }

    @PostMapping("/context/{contextId}/publish")
    public ResponseEntity<?> publish(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            data.getContext().publish();

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/refresh")
    public ResponseEntity<?> refresh(
        @PathVariable String contextId,
        @RequestBody Map<String, Object> request
    ) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            if (request.containsKey("newData") && data.getDataProvider() != null) {
                com.absmartly.sdk.json.ContextData newContextData = objectMapper.convertValue(
                    request.get("newData"),
                    com.absmartly.sdk.json.ContextData.class
                );
                data.getDataProvider().setNextData(newContextData);
            }

            boolean wasFailed = data.getContext().isFailed();
            data.getContext().refresh();
            if (!wasFailed) {
                data.getEventCollector().awaitEvent(eventsBefore, 2000, "refresh", "error");
            }

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @PostMapping("/context/{contextId}/finalize")
    public ResponseEntity<?> finalizeContext(@PathVariable String contextId) {
        ContextWrapper data = contexts.get(contextId);
        if (data == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                .body(Collections.singletonMap("error", "Context not found"));
        }

        int eventsBefore = data.getEventCollector().getEvents().size();
        try {
            boolean wasClosed = data.getContext().isClosed();
            data.getContext().close();
            if (!wasClosed) {
                data.getEventCollector().awaitEvent(eventsBefore, 2000, "finalize", "error");
            }

            List<Map<String, Object>> newEvents = data.getEventCollector().getNewEvents(eventsBefore);

            Map<String, Object> response = new HashMap<>();
            response.put("result", null);
            response.put("events", newEvents);

            return ResponseEntity.ok(response);
        } catch (Exception e) {
            e.printStackTrace();
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(errorBody(errorMessage(e), data.getEventCollector().getNewEvents(eventsBefore)));
        }
    }

    @DeleteMapping("/context/{contextId}")
    public ResponseEntity<?> deleteContext(@PathVariable String contextId) {
        ContextWrapper removed = contexts.remove(contextId);
        if (removed != null) {
            // Release the context, SDK-owned scheduler and HTTP client (an Apache async reactor).
            removed.closeClient();
        }

        Map<String, Object> response = new HashMap<>();
        response.put("result", "deleted");

        return ResponseEntity.ok(response);
    }
}
