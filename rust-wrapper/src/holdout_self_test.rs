//! Behavioural self-tests behind the `holdouts`, `holdout_arms` and
//! `sharedVariableKeys` capabilities, the Rust counterparts of
//! javascript-wrapper/holdoutSelfTest.js and sharedVariableKeysSelfTest.js.
//! Each builds a real context from fixture values ported from the scenario
//! battery (203-208 and 221 for `holdouts`, 214-216 for `holdout_arms`, 341,
//! 350 and 351 for `sharedVariableKeys`) and requires both the returned value
//! and the exact ordered exposures each call emits. A rust-sdk build without
//! the behaviour fails the checks, so the capability reports false. Each fails
//! closed, a panic included; main.rs caches the results per app.

use std::sync::{Arc, Mutex, OnceLock};

use absmartly::{Context, ContextData, ContextOptions};
use serde_json::{json, Value};

static HOLDOUTS_SELF_TEST: OnceLock<bool> = OnceLock::new();
#[cfg(test)]
static HOLDOUTS_BATTERY_RUNS: std::sync::atomic::AtomicUsize =
    std::sync::atomic::AtomicUsize::new(0);

const HELD_OUT_UID: &str = "e791e240fcd3df7d238cfc285f475e8152fcc0ec";
const NOT_HELD_OUT_UID: &str = "b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3";

/// (id, name, variant) of each exposure, in emission order.
type Log = Arc<Mutex<Vec<(i64, String, i32)>>>;

fn experiment(
    id: i64,
    name: &str,
    unit_type: &str,
    split: &[f64],
    full_on_variant: i32,
    variants: usize,
    holdout_ids: Value,
) -> Value {
    let variants: Vec<Value> = (0..variants)
        .map(|i| json!({"name": ((b'A' + i as u8) as char).to_string(), "config": null}))
        .collect();
    json!({
        "id": id, "name": name, "iteration": 1, "unitType": unit_type,
        "seedHi": 100, "seedLo": 200, "split": split,
        "trafficSeedHi": 1, "trafficSeedLo": 2, "trafficSplit": [0, 1],
        "fullOnVariant": full_on_variant, "applications": [{"name": "website"}],
        "variants": variants, "audience": null, "audienceStrict": false,
        "customFieldValues": null, "holdoutIds": holdout_ids
    })
}

fn holdout(
    id: i64,
    name: &str,
    unit_type: &str,
    seed: (i64, i64),
    split: &[f64],
    kind: &str,
) -> Value {
    let variants: Vec<Value> = (0..split.len())
        .map(|i| json!({"name": ((b'A' + i as u8) as char).to_string(), "config": null}))
        .collect();
    json!({
        "id": id, "name": name, "iteration": 1, "unitType": unit_type,
        "seedHi": seed.0, "seedLo": seed.1, "split": split,
        "trafficSeedHi": 0, "trafficSeedLo": 0, "trafficSplit": [0, 1],
        "fullOnVariant": 0, "applications": [], "variants": variants,
        "audience": null, "audienceStrict": false, "customFieldValues": null,
        "holdoutType": kind
    })
}

/// A ready context on `data` parsed from JSON text, logging exposures.
fn context(data: Value, units: &[(&str, &str)]) -> Option<(Context, Log)> {
    let data: ContextData = serde_json::from_str(&data.to_string()).ok()?;
    let log: Log = Arc::new(Mutex::new(Vec::new()));
    let sink = log.clone();
    let options = ContextOptions {
        publish_delay: -1,
        refresh_period: 0,
        event_logger: Some(Arc::new(move |_ctx, event, data| {
            if event == "exposure" {
                let data = data.unwrap_or_default();
                sink.lock().unwrap().push((
                    data["id"].as_i64().unwrap_or(-1),
                    data["name"].as_str().unwrap_or_default().to_string(),
                    data["variant"].as_i64().unwrap_or(-1) as i32,
                ));
            }
        })),
    };
    let mut ctx = Context::new_with_options(data, options);
    for (unit_type, uid) in units {
        ctx.set_unit(unit_type, *uid).ok()?;
    }
    Some((ctx, log))
}

fn emitted(log: &Log, before: usize) -> Vec<(i64, String, i32)> {
    log.lock().unwrap()[before..].to_vec()
}

fn same(actual: &[(i64, String, i32)], expected: &[(i64, &str, i32)]) -> bool {
    actual.len() == expected.len()
        && actual
            .iter()
            .zip(expected)
            .all(|(a, e)| a.0 == e.0 && a.1 == e.1 && a.2 == e.2)
}

