// Behavioral self-test behind the `sharedVariableKeys` capability. Mirrors
// javascript-wrapper/sharedVariableKeysSelfTest.js and php-wrapper/SharedVariableKeysSelfTest.php:
// real contexts must return the winner's value and queue only its exposure (plus the visited
// candidates' holdouts), a winner whose variant lacks the key returns the default, never a later
// candidate's value, and peek_variable_value exposes nothing. Run once, fail closed.
#pragma once

#include <absmartly/context.h>
#include <absmartly/context_config.h>
#include <absmartly/context_event_logger.h>
#include <absmartly/models.h>
#include <nlohmann/json.hpp>

#include <iostream>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace shared_variable_keys_self_test {

using json = nlohmann::json;

inline const char* PREFIX = "[sharedVariableKeys probe]";
inline const char* KEY = "shared.key";
inline const char* DEFAULT_VALUE = "caller-default";

class ExposureLog : public absmartly::ContextEventLogger {
public:
    void handle_event(absmartly::Context&, const std::string& type, const json& data) override {
        if (type == "exposure") exposures.push_back({{"id", data.value("id", 0)}, {"variant", data.value("variant", -1)}});
    }
    json exposures = json::array();
};

// split [0, 1] assigns every unit variant 1.
inline json experiment(int id, const std::string& name, const std::vector<json>& configs, bool strict = false,
                       const json& holdout_ids = nullptr) {
    json variants = json::array();
    for (size_t i = 0; i < configs.size(); ++i) {
        variants.push_back({{"name", std::string(1, static_cast<char>('A' + i))}, {"config", configs[i].dump()}});
    }
    return {{"id", id}, {"name", name}, {"iteration", 1}, {"unitType", "session_id"}, {"seedHi", 0}, {"seedLo", 0},
            {"split", {0, 1}}, {"trafficSeedHi", 0}, {"trafficSeedLo", 0}, {"trafficSplit", {0, 1}},
            {"fullOnVariant", 0}, {"applications", {{{"name", "website"}}}}, {"variants", variants},
            {"audience", strict ? json(R"({"filter":[{"eq":[{"var":"Country"},{"value":"US"}]}]})") : json(nullptr)},
            {"audienceStrict", strict}, {"customFieldValues", nullptr}, {"holdoutIds", holdout_ids}};
}

// split [1, 0] holds every unit out (arm 0).
inline json holding_out_holdout(int id, const std::string& name) {
    return {{"id", id}, {"name", name}, {"iteration", 1}, {"unitType", "session_id"}, {"seedHi", 0}, {"seedLo", 0},
            {"split", {1, 0}}, {"trafficSeedHi", 0}, {"trafficSeedLo", 0}, {"trafficSplit", {0, 1}},
            {"fullOnVariant", 0}, {"applications", json::array()},
            {"variants", {{{"name", "A"}, {"config", nullptr}}, {{"name", "B"}, {"config", nullptr}}}},
            {"audience", nullptr}, {"audienceStrict", false}, {"customFieldValues", nullptr}, {"holdoutType", "full"}};
}

inline bool verify(const std::string& label, const json& data, const json& expected_value, const json& expected_exposures) {
    absmartly::ContextConfig config;
    config.units = {{"session_id", "svk-probe-unit"}};
    auto log = std::make_shared<ExposureLog>();
    absmartly::Context context(config, data.get<absmartly::ContextData>(), log);
    context.set_attribute("Country", "IE");

    const json peeked = context.peek_variable_value(KEY, DEFAULT_VALUE);
    const json peek_exposures = log->exposures;
    const int peek_pending = context.pending();
    const json value = context.variable_value(KEY, DEFAULT_VALUE);
    const int pending = context.pending();
    if (peeked != expected_value || !peek_exposures.empty() || peek_pending != 0 || value != expected_value ||
        log->exposures != expected_exposures || pending != static_cast<int>(expected_exposures.size())) {
        std::cout << PREFIX << " FAILED (" << label << "): "
                  << json({{"peeked", peeked}, {"peekExposures", peek_exposures}, {"peekPending", peek_pending},
                           {"value", value}, {"exposures", log->exposures}, {"pending", pending},
                           {"expectedValue", expected_value}, {"expectedExposures", expected_exposures}})
                         .dump()
                  << std::endl;
        return false;
    }
    return true;
}

