use axum::extract::rejection::JsonRejection;
use axum::{
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode},
    response::IntoResponse,
    routing::{delete, get, post, put},
    Json, Router,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tower_http::cors::CorsLayer;
use uuid::Uuid;

use absmartly::{
    utils, Client, Context, ContextData, ContextOptions, ContextPublisher, PublishParams,
};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::OnceLock;

mod holdout_self_test;
mod switchback_self_test;

/// The behavioural self-test behind a capability, run once on first use. Each app has its own, so tests can replace it.
struct SelfTest {
    run: fn() -> bool,
    passed: OnceLock<bool>,
}

impl SelfTest {
    fn new(run: fn() -> bool) -> Self {
        Self { run, passed: OnceLock::new() }
    }

    fn passed(&self) -> bool {
        *self.passed.get_or_init(self.run)
    }
}

/// Fails the next publish once when armed by /publishFail. Otherwise, in e2e
/// mode it sends through the SDK's own `ABsmartly::publish` (same request and
/// headers as the SDK's default publisher, blocking on the multi-thread
/// runtime the same way), as it does for a mock-endpoint context created with
/// publishToEndpoint; otherwise in mock mode there is no collector, so it
/// delivers nothing.
struct ArmablePublisher {
    fail_next: Arc<AtomicBool>,
    sdk: Option<Arc<Client>>,
}

impl ContextPublisher for ArmablePublisher {
    fn publish(&self, params: &PublishParams) -> Result<(), String> {
        if self.fail_next.swap(false, Ordering::SeqCst) {
            return Err("Publish failed".to_string());
        }
        match &self.sdk {
            Some(sdk) => tokio::task::block_in_place(|| {
                tokio::runtime::Handle::current().block_on(sdk.publish(params))
            })
            .map_err(|e| format!("Publish failed: {}", e)),
            None => Ok(()),
        }
    }
}

fn logging_options(ec: &Arc<EventCollector>) -> ContextOptions {
    let ec = ec.clone();
    ContextOptions {
        publish_delay: -1,
        refresh_period: 0,
        event_logger: Some(Arc::new(move |_ctx: &Context, name: &str, data: Option<Value>| ec.push(name, data))),
    }
}

/// SDK pointed at a mock collector endpoint (e.g. `/context_payload/{id}`);
/// the SDK appends `/context` and fetches it itself. Compressed context
/// fetches are opt-in in rust-sdk (`accept_compressed`, default off since
/// 0.3.1); the harness enables them so the context-fetch compression
/// capabilities and scenarios exercise the SDK's gzip and Brotli path.
fn mock_endpoint_sdk(endpoint: &str, application: &str, environment: &str) -> Result<Client, absmartly::Error> {
    Client::builder()
        .endpoint(endpoint)
        .api_key("test-key")
        .application(application)
        .environment(environment)
        .retries(1)
        .accept_compressed(true)
        .build()
}

/// The application and environment names for a context's client, from the optional
/// `client` field on POST /context. Defaults keep every pre-2026-11 scenario
/// unchanged. An explicitly supplied application is forwarded as-is so the SDK
/// validates it; only an omitted one falls back to the default. A non-string one
/// is rejected (Err).
fn client_names(client: &Option<ClientConfigRequest>) -> Result<(String, String), &'static str> {
    let application = match client.as_ref().and_then(|c| c.application.as_ref()) {
        None => "test-app".to_string(),
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err("Invalid 'application' in client argument"),
    };
    let environment = match client {
        None => "test-env".to_string(),
        Some(c) => match c.environment.as_ref().filter(|s| !s.is_empty()) {
            Some(env) => env.clone(),
            None => return Err("client.environment is required by rust-sdk; no-environment contexts are not supported"),
        },
    };
    Ok((application, environment))
}

/// Keeps a present-but-null `application` distinct from an absent one.
fn present_value<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<Value>, D::Error> {
    Value::deserialize(d).map(Some)
}

/// The SDK's own client-construction error as a 400.
fn sdk_config_error(e: absmartly::Error) -> axum::response::Response {
    (StatusCode::BAD_REQUEST, Json(json!({"error": e.to_string(), "events": []}))).into_response()
}

/// Refresh fetcher for a context resolved outside `create_context` (the
/// throttled path). It fetches through the SDK's own client, as the fetcher
/// the SDK installs in `create_context` does.
fn sdk_data_fetcher(sdk: Arc<Client>) -> absmartly::context::DataFetcher {
    Box::new(move || {
        tokio::task::block_in_place(|| {
            tokio::runtime::Handle::current().block_on(async {
                sdk.create_context(HashMap::<String, Value>::new(), None)
                    .await
                    .map_err(|e| format!("Refresh fetch failed: {}", e))
                    .and_then(|c| c.data().map(|d| d.clone()))
            })
        })
    })
}

type HandlerError = (StatusCode, Json<Value>);

fn err_with_events(status: StatusCode, e: impl ToString, ec: &EventCollector, since: usize) -> HandlerError {
    (status, Json(json!({"error": e.to_string(), "events": ec.get_events_since(since)})))
}

fn now_millis() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

fn translate_endpoint(endpoint: &str) -> String {
    let mut translated = endpoint.to_string();
    for prefix in ["localhost:", "127.0.0.1:"] {
        if let Some(start) = translated.find(prefix) {
            let port_start = start + prefix.len();
            let port_end = translated[port_start..]
                .find('/')
                .map(|i| port_start + i)
                .unwrap_or(translated.len());
            if translated[port_start..port_end]
                .chars()
                .all(|c| c.is_ascii_digit())
            {
                translated.replace_range(start..port_end, "127.0.0.1:3000");
                break;
            }
        }
    }
    translated
}

#[derive(Clone, Serialize, Deserialize)]
struct Event {
    #[serde(rename = "type")]
    event_type: String,
    data: Option<Value>,
    timestamp: i64,
}