/// One `treatment()` call must return `treatment` and emit exactly `expected`.
fn treatment(
    prefix: &str,
    check: &str,
    ctx: &mut Context,
    log: &Log,
    name: &str,
    treatment: i32,
    expected: &[(i64, &str, i32)],
) -> bool {
    let before = log.lock().unwrap().len();
    let actual = ctx.treatment(name);
    let exposures = emitted(log, before);
    let ok = actual == Ok(treatment) && same(&exposures, expected);
    if !ok {
        println!(
            "{} check {} FAILED: expected treatment={} exposures={:?}, got {:?} {:?}",
            prefix, check, treatment, expected, actual, exposures
        );
    }
    ok
}

fn fail_closed(prefix: &str, battery: fn() -> bool) -> bool {
    match std::panic::catch_unwind(battery) {
        Ok(true) => {
            println!("{} behavioral self-test PASSED", prefix);
            true
        }
        Ok(false) => false,
        Err(_) => {
            println!("{} behavioral self-test FAILED with a panic", prefix);
            false
        }
    }
}

/// The two-arm verdict is also cached for the process, so the three-arm check, which needs it, shares it.
pub fn run_holdouts() -> bool {
    *HOLDOUTS_SELF_TEST.get_or_init(|| fail_closed("[holdouts probe]", holdouts_battery))
}

pub fn run_holdout_arms() -> bool {
    // Three-arm support cannot exist without two-arm support.
    run_holdouts() && fail_closed("[holdout_arms probe]", holdout_arms_battery)
}

pub fn run_shared_variable_keys() -> bool {
    fail_closed("[sharedVariableKeys probe]", shared_variable_keys_battery)
}

/// Scenarios 203-208 and 221 on one context, with collision-free ids; every
/// value that drives assignment is the scenario's own.
fn holdouts_battery() -> bool {
    #[cfg(test)]
    HOLDOUTS_BATTERY_RUNS.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    let (held, not_held, late) = ("session_id", "session_id_b", "user_id");
    let half = [0.5, 0.5];
    let ten = [0.1, 0.9];
    let data = json!({
        "experiments": [
            experiment(301, "probe_a_covered", held, &half, 0, 2, json!([401])),
            experiment(302, "probe_b_covered", not_held, &half, 0, 2, json!([402])),
            // holdoutIds deliberately descending: exposures must still come out in holdout id order.
            experiment(304, "probe_c_union", held, &half, 0, 2, json!([405, 404])),
            experiment(305, "probe_d_covered", held, &half, 0, 2, json!([406])),
            experiment(306, "probe_d_uncovered_sibling", held, &half, 0, 2, Value::Null),
            experiment(307, "probe_e_dangling_plus_valid", held, &half, 0, 2, json!([999, 407])),
            experiment(303, "probe_f_fullon", held, &half, 2, 3, json!([403])),
            experiment(308, "probe_g_late_unit", late, &[0.5, 0.5, 0.0], 2, 3, json!([408])),
        ],
        "holdouts": [
            holdout(401, "probe_a_holdout", held, (13, 111), &ten, "full"),
            holdout(402, "probe_b_holdout", not_held, (13, 111), &ten, "full"),
            holdout(404, "probe_c_holdout_low", held, (1, 222), &ten, "full"),
            holdout(405, "probe_c_holdout_high", held, (13, 111), &ten, "full"),
            holdout(406, "probe_d_holdout", held, (13, 111), &ten, "full"),
            holdout(407, "probe_e_holdout", held, (13, 111), &ten, "full"),
            holdout(403, "probe_f_holdout", held, (13, 111), &ten, "full"),
            holdout(408, "probe_g_holdout", late, (1, 222), &ten, "full"),
        ]
    });
    let p = "[holdouts probe]";
    let Some((mut ctx, log)) = context(data, &[(held, HELD_OUT_UID), (not_held, NOT_HELD_OUT_UID)])
    else {
        println!("{} FAILED: context", p);
        return false;
    };
    let c = &mut ctx;
    let ok = treatment(
        p,
        "A (203)",
        c,
        &log,
        "probe_a_covered",
        0,
        &[(401, "probe_a_holdout", 0)],
    ) && treatment(
        p,
        "B (204)",
        c,
        &log,
        "probe_b_covered",
        0,
        &[(302, "probe_b_covered", 0), (402, "probe_b_holdout", 1)],
    ) && treatment(
        p,
        "C (205)",
        c,
        &log,
        "probe_c_union",
        0,
        &[
            (404, "probe_c_holdout_low", 1),
            (405, "probe_c_holdout_high", 0),
        ],
    ) && treatment(
        p,
        "D (206, covered)",
        c,
        &log,
        "probe_d_covered",
        0,
        &[(406, "probe_d_holdout", 0)],
    ) && treatment(
        p,
        "D (206, sibling)",
        c,
        &log,
        "probe_d_uncovered_sibling",
        1,
        &[(306, "probe_d_uncovered_sibling", 1)],
    ) && treatment(
        p,
        "E (207)",
        c,
        &log,
        "probe_e_dangling_plus_valid",
        0,
        &[(407, "probe_e_holdout", 0)],
    ) && treatment(
        p,
        "F (208)",
        c,
        &log,
        "probe_f_fullon",
        0,
        &[(403, "probe_f_holdout", 0)],
    );
    if !ok {
        return false;
    }
    // G (221): a full-on peek before the unit exists exposes nothing; once
    // the unit is set, treatment exposes the experiment and its holdout.
    let before = log.lock().unwrap().len();
    let peeked = c.peek("probe_g_late_unit");
    if peeked != Ok(2) || !emitted(&log, before).is_empty() {
        println!(
            "{} check G (221, peek) FAILED: got {:?} {:?}",
            p,
            peeked,
            emitted(&log, before)
        );
        return false;
    }
    if c.set_unit(late, HELD_OUT_UID).is_err() {
        println!("{} check G (221) FAILED: set_unit", p);
        return false;
    }
    treatment(
        p,
        "G (221)",
        c,
        &log,
        "probe_g_late_unit",
        2,
        &[(308, "probe_g_late_unit", 2), (408, "probe_g_holdout", 1)],
    )
}