inline bool run_battery() {
    const json assigned = experiment(176, "svk_assigned", {{{KEY, "assigned-control"}}, {{KEY, "assigned-treatment"}}});
    const json strict = experiment(175, "svk_strict", {{{KEY, "strict-control"}}, {{KEY, "strict-treatment"}}}, true);
    const bool ok =
        // Mirrors 341: the strict-mismatched candidate is visited first but never exposed.
        verify("strict mismatch skipped", {{"experiments", {assigned, strict}}}, "assigned-treatment",
               json::array({{{"id", 176}, {"variant", 1}}})) &&
        // Mirrors 350: reversed payload order must not change which candidate wins.
        verify("visited in id order",
               {{"experiments",
                 {experiment(191, "svk_high_id", {{{KEY, "high-control"}}, {{KEY, "high-treatment"}}}),
                  experiment(190, "svk_low_id", {{{KEY, "low-control"}}, {{KEY, "low-treatment"}}})}}},
               "low-treatment", json::array({{{"id", 190}, {"variant", 1}}})) &&
        // Mirrors 351: the winning variant has no shared key; still expose only that winner.
        verify("winner lacks key",
               {{"experiments",
                 {experiment(195, "svk_lacks_key", {{{KEY, "lacks-control"}}, {{"other.key", "x"}}}),
                  experiment(196, "svk_after", {{{KEY, "after-control"}}, {{KEY, "after-treatment"}}})}}},
               DEFAULT_VALUE, json::array({{{"id", 195}, {"variant", 1}}})) &&
        verify("no winner", {{"experiments", {strict}}}, DEFAULT_VALUE, json::array()) &&
        // A held-out lower id loses to an assigned candidate; its holdout still fires, the
        // held-out experiment itself never does.
        verify("held out loses",
               {{"experiments",
                 {experiment(181, "svk_held_out", {{{KEY, "held-control"}}, {{KEY, "held-treatment"}}}, false, {481}),
                  experiment(182, "svk_after_held_out", {{{KEY, "after-control"}}, {{KEY, "after-treatment"}}})}},
                {"holdouts", {holding_out_holdout(481, "svk_holdout")}}},
               "after-treatment", json::array({{{"id", 481}, {"variant", 0}}, {{"id", 182}, {"variant", 1}}})) &&
        // Mirrors 368: every candidate held out, so the lower id serves its control value and only the
        // shared holdout fires, once.
        verify("all held out",
               {{"experiments",
                 {experiment(184, "svk_held_high", {{{KEY, "held-high-control"}}, {{KEY, "held-high-treatment"}}}, false, {483}),
                  experiment(183, "svk_held_low", {{{KEY, "held-low-control"}}, {{KEY, "held-low-treatment"}}}, false, {483})}},
                {"holdouts", {holding_out_holdout(483, "svk_all_holdout")}}},
               "held-low-control", json::array({{{"id", 483}, {"variant", 0}}}));
    if (ok) std::cout << PREFIX << " behavioral self-test PASSED" << std::endl;
    return ok;
}

inline bool shared_variable_keys() {
    static std::once_flag once;
    static bool result = false;
    std::call_once(once, [] {
        try {
            result = run_battery();
        } catch (const std::exception& e) {
            std::cout << PREFIX << " behavioral self-test FAILED with error: " << e.what() << std::endl;
        } catch (...) {
            std::cout << PREFIX << " behavioral self-test FAILED with an unknown error" << std::endl;
        }
    });
    return result;
}

} // namespace shared_variable_keys_self_test