struct EventCollector {
    events: Mutex<Vec<Event>>,
}

impl EventCollector {
    fn new() -> Self {
        Self {
            events: Mutex::new(Vec::new()),
        }
    }

    fn push(&self, event_type: &str, data: Option<Value>) {
        let mut events = self.events.lock().unwrap();
        events.push(Event {
            event_type: event_type.to_string(),
            data,
            timestamp: now_millis(),
        });
    }

    fn get_events_since(&self, index: usize) -> Vec<Event> {
        let events = self.events.lock().unwrap();
        events[index..].to_vec()
    }

    fn len(&self) -> usize {
        self.events.lock().unwrap().len()
    }
}

struct ContextData_ {
    context: Mutex<Context>,
    event_collector: Arc<EventCollector>,
    publish_fail: Arc<AtomicBool>,
    /// The context's data comes from an endpoint the SDK fetches (mock
    /// collector or e2e), so /refresh re-fetches through the SDK.
    fetches_from_endpoint: bool,
}

struct AppState {
    contexts: RwLock<HashMap<String, Arc<ContextData_>>>,
    payloads: RwLock<HashMap<String, ContextData>>,
    captured_requests: Mutex<HashMap<String, Vec<Value>>>,
    switchback: SelfTest,
    holdouts: SelfTest,
    holdout_arms: SelfTest,
    shared_variable_keys: SelfTest,
}

impl AppState {
    fn new() -> Self {
        Self {
            contexts: RwLock::new(HashMap::new()),
            payloads: RwLock::new(HashMap::new()),
            captured_requests: Mutex::new(HashMap::new()),
            switchback: SelfTest::new(switchback_self_test::run),
            holdouts: SelfTest::new(holdout_self_test::run_holdouts),
            holdout_arms: SelfTest::new(holdout_self_test::run_holdout_arms),
            shared_variable_keys: SelfTest::new(holdout_self_test::run_shared_variable_keys),
        }
    }
}

#[derive(Serialize)]
struct ApiResponse {
    result: Value,
    events: Vec<Event>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

#[derive(Deserialize)]
struct CreateContextRequest {
    data: Option<ContextData>,
    endpoint: Option<String>,
    units: HashMap<String, Value>,
    #[serde(default)]
    options: Option<HashMap<String, Value>>,
    #[serde(default, rename = "failLoad")]
    fail_load: bool,
    #[serde(default)]
    mode: Option<String>,
    #[serde(default)]
    attributes: Option<HashMap<String, Value>>,
    #[serde(default)]
    client: Option<ClientConfigRequest>,
    /// Publish through the SDK's own publisher to PUT {endpoint}/context.
    #[serde(default, rename = "publishToEndpoint")]
    publish_to_endpoint: bool,
}

/// Optional client config (the 2026-11 system-attributes round): a scenario can set
/// the application/environment names so audiences can target them. rust-sdk requires
/// a non-empty environment, so the no-environment case (clientNoEnvironment) is a
/// reviewed exception and SKIPs.
#[derive(Deserialize)]
struct ClientConfigRequest {
    #[serde(default, deserialize_with = "present_value")]
    application: Option<Value>,
    #[serde(default)]
    environment: Option<String>,
}

#[derive(Serialize)]
struct CreateContextResponse {
    #[serde(rename = "contextId")]
    context_id: String,
    ready: bool,
    failed: bool,
    finalized: bool,
}

#[derive(Deserialize)]
struct SetUnitRequest {
    #[serde(rename = "unitType")]
    unit_type: String,
    uid: Value,
}

#[derive(Deserialize)]
struct GetUnitRequest {
    #[serde(rename = "unitType")]
    unit_type: String,
}

#[derive(Deserialize)]
struct SetAttributeRequest {
    name: String,
    value: Value,
}

#[derive(Deserialize)]
struct GetAttributeRequest {
    name: String,
}

#[derive(Deserialize)]
struct TreatmentRequest {
    #[serde(rename = "experimentName")]
    experiment_name: String,
}

#[derive(Deserialize)]
struct VariableValueRequest {
    key: String,
    #[serde(rename = "defaultValue")]
    default_value: Value,
}

#[derive(Deserialize)]
struct TrackRequest {
    #[serde(rename = "goalName")]
    goal_name: String,
    properties: Option<Value>,
}

#[derive(Deserialize)]
struct OverrideRequest {
    #[serde(rename = "experimentName")]
    experiment_name: String,
    variant: i32,
}

#[derive(Deserialize)]
struct CustomFieldValueRequest {
    #[serde(rename = "experimentName")]
    experiment_name: String,
    #[serde(rename = "fieldName")]
    field_name: String,
}

#[derive(Deserialize)]
struct RefreshRequest {
    #[serde(rename = "newData", default)]
    new_data: Option<ContextData>,
}

#[derive(Deserialize)]
struct StorePayloadRequest {
    data: ContextData,
}

#[derive(Deserialize)]
struct DiagnosticRequest {
    operation: String,
    value: Option<Value>,
}

async fn health_handler() -> impl IntoResponse {
    Json(json!({
        "status": "healthy",
        "sdk": "rust",
        "version": "0.1.0"
    }))
}

async fn capabilities_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    Json(json!({"diagnostics": true,
        "diagnosticsUtf8": true,
        "attrsSeq": false,
        "publishFail": true,
        "variableKeysMap": true,
        "globalCustomFieldKeys": true,
        "getUnits": true,
        "getAttributes": true,
        "readyError": true,
        "numericUnitIds": true,
        "publishThrowsOnFailure": true,
        "trackRejectsNonObjectProperties": true,
        "refreshNoOpOnFailedContext": true,
        "throwsOnMisuse": true,
        "rejectsSettersAfterFinalize": true,
        "singleFinalizeEvent": true,
        "semverNumericOperands": true,
        "assignmentRules": true,
        "semverOperators": true,
        "xAgentHeader": true,
        "clientRejectsBlankApplication": true,
        "clientAcceptsBlankApplication": false,
        "holdouts": tokio::task::block_in_place(|| state.holdouts.passed()),
        "holdout_arms": tokio::task::block_in_place(|| state.holdout_arms.passed()),
        "sharedVariableKeys": tokio::task::block_in_place(|| state.shared_variable_keys.passed()),
        "switchback": tokio::task::block_in_place(|| state.switchback.passed()),
        // The switchback battery checks that a 3.0 attribute keys no cluster (switchback_self_test.rs).
        "integralFloatAttributes": tokio::task::block_in_place(|| state.switchback.passed())
    }))
}