/// Scenarios 214-216 (same ids as the scenarios).
fn holdout_arms_battery() -> bool {
    let unit = "session_id";
    let half = [0.5, 0.5];
    let three = [0.3, 0.3, 0.4];
    let data = json!({
        "experiments": [
            experiment(601, "arms_0_non_fullon", unit, &half, 0, 2, json!([621])),
            experiment(602, "arms_0_fullon", unit, &half, 2, 3, json!([621])),
            experiment(603, "arms_1_non_fullon", unit, &half, 0, 2, json!([622])),
            experiment(604, "arms_1_fullon", unit, &half, 2, 3, json!([622])),
            experiment(605, "arms_2_non_fullon", unit, &half, 0, 2, json!([623])),
            experiment(606, "arms_2_fullon", unit, &half, 2, 3, json!([623])),
        ],
        "holdouts": [
            holdout(621, "arms_holdout_0", unit, (0, 1), &three, "all_full_on"),
            holdout(622, "arms_holdout_1", unit, (0, 3), &three, "all_full_on"),
            holdout(623, "arms_holdout_2", unit, (0, 0), &three, "all_full_on"),
        ]
    });
    let p = "[holdout_arms probe]";
    let Some((mut ctx, log)) = context(data, &[(unit, HELD_OUT_UID)]) else {
        println!("{} FAILED: context", p);
        return false;
    };
    let c = &mut ctx;
    treatment(
        p,
        "0 non-full-on (214)",
        c,
        &log,
        "arms_0_non_fullon",
        0,
        &[(621, "arms_holdout_0", 0)],
    ) && treatment(p, "0 full-on (214)", c, &log, "arms_0_fullon", 0, &[])
        && treatment(
            p,
            "1 non-full-on (215)",
            c,
            &log,
            "arms_1_non_fullon",
            0,
            &[(622, "arms_holdout_1", 1)],
        )
        && treatment(
            p,
            "1 full-on (215)",
            c,
            &log,
            "arms_1_fullon",
            2,
            &[(604, "arms_1_fullon", 2)],
        )
        && treatment(
            p,
            "2 non-full-on (216)",
            c,
            &log,
            "arms_2_non_fullon",
            1,
            &[(605, "arms_2_non_fullon", 1), (623, "arms_holdout_2", 2)],
        )
        && treatment(
            p,
            "2 full-on (216)",
            c,
            &log,
            "arms_2_fullon",
            2,
            &[(606, "arms_2_fullon", 2)],
        )
}

const KEY: &str = "shared.key";
const DEFAULT: &str = "caller-default";

