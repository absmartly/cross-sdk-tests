// Build with the wrapper's SDK and JSON include/link settings.
#include "holdout_self_test.h"
#include "shared_variable_keys_self_test.h"
#include "switchback_self_test.h"
#include <stdexcept>

int main() {
    const auto require = [](bool condition) {
        if (!condition) throw std::runtime_error("probe regression failed");
    };
    require(holdout_self_test::run_holdouts_battery());
    require(shared_variable_keys_self_test::shared_variable_keys());
#if ABSMARTLY_WRAPPER_HAS_SWITCHBACK
    using switchback_self_test::has_declared_cluster_order;
    using ordered_json = nlohmann::ordered_json;
    require(!has_declared_cluster_order(ordered_json::object()));
    require(!has_declared_cluster_order(nullptr));
    require(!has_declared_cluster_order(ordered_json::array()));
    require(!has_declared_cluster_order(ordered_json{{"unit_user", "profile/city"}}));
    require(!has_declared_cluster_order(ordered_json{{"unit_serving", "city"}, {"unit_user", "profile/city"}}));
    require(has_declared_cluster_order(ordered_json{{"unit_user", "profile/city"}, {"unit_serving", "city"}}));
    require(switchback_self_test::run_safely());
#endif
}