/// A signed 64-bit request field, sent as a decimal string and parsed exactly.
fn i64_param(req: &Value, name: &str) -> Result<i64, String> {
    req.get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("{} must be a decimal string", name))?
        .parse::<i64>()
        .map_err(|_| format!("{} must be a signed 64-bit decimal string", name))
}

fn switchback_params(req: &Value, index: &str) -> Result<(String, i64, i64, usize), String> {
    let cluster_unit = req
        .get("clusterUnit")
        .and_then(Value::as_str)
        .ok_or("clusterUnit must be a string")?
        .to_string();
    let arm_count = req
        .get("armCount")
        .and_then(Value::as_u64)
        .filter(|n| (2..=i32::MAX as u64).contains(n))
        .and_then(|n| usize::try_from(n).ok())
        .ok_or("armCount must be an integer from 2 to 2147483647")?;
    Ok((cluster_unit, i64_param(req, index)?, i64_param(req, "seed")?, arm_count))
}

fn switchback_response(result: Result<Value, String>) -> axum::response::Response {
    match result {
        Ok(result) => Json(json!({"result": result, "events": []})).into_response(),
        Err(e) => (StatusCode::BAD_REQUEST, Json(json!({"error": e, "events": []}))).into_response(),
    }
}

async fn switchback_assign_handler(body: Result<Json<Value>, JsonRejection>) -> axum::response::Response {
    let req = match body {
        Ok(Json(req)) => req,
        Err(e) => return switchback_response(Err(format!("invalid JSON body: {}", e.body_text()))),
    };
    switchback_response(switchback_params(&req, "periodIndex").and_then(|(unit, period, seed, arms)| {
        absmartly::switchback::assign_switchback(&unit, period, seed, arms)
            .map(|v| json!(v))
            .ok_or_else(|| "armCount must be at least 2".to_string())
    }))
}

async fn switchback_permutation_handler(body: Result<Json<Value>, JsonRejection>) -> axum::response::Response {
    let req = match body {
        Ok(Json(req)) => req,
        Err(e) => return switchback_response(Err(format!("invalid JSON body: {}", e.body_text()))),
    };
    switchback_response(switchback_params(&req, "cycleIndex").and_then(|(unit, cycle, seed, arms)| {
        absmartly::switchback::fisher_yates_permutation(arms, absmartly::switchback::base_hash(&unit, cycle, seed))
            .map(|p| json!(p))
            .ok_or_else(|| "armCount must be at least 2".to_string())
    }))
}

async fn diagnostic_handler(
    Json(req): Json<DiagnosticRequest>,
) -> Result<impl IntoResponse, (StatusCode, Json<Value>)> {
    let value = req.value.unwrap_or(Value::Null);
    let result = match req.operation.as_str() {
        "hashUnit" => match utils::hash_unit_value(&value) {
            Some(hash) => Value::String(hash),
            None => {
                return Err((
                    StatusCode::BAD_REQUEST,
                    Json(json!({ "error": "hashUnit takes a string or a number", "events": [] })),
                ))
            }
        },
        "utf8Bytes" => {
            let input = value.as_str().map(|s| s.to_string()).unwrap_or_else(|| value.to_string());
            json!(utils::utf8_bytes(&input))
        }
        _ => {
            return Err((
                StatusCode::BAD_REQUEST,
                Json(json!({ "error": format!("Unsupported diagnostic operation: {}", req.operation), "events": [] })),
            ))
        }
    };

    Ok(Json(ApiResponse {
        result,
        events: vec![],
        error: None,
    }))
}

async fn store_payload_handler(
    State(state): State<Arc<AppState>>,
    Path(payload_id): Path<String>,
    Json(req): Json<StorePayloadRequest>,
) -> impl IntoResponse {
    let mut payloads = state.payloads.write().unwrap();
    payloads.insert(payload_id, req.data);

    Json(json!({ "success": true }))
}

async fn get_payload_handler(
    State(state): State<Arc<AppState>>,
    Path(payload_id): Path<String>,
    axum::extract::Query(query): axum::extract::Query<HashMap<String, String>>,
) -> impl IntoResponse {
    let throttle_ms = query.get("throttle").and_then(|t| t.parse::<u64>().ok()).unwrap_or(0);
    if throttle_ms > 0 {
        tokio::time::sleep(Duration::from_millis(throttle_ms)).await;
    }
    let data = state.payloads.read().unwrap().get(&payload_id).cloned();
    match data {
        Some(data) => Json(data).into_response(),
        None => (StatusCode::NOT_FOUND, Json(json!({"error": "payload not found"}))).into_response(),
    }
}

/// Records a request served by a payload's mock collector endpoint: the method
/// and every header as received (non-UTF-8 values are decoded lossily).
fn capture_request(state: &AppState, payload_id: &str, method: &Method, headers: &HeaderMap) {
    let mut recorded = serde_json::Map::new();
    for name in headers.keys() {
        let values: Vec<Value> = headers
            .get_all(name)
            .iter()
            .map(|v| Value::String(String::from_utf8_lossy(v.as_bytes()).into_owned()))
            .collect();
        recorded.insert(name.as_str().to_string(), Value::Array(values));
    }
    state
        .captured_requests
        .lock()
        .unwrap()
        .entry(payload_id.to_string())
        .or_default()
        .push(json!({"method": method.as_str(), "headers": recorded}));
}

