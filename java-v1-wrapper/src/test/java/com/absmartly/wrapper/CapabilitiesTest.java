package com.absmartly.wrapper;

// Capability test: GET /capabilities reports every self-test result as it is.

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;

import java.util.Map;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

/** GET /capabilities must report each self-test's result as it is. */
class CapabilitiesTest {

    private record Probe(Class<?> selfTest, String cache) {
        void set(Boolean result) {
            ReflectionTestUtils.setField(selfTest, cache, result);
        }
    }

    private static final Map<String, Probe> PROBES = Map.of(
            "holdouts", new Probe(HoldoutSelfTest.class, "cachedResult"),
            "holdout_arms", new Probe(HoldoutArmsSelfTest.class, "cachedResult"),
            "switchback", new Probe(SwitchbackSelfTest.class, "cachedResult"),
            "integralFloatAttributes", new Probe(SwitchbackSelfTest.class, "cachedIntegralFloatResult"),
            "assignmentRules", new Probe(AssignmentRulesSelfTest.class, "cachedRules"),
            "semverOperators", new Probe(AssignmentRulesSelfTest.class, "cachedSemver"));

    @AfterEach
    void forgetResults() {
        PROBES.values().forEach(probe -> probe.set(null));
    }

    @Test
    void everySelfTestResultIsReportedAsItIs() throws Exception {
        checkReported("none");
        for (String failing : PROBES.keySet()) {
            checkReported(failing);
        }
    }

    private static void checkReported(String failing) throws Exception {
        PROBES.forEach((capability, probe) -> probe.set(!capability.equals(failing)));
        MockMvc mvc = MockMvcBuilders.standaloneSetup(new WrapperController()).build();
        JsonNode reported = new ObjectMapper().readTree(
                mvc.perform(get("/capabilities")).andReturn().getResponse().getContentAsString());
        for (String capability : PROBES.keySet()) {
            assertEquals(!capability.equals(failing) ? "true" : "false", reported.path(capability).toString(),
                    capability + " while " + failing + " fails");
        }
    }
}
