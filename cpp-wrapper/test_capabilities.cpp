// Capability test: GET /capabilities reports every self-test result as it is.
// GET /capabilities must report each self-test's result as it is: runs the wrapper's own server.cpp with the calls to
// the self-tests replaced.
#include "holdout_self_test.h"
#include "shared_variable_keys_self_test.h"
#include "switchback_self_test.h"

#include <cstdlib>
#include <string>

static std::string failing;
namespace holdout_self_test {
inline bool stub_holdouts() { return failing != "holdouts"; }
inline bool stub_holdout_arms() { return failing != "holdout_arms"; }
}
namespace shared_variable_keys_self_test {
inline bool stub_shared_variable_keys() { return failing != "sharedVariableKeys"; }
}
namespace switchback_self_test {
inline bool stub_switchback() { return failing != "switchback"; }
}

#define holdouts() stub_holdouts()
#define holdout_arms() stub_holdout_arms()
#define shared_variable_keys() stub_shared_variable_keys()
#define switchback() stub_switchback()
#define main wrapper_main
#include "server.cpp"
#undef main

int main() {
    setenv("PORT", "3999", 1);
    std::thread([] { wrapper_main(); }).detach();
    httplib::Client client("127.0.0.1", 3999);
    for (int attempt = 0; attempt < 100 && !client.Get("/health"); ++attempt) {
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    for (const std::string next : {"none", "holdouts", "holdout_arms", "sharedVariableKeys", "switchback"}) {
        failing = next;
        const auto response = client.Get("/capabilities");
        if (!response || response->status != 200) {
            std::cerr << "no /capabilities response" << std::endl;
            std::_Exit(1);
        }
        const auto reported = nlohmann::json::parse(response->body);
        for (const std::string capability :
             {"holdouts", "holdout_arms", "sharedVariableKeys", "switchback", "integralFloatAttributes"}) {
            const std::string probe = capability == "integralFloatAttributes" ? "switchback" : capability;
            if (reported.value(capability, nlohmann::json()) != nlohmann::json(probe != failing)) {
                std::cerr << capability << " is misreported while " << failing << " fails" << std::endl;
                std::_Exit(1);
            }
        }
    }
    std::_Exit(0);
}