// Mock ABsmartly API - SDK calls GET /context_payload/{payloadId}/context?application=...&environment=...
async fn mock_api_context_handler(
    State(state): State<Arc<AppState>>,
    Path(payload_id): Path<String>,
    method: Method,
    headers: HeaderMap,
) -> impl IntoResponse {
    capture_request(&state, &payload_id, &method, &headers);
    let payloads = state.payloads.read().unwrap();
    match payloads.get(&payload_id).cloned() {
        Some(data) => Json(data).into_response(),
        None => (StatusCode::NOT_FOUND, Json(json!({"error": "payload not found"}))).into_response(),
    }
}

// Mock collector - with publishToEndpoint the SDK publishes PUT {endpoint}/context here.
async fn mock_api_publish_handler(
    State(state): State<Arc<AppState>>,
    Path(payload_id): Path<String>,
    method: Method,
    headers: HeaderMap,
) -> impl IntoResponse {
    capture_request(&state, &payload_id, &method, &headers);
    Json(json!({}))
}

async fn captured_requests_handler(
    State(state): State<Arc<AppState>>,
    Path(payload_id): Path<String>,
) -> impl IntoResponse {
    let requests = state.captured_requests.lock().unwrap().get(&payload_id).cloned().unwrap_or_default();
    Json(json!({ "requests": requests }))
}