/// A shared-key candidate; split [0, 1] assigns every unit variant 1.
fn candidate(id: i64, name: &str, configs: &[Value], extra: Value) -> Value {
    let variants: Vec<Value> = configs
        .iter()
        .enumerate()
        .map(|(i, c)| json!({"name": ((b'A' + i as u8) as char).to_string(), "config": c.to_string()}))
        .collect();
    let mut e = json!({
        "id": id, "name": name, "iteration": 1, "unitType": "session_id",
        "seedHi": 0, "seedLo": 0, "split": [0, 1],
        "trafficSeedHi": 0, "trafficSeedLo": 0, "trafficSplit": [0, 1],
        "fullOnVariant": 0, "applications": [{"name": "website"}],
        "variants": variants, "audience": null, "audienceStrict": false,
        "customFieldValues": null
    });
    if let Value::Object(extra) = extra {
        for (k, v) in extra {
            e[k] = v;
        }
    }
    e
}

/// Scenarios 341 (a strict mismatch is skipped), 350 (candidates in id
/// order) and 351 (a winner lacking the key returns the default). The peek
/// exposes nothing; the read exposes the winner, variant 1, alone.
fn shared_variable_keys_battery() -> bool {
    let audience = json!({"filter": [{"eq": [{"var": "Country"}, {"value": "US"}]}]}).to_string();
    let cases = [
        (
            "strict mismatch skipped",
            vec![
                candidate(
                    176,
                    "svk_assigned",
                    &[
                        json!({KEY: "assigned-control"}),
                        json!({KEY: "assigned-treatment"}),
                    ],
                    json!({}),
                ),
                candidate(
                    175,
                    "svk_strict",
                    &[
                        json!({KEY: "strict-control"}),
                        json!({KEY: "strict-treatment"}),
                    ],
                    json!({"audience": audience, "audienceStrict": true}),
                ),
            ],
            Some("IE"),
            json!("assigned-treatment"),
            (176, "svk_assigned"),
        ),
        (
            "visited in id order",
            vec![
                candidate(
                    191,
                    "svk_high_id",
                    &[json!({KEY: "high-control"}), json!({KEY: "high-treatment"})],
                    json!({}),
                ),
                candidate(
                    190,
                    "svk_low_id",
                    &[json!({KEY: "low-control"}), json!({KEY: "low-treatment"})],
                    json!({}),
                ),
            ],
            None,
            json!("low-treatment"),
            (190, "svk_low_id"),
        ),
        (
            "winner lacks key",
            vec![
                candidate(
                    195,
                    "svk_lacks_key",
                    &[json!({KEY: "lacks-control"}), json!({"other.key": "x"})],
                    json!({}),
                ),
                candidate(
                    196,
                    "svk_after",
                    &[
                        json!({KEY: "after-control"}),
                        json!({KEY: "after-treatment"}),
                    ],
                    json!({}),
                ),
            ],
            None,
            json!(DEFAULT),
            (195, "svk_lacks_key"),
        ),
    ];
    let p = "[sharedVariableKeys probe]";
    for (label, experiments, country, want, (id, name)) in cases {
        let Some((mut ctx, log)) = context(
            json!({"experiments": experiments}),
            &[("session_id", "svk-probe-unit")],
        ) else {
            println!("{} FAILED ({}): context", p, label);
            return false;
        };
        if let Some(country) = country {
            if ctx.set_attribute("Country", country).is_err() {
                return false;
            }
        }
        let peeked = ctx.peek_variable_value(KEY, DEFAULT);
        let peek_exposures = log.lock().unwrap().len();
        let value = ctx.variable_value(KEY, DEFAULT);
        let exposures = emitted(&log, 0);
        let ok = peeked.as_ref() == Ok(&want)
            && peek_exposures == 0
            && value.as_ref() == Ok(&want)
            && ctx.pending() == 1
            && same(&exposures, &[(id, name, 1)]);
        if !ok {
            println!(
                "{} FAILED ({}): want {} from {} alone, got peek={:?} value={:?} exposures={:?}",
                p, label, want, id, peeked, value, exposures
            );
            return false;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn passes_on_the_linked_sdk() {
        assert!(run_holdouts());
        assert!(run_holdout_arms());
        assert!(run_shared_variable_keys());
    }

    #[test]
    fn two_arm_verdict_is_shared_with_the_three_arm_prerequisite() {
        assert!(run_holdout_arms());
        assert!(run_holdouts());
        assert!(run_holdout_arms());
        assert_eq!(
            HOLDOUTS_BATTERY_RUNS.load(std::sync::atomic::Ordering::SeqCst),
            1
        );
    }

    #[test]
    fn a_wrong_expectation_fails_closed() {
        let (mut ctx, log) = context(
            json!({"experiments": [candidate(1, "e", &[json!({}), json!({})], json!({}))]}),
            &[("session_id", "u")],
        )
        .unwrap();
        assert!(!treatment("[t]", "x", &mut ctx, &log, "e", 0, &[]));
    }
}