async fn create_context_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<CreateContextRequest>,
) -> impl IntoResponse {
    if req.mode.as_deref() == Some("e2e") {
        let e2e_endpoint = std::env::var("ABSMARTLY_E2E_ENDPOINT").unwrap_or_default();
        let e2e_api_key = std::env::var("ABSMARTLY_E2E_API_KEY").unwrap_or_default();
        let e2e_app = std::env::var("ABSMARTLY_E2E_APPLICATION").unwrap_or_default();
        let e2e_env = std::env::var("ABSMARTLY_E2E_ENVIRONMENT").unwrap_or_default();

        if e2e_endpoint.is_empty() || e2e_api_key.is_empty() || e2e_app.is_empty() || e2e_env.is_empty() {
            return (
                StatusCode::NOT_IMPLEMENTED,
                Json(json!({"error": "e2e mode not configured"})),
            ).into_response();
        }

        let context_id = format!("ctx-{}", Uuid::new_v4());
        let event_collector = Arc::new(EventCollector::new());

        let units: HashMap<String, Value> = req.units.clone();

        // Same defaults as Client::new, with compressed context fetches on
        // (see mock_endpoint_sdk), so the e2e lane fetches through them too.
        let sdk = match Client::builder()
            .endpoint(&e2e_endpoint)
            .api_key(&e2e_api_key)
            .application(&e2e_app)
            .environment(&e2e_env)
            .accept_compressed(true)
            .build()
        {
            Ok(s) => Arc::new(s),
            Err(e) => {
                return (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    Json(json!({"error": format!("Failed to create SDK: {}", e), "events": []})),
                ).into_response();
            }
        };

        // create_context returns Err on load failure; surface the real SDK
        // error rather than fabricating a failed context.
        let mut context = match sdk.create_context(units.clone(), Some(logging_options(&event_collector))).await {
            Ok(ctx) => ctx,
            Err(e) => {
                return (
                    StatusCode::BAD_GATEWAY,
                    Json(json!({"error": format!("{}", e), "events": event_collector.get_events_since(0)})),
                ).into_response();
            }
        };
        let ready = context.is_ready();
        let failed = context.is_failed();

        if let Some(attributes) = &req.attributes {
            for (name, value) in attributes {
                let _ = context.set_attribute(name, value.clone());
            }
        }

        let publish_fail = Arc::new(AtomicBool::new(false));
        context.set_publisher(Box::new(ArmablePublisher {
            fail_next: publish_fail.clone(),
            sdk: Some(sdk.clone()),
        }));

        let finalized = context.is_finalized();

        let context_data = Arc::new(ContextData_ {
            context: Mutex::new(context),
            event_collector: event_collector.clone(),
            publish_fail,
            fetches_from_endpoint: true,
        });

        let mut contexts = state.contexts.write().unwrap();
        contexts.insert(context_id.clone(), context_data);

        let events = event_collector.get_events_since(0);

        return Json(ApiResponse {
            result: serde_json::to_value(CreateContextResponse {
                context_id,
                ready,
                failed,
                finalized,
            })
            .unwrap(),
            events,
            error: None,
        })
        .into_response();
    }

    let context_id = format!("ctx-{}", Uuid::new_v4());
    let event_collector = Arc::new(EventCollector::new());

    let units: HashMap<String, Value> = req.units.clone();

    let payload_throttle_ms = req.options.as_ref()
        .and_then(|opts| opts.get("payloadThrottle"))
        .and_then(|v| v.as_u64())
        .unwrap_or(0);

    let fetches_from_endpoint = req.data.is_none() && req.endpoint.is_some();

    let (client_application, client_environment) = match client_names(&req.client) {
        Ok(names) => names,
        Err(msg) => {
            return (StatusCode::BAD_REQUEST, Json(json!({"error": msg, "events": []}))).into_response();
        }
    };

    // publishToEndpoint: publish through the SDK's own client to {endpoint}/context.
    // Set below when the endpoint path builds that client.
    let mut endpoint_publisher_sdk: Option<Arc<Client>> = None;

    let (mut context, ready, failed) = if let Some(data) = req.data {
        // Honour the requested client config: seed the inline-data context with
        // the same application/environment the endpoint path uses, so a strict
        // audience on either configured name matches here too (WRAPPER_API_SPEC
        // promises client config in both create modes).
        let sdk = match Client::new("http://dummy", "test-key", &client_application, &client_environment) {
            Ok(sdk) => sdk,
            Err(e) => return sdk_config_error(e),
        };
        let ctx = sdk.create_context_with(units, data, Some(logging_options(&event_collector)));
        let (ready, failed) = (ctx.is_ready(), ctx.is_failed());
        (ctx, ready, failed)
    } else if let Some(endpoint) = req.endpoint {
        let translated_endpoint = translate_endpoint(&endpoint);
        // The SDK fetches `{endpoint}/context` itself in both the throttled and
        // the immediate path. The mock collector route answers 404 for an
        // unknown payload, so a missing payload fails the context (with
        // ready_error and an `error` event) instead of loading as empty data.
        let sdk = match mock_endpoint_sdk(&translated_endpoint, &client_application, &client_environment) {
            Ok(sdk) => Arc::new(sdk),
            Err(e) => return sdk_config_error(e),
        };

        if payload_throttle_ms > 0 {
            // The context exists (not ready) before its data arrives, so calls
            // made meanwhile (e.g. track before ready) land on this context.
            let mut ctx = Context::new_loading_with_options(logging_options(&event_collector));
            // Seed the configured system names on the context that will actually
            // evaluate the fetched data. `become_ready(data)` below does not carry
            // over the temporary fetching context's names, so without this the
            // delayed path would misassign configured-name audiences (finding 2).
            ctx.set_system_attributes(Some(&client_application), Some(&client_environment));
            for (unit_type, uid) in &units {
                if let Err(e) = ctx.set_unit(unit_type, uid.clone()) {
                    return err_with_events(StatusCode::BAD_REQUEST, e, &event_collector, 0).into_response();
                }
            }
            let publish_fail = Arc::new(AtomicBool::new(false));
            ctx.set_publisher(Box::new(ArmablePublisher {
                fail_next: publish_fail.clone(),
                sdk: req.publish_to_endpoint.then(|| sdk.clone()),
            }));
            ctx.set_data_fetcher(sdk_data_fetcher(sdk.clone()));

            let (ready, failed, finalized) = (ctx.is_ready(), ctx.is_failed(), ctx.is_finalized());
            let context_data = Arc::new(ContextData_ {
                context: Mutex::new(ctx),
                event_collector: event_collector.clone(),
                publish_fail,
                fetches_from_endpoint: true,
            });

            {
                let mut contexts = state.contexts.write().unwrap();
                contexts.insert(context_id.clone(), context_data.clone());
            }

            let context_data_clone = context_data.clone();
            let throttle_delay = payload_throttle_ms;

            tokio::spawn(async move {
                tokio::time::sleep(Duration::from_millis(throttle_delay)).await;

                // Fetch through the SDK's own client. The temporary context is
                // only a carrier for the fetched data: the stored context
                // already holds the units and the event logger, and resolving
                // it below emits the single `ready`/`error` event.
                let fetched = sdk
                    .create_context(HashMap::<String, String>::new(), None)
                    .await
                    .map_err(|e| e.to_string())
                    .and_then(|c| c.data().map(|d| d.clone()));
                let mut context = context_data_clone.context.lock().unwrap();
                match fetched {
                    Ok(data) => context.become_ready(data),
                    Err(e) => {
                        tracing::warn!("deferred context fetch failed: {}", e);
                        context.become_failed_with_error(e.to_string());
                    }
                }
            });

            let events = event_collector.get_events_since(0);

            return Json(ApiResponse {
                result: serde_json::to_value(CreateContextResponse {
                    context_id,
                    ready,
                    failed,
                    finalized,
                })
                .unwrap(),
                events,
                error: None,
            })
            .into_response();
        } else {
            if req.publish_to_endpoint {
                endpoint_publisher_sdk = Some(sdk.clone());
            }
            let ctx = sdk.create_context_or_failed(units, Some(logging_options(&event_collector))).await;
            let (ready, failed) = (ctx.is_ready(), ctx.is_failed());
            (ctx, ready, failed)
        }
    } else if req.fail_load {
        let sdk = match Client::builder()
            .endpoint("http://127.0.0.1:1")
            .api_key("test-key").application(&client_application).environment(&client_environment)
            .retries(1).build() {
            Ok(sdk) => sdk,
            Err(e) => return sdk_config_error(e),
        };
        let ctx = sdk.create_context_or_failed(units, Some(logging_options(&event_collector))).await;
        let (ready, failed) = (ctx.is_ready(), ctx.is_failed());
        (ctx, ready, failed)
    } else {
        let sdk = match Client::new("http://dummy", "test-key", &client_application, &client_environment) {
            Ok(sdk) => sdk,
            Err(e) => return sdk_config_error(e),
        };
        let ctx = sdk.create_context_with(units, ContextData::default(), Some(logging_options(&event_collector)));
        let (ready, failed) = (ctx.is_ready(), ctx.is_failed());
        (ctx, ready, failed)
    };

    let publish_fail = Arc::new(AtomicBool::new(false));
    context.set_publisher(Box::new(ArmablePublisher { fail_next: publish_fail.clone(), sdk: endpoint_publisher_sdk }));

    let finalized = context.is_finalized();

    let context_data = Arc::new(ContextData_ {
        context: Mutex::new(context),
        event_collector: event_collector.clone(),
        publish_fail,
        fetches_from_endpoint,
    });

    let mut contexts = state.contexts.write().unwrap();
    contexts.insert(context_id.clone(), context_data);

    let events = event_collector.get_events_since(0);

    Json(ApiResponse {
        result: serde_json::to_value(CreateContextResponse {
            context_id,
            ready,
            failed,
            finalized,
        })
        .unwrap(),
        events,
        error: None,
    })
    .into_response()
}

fn get_context(
    state: &Arc<AppState>,
    context_id: &str,
) -> Result<Arc<ContextData_>, (StatusCode, Json<Value>)> {
    let contexts = state.contexts.read().unwrap();
    contexts.get(context_id).cloned().ok_or_else(|| {
        (
            StatusCode::NOT_FOUND,
            Json(json!({"error": "context not found", "events": []})),
        )
    })
}

type HandlerResult = Result<Json<ApiResponse>, HandlerError>;

fn with_context(
    state: &Arc<AppState>,
    context_id: &str,
    error_status: StatusCode,
    call: impl FnOnce(&mut Context) -> Result<Value, String>,
) -> HandlerResult {
    let ctx_data = get_context(state, context_id)?;
    let events_before = ctx_data.event_collector.len();
    // SDK calls are synchronous and may block (refresh/publish do HTTP, which
    // in mock mode hits this same server). block_in_place hands this worker's
    // queued tasks to other workers first; otherwise a task parked here (e.g.
    // the one serving the SDK's own fetch) stalls until the SDK times out.
    let outcome = tokio::task::block_in_place(|| {
        let mut context = ctx_data.context.lock().unwrap();
        call(&mut context)
    });
    match outcome {
        Ok(result) => Ok(Json(ApiResponse {
            result,
            events: ctx_data.event_collector.get_events_since(events_before),
            error: None,
        })),
        Err(e) => Err(err_with_events(error_status, e, &ctx_data.event_collector, events_before)),
    }
}

fn to_json<T: Serialize>(value: T) -> Value {
    serde_json::to_value(value).unwrap_or(Value::Null)
}

const BAD: StatusCode = StatusCode::BAD_REQUEST;

async fn set_unit_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<SetUnitRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.set_unit(&req.unit_type, req.uid).map(|_| Value::Null))
}

async fn get_unit_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<GetUnitRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(c.get_unit(&req.unit_type).cloned().unwrap_or(Value::Null)))
}

async fn set_attribute_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<SetAttributeRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.set_attribute(&req.name, req.value).map(|_| Value::Null))
}

async fn get_attribute_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<GetAttributeRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(c.get_attribute(&req.name).cloned().unwrap_or(Value::Null)))
}

async fn treatment_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<TreatmentRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.treatment(&req.experiment_name).map(|v| json!(v)))
}

async fn peek_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<TreatmentRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.peek(&req.experiment_name).map(|v| json!(v)))
}

async fn variable_value_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<VariableValueRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.variable_value(&req.key, req.default_value))
}

async fn peek_variable_value_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<VariableValueRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.peek_variable_value(&req.key, req.default_value))
}

async fn track_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<TrackRequest>,
) -> HandlerResult {
    let properties = req.properties.unwrap_or(Value::Null);
    with_context(&state, &context_id, BAD, |c| c.track(&req.goal_name, properties).map(|_| Value::Null))
}

async fn override_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<OverrideRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.set_override(&req.experiment_name, req.variant).map(|_| Value::Null))
}

async fn custom_assignment_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<OverrideRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| {
        c.set_custom_assignment(&req.experiment_name, req.variant).map(|_| Value::Null)
    })
}

async fn custom_field_value_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<CustomFieldValueRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| {
        c.custom_field_value(&req.experiment_name, &req.field_name).map(|v| v.unwrap_or(Value::Null))
    })
}

async fn variable_keys_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| {
        c.variable_keys().map(|keys| to_json(keys.keys().cloned().collect::<Vec<String>>()))
    })
}

async fn custom_field_keys_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.custom_field_keys().map(to_json))
}

#[derive(Deserialize)]
struct CustomFieldValueTypeRequest {
    #[serde(rename = "experimentName")]
    experiment_name: String,
    #[serde(rename = "fieldName")]
    field_name: String,
}

async fn custom_field_value_type_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    Json(req): Json<CustomFieldValueTypeRequest>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| {
        c.custom_field_value_type(&req.experiment_name, &req.field_name).map(to_json)
    })
}

async fn pending_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(json!(c.pending())))
}

async fn is_finalized_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(json!(c.is_finalized())))
}

async fn is_ready_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(json!(c.is_ready())))
}

async fn is_failed_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(json!(c.is_failed())))
}

async fn experiments_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.experiments().map(to_json))
}

async fn get_units_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(to_json(c.get_units())))
}

async fn get_attributes_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| Ok(to_json(c.get_attributes())))
}

async fn ready_error_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| {
        Ok(c.ready_error()
            .map(|e| json!({"isError": true, "message": e.clone()}))
            .unwrap_or(Value::Null))
    })
}

async fn variable_keys_map_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.variable_keys().map(to_json))
}

async fn global_custom_field_keys_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
) -> HandlerResult {
    with_context(&state, &context_id, BAD, |c| c.custom_field_keys().map(to_json))
}

async fn publish_fail_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    let ctx_data = get_context(&state, &context_id)?;
    ctx_data.publish_fail.store(true, Ordering::SeqCst);
    Ok(Json(ApiResponse { result: Value::Null, events: vec![], error: None }))
}

// Context::publish hands the event to the context's ArmablePublisher (which
// delivers nothing in mock mode and sends via the SDK's ABsmartly::publish in
// e2e mode and with publishToEndpoint; the SDK's PUT comes back to this server,
// which with_context's block_in_place keeps serving).
async fn publish_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, StatusCode::INTERNAL_SERVER_ERROR, |c| c.publish().map(|_| Value::Null))
}

// Endpoint-backed contexts re-fetch through the SDK's own data fetcher (the
// orchestrator has already stored the new payload at the endpoint), as the JS
// wrapper does. Contexts created from inline data have no endpoint, so the
// supplied newData goes through the SDK's refresh_with.
async fn refresh_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
    body: axum::body::Bytes,
) -> HandlerResult {
    let ctx_data = get_context(&state, &context_id)?;
    let req: RefreshRequest = if body.iter().all(|b| b.is_ascii_whitespace()) {
        RefreshRequest { new_data: None }
    } else {
        serde_json::from_slice(&body).map_err(|e| {
            (BAD, Json(json!({"error": format!("Invalid refresh body: {}", e), "events": []})))
        })?
    };
    let fetches = ctx_data.fetches_from_endpoint;
    with_context(&state, &context_id, StatusCode::INTERNAL_SERVER_ERROR, |c| {
        match (fetches, req.new_data) {
            (false, Some(new_data)) => c.try_refresh_with(new_data),
            _ => c.refresh(),
        }
        .map(|_| Value::Null)
    })
}

async fn finalize_handler(State(state): State<Arc<AppState>>, Path(context_id): Path<String>) -> HandlerResult {
    with_context(&state, &context_id, StatusCode::INTERNAL_SERVER_ERROR, |c| c.finalize().map(|_| Value::Null))
}

async fn delete_context_handler(
    State(state): State<Arc<AppState>>,
    Path(context_id): Path<String>,
) -> impl IntoResponse {
    let mut contexts = state.contexts.write().unwrap();
    contexts.remove(&context_id);

    Json(json!({ "result": "deleted" }))
}

fn app(state: Arc<AppState>) -> Router {
    Router::new()
        .route("/health", get(health_handler))
        .route("/capabilities", get(capabilities_handler))
        .route("/diagnostic", post(diagnostic_handler))
        .route("/switchback/assign", post(switchback_assign_handler))
        .route("/switchback/permutation", post(switchback_permutation_handler))
        .route("/context_payload/{payloadId}", put(store_payload_handler).get(get_payload_handler))
        .route("/context_payload/{payloadId}/context", get(mock_api_context_handler).put(mock_api_publish_handler))
        .route("/context_payload/{payloadId}/requests", get(captured_requests_handler))
        .route("/context", post(create_context_handler))
        .route("/context/{contextId}/setUnit", post(set_unit_handler))
        .route("/context/{contextId}/getUnit", post(get_unit_handler))
        .route("/context/{contextId}/attribute", post(set_attribute_handler))
        .route("/context/{contextId}/getAttribute", post(get_attribute_handler))
        .route("/context/{contextId}/treatment", post(treatment_handler))
        .route("/context/{contextId}/peek", post(peek_handler))
        .route("/context/{contextId}/variableValue", post(variable_value_handler))
        .route("/context/{contextId}/peekVariableValue", post(peek_variable_value_handler))
        .route("/context/{contextId}/track", post(track_handler))
        .route("/context/{contextId}/override", post(override_handler))
        .route("/context/{contextId}/customAssignment", post(custom_assignment_handler))
        .route("/context/{contextId}/customFieldValue", post(custom_field_value_handler))
        .route("/context/{contextId}/variableKeys", post(variable_keys_handler))
        .route("/context/{contextId}/customFieldKeys", post(custom_field_keys_handler))
        .route("/context/{contextId}/customFieldValueType", post(custom_field_value_type_handler))
        .route("/context/{contextId}/setOverride", post(override_handler))
        .route("/context/{contextId}/setCustomAssignment", post(custom_assignment_handler))
        .route("/context/{contextId}/pending", get(pending_handler))
        .route("/context/{contextId}/isFinalized", get(is_finalized_handler))
        .route("/context/{contextId}/isReady", get(is_ready_handler))
        .route("/context/{contextId}/isFailed", get(is_failed_handler))
        .route("/context/{contextId}/experiments", get(experiments_handler))
        .route("/context/{contextId}/getUnits", post(get_units_handler))
        .route("/context/{contextId}/getAttributes", post(get_attributes_handler))
        .route("/context/{contextId}/readyError", post(ready_error_handler))
        .route("/context/{contextId}/variableKeysMap", post(variable_keys_map_handler))
        .route("/context/{contextId}/globalCustomFieldKeys", post(global_custom_field_keys_handler))
        .route("/context/{contextId}/publishFail", post(publish_fail_handler))
        .route("/context/{contextId}/publish", post(publish_handler))
        .route("/context/{contextId}/refresh", post(refresh_handler))
        .route("/context/{contextId}/finalize", post(finalize_handler))
        .route("/context/{contextId}", delete(delete_context_handler))
        .layer(CorsLayer::permissive())
        .with_state(state)
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt::init();

    let app = app(Arc::new(AppState::new()));
    let port = std::env::var("PORT").unwrap_or_else(|_| "3000".to_string());
    let listener = tokio::net::TcpListener::bind(format!("0.0.0.0:{}", port))
        .await
        .unwrap();

    tracing::info!("Rust SDK wrapper listening on port {}", port);

    axum::serve(listener, app).await.unwrap();
}

#[cfg(test)]
mod switchback_endpoint_tests {
    use super::*;
    use axum::{body::Body, http::Request};
    use std::sync::atomic::AtomicUsize;
    use tower::ServiceExt;

    async fn response_json(response: axum::response::Response) -> Value {
        assert_eq!(response.headers()["content-type"], "application/json");
        let bytes = axum::body::to_bytes(response.into_body(), 1 << 16).await.unwrap();
        serde_json::from_slice(&bytes).unwrap()
    }

    fn post(route: &str, body: &[u8], content_type: Option<&str>) -> Request<Body> {
        let mut builder = Request::builder().method("POST").uri(route);
        if let Some(content_type) = content_type {
            builder = builder.header("content-type", content_type);
        }
        builder.body(Body::from(body.to_vec())).unwrap()
    }

    #[test]
    fn production_state_runs_the_real_self_tests() {
        let state = AppState::new();
        for (name, self_test, real) in [
            ("switchback", state.switchback, switchback_self_test::run as fn() -> bool),
            ("holdouts", state.holdouts, holdout_self_test::run_holdouts),
            ("holdout_arms", state.holdout_arms, holdout_self_test::run_holdout_arms),
            ("sharedVariableKeys", state.shared_variable_keys, holdout_self_test::run_shared_variable_keys),
        ] {
            assert!(std::ptr::fn_addr_eq(self_test.run, real), "{}", name);
            assert!(self_test.passed(), "{}", name);
        }
    }

    #[test]
    fn a_self_test_runs_once_and_keeps_its_result() {
        static RUNS: AtomicUsize = AtomicUsize::new(0);
        let self_test = SelfTest::new(|| RUNS.fetch_add(1, Ordering::SeqCst) != 0);
        assert!(!self_test.passed());
        assert!(!self_test.passed());
        assert_eq!(RUNS.load(Ordering::SeqCst), 1);
    }

    // A failed probe turns the capability off over HTTP; the endpoints still
    // answer with the SDK's real values.
    #[tokio::test(flavor = "multi_thread")]
    async fn capability_http_fails_closed_without_masking_the_assigner() {
        let failing: fn() -> bool = || false;
        for (probe, expected) in [(failing, false), (switchback_self_test::run as fn() -> bool, true)] {
            let mut state = AppState::new();
            state.switchback = SelfTest::new(probe);
            let app = app(Arc::new(state));
            let request = Request::builder().uri("/capabilities").body(Body::empty()).unwrap();
            let response = app.clone().oneshot(request).await.unwrap();
            assert_eq!(response.status(), StatusCode::OK);
            assert_eq!(response_json(response).await["switchback"], json!(expected));

            for (unit, period, arms, variant) in [("market_1", "0", 2, 0), ("123456789", "0", 2, 1), ("market_1", "10", 3, 2)] {
                let body = json!({"clusterUnit": unit, "periodIndex": period, "seed": "0", "armCount": arms}).to_string();
                let response = app
                    .clone()
                    .oneshot(post("/switchback/assign", body.as_bytes(), Some("application/json")))
                    .await
                    .unwrap();
                assert_eq!(response.status(), StatusCode::OK);
                assert_eq!(response_json(response).await, json!({"result": variant, "events": []}));
            }
        }
    }

    // Capability test: GET /capabilities reports every self-test result as it is.
    #[tokio::test(flavor = "multi_thread")]
    async fn capabilities_report_every_self_test_result_as_it_is() {
        let result = |passes: bool| -> fn() -> bool { if passes { || true } else { || false } };
        for failing in 0..5 {
            let mut state = AppState::new();
            state.holdouts = SelfTest::new(result(failing != 1));
            state.holdout_arms = SelfTest::new(result(failing != 2));
            state.shared_variable_keys = SelfTest::new(result(failing != 3));
            state.switchback = SelfTest::new(result(failing != 4));
            let request = Request::builder().uri("/capabilities").body(Body::empty()).unwrap();
            let reported = response_json(app(Arc::new(state)).oneshot(request).await.unwrap()).await;
            for (capability, probe) in [("holdouts", 1), ("holdout_arms", 2), ("sharedVariableKeys", 3),
                                        ("switchback", 4), ("integralFloatAttributes", 4)] {
                assert_eq!(reported[capability], json!(probe != failing), "{} while {} fails", capability, failing);
            }
        }
    }

    // Both endpoints answer a body they cannot decode with the JSON error
    // envelope: truncated JSON, a non-object, and no JSON content type.
    #[tokio::test(flavor = "multi_thread")]
    async fn undecodable_bodies_get_the_error_envelope_on_both_endpoints() {
        let app = app(Arc::new(AppState::new()));
        let valid = br#"{"clusterUnit":"m","periodIndex":"0","cycleIndex":"0","seed":"0","armCount":2}"#;
        for route in ["/switchback/assign", "/switchback/permutation"] {
            for (body, content_type) in [
                (&br#"{"clusterUnit": "#[..], Some("application/json")),
                (&b"[1, 2]"[..], Some("application/json")),
                (&valid[..], None),
                (&valid[..], Some("text/plain")),
            ] {
                let response = app.clone().oneshot(post(route, body, content_type)).await.unwrap();
                assert_eq!(response.status(), StatusCode::BAD_REQUEST, "{} {:?}", route, content_type);
                let json = response_json(response).await;
                assert!(json["error"].is_string(), "{} {:?}: {}", route, content_type, json);
                assert_eq!(json["events"], json!([]), "{} {:?}: {}", route, content_type, json);
            }
        }
    }

    // Values above 2^53 must parse exactly, never through a double.
    #[test]
    fn sixty_four_bit_fields_parse_exactly() {
        for text in ["9007199254740993", "-9007199254740993", "9223372036854775807", "-9223372036854775808"] {
            let req = json!({ "periodIndex": text });
            assert_eq!(i64_param(&req, "periodIndex"), Ok(text.parse::<i64>().unwrap()), "{}", text);
        }
        for bad in [json!("1.0"), json!("9223372036854775808"), json!(5), json!(" 1"), json!("")] {
            assert!(i64_param(&json!({ "periodIndex": bad }), "periodIndex").is_err(), "{}", bad);
        }
    }

    #[test]
    fn arm_count_is_bounded() {
        let req = |arms: Value| json!({"clusterUnit": "m", "cycleIndex": "0", "seed": "0", "armCount": arms});
        assert!(switchback_params(&req(json!(2)), "cycleIndex").is_ok());
        assert!(switchback_params(&req(json!(2147483647u64)), "cycleIndex").is_ok());
        for bad in [json!(1), json!(0), json!(-2), json!(2147483648u64), json!(2.5), json!("3")] {
            assert!(switchback_params(&req(bad.clone()), "cycleIndex").is_err(), "{}", bad);
        }
    }
}
