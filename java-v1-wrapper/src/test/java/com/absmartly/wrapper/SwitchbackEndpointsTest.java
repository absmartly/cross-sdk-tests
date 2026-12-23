package com.absmartly.wrapper;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

class SwitchbackEndpointsTest {

    private static final class WrongFunctions implements SwitchbackFunctions {
        final AtomicInteger calls = new AtomicInteger();

        @Override
        public boolean isAvailable() {
            return true;
        }

        @Override
        public int assign(String clusterUnit, long periodIndex, long seed, int armCount) {
            calls.incrementAndGet();
            return 9;
        }

        @Override
        public int[] permutation(String clusterUnit, long cycleIndex, long seed, int armCount) {
            calls.incrementAndGet();
            int[] result = new int[armCount];
            for (int i = 0; i < armCount; i++) {
                result[i] = armCount - 1 - i;
            }
            return result;
        }
    }

    private static class FixedFunctions implements SwitchbackFunctions {
        @Override
        public boolean isAvailable() {
            return true;
        }

        @Override
        public int assign(String clusterUnit, long periodIndex, long seed, int armCount) {
            return 1;
        }

        @Override
        public int[] permutation(String clusterUnit, long cycleIndex, long seed, int armCount) {
            return new int[] {1, 0};
        }
    }

    private static final SwitchbackFunctions ABSENT = new SwitchbackFunctions() {
        @Override
        public boolean isAvailable() {
            return false;
        }

        @Override
        public int assign(String clusterUnit, long periodIndex, long seed, int armCount) {
            throw new AssertionError("absent assigner called");
        }

        @Override
        public int[] permutation(String clusterUnit, long cycleIndex, long seed, int armCount) {
            throw new AssertionError("absent assigner called");
        }
    };

    private static Map<String, Object> assignRequest() {
        Map<String, Object> request = new HashMap<>();
        request.put("clusterUnit", "market_1");
        request.put("periodIndex", "-9223372036854775808");
        request.put("seed", "9223372036854775807");
        request.put("armCount", 2);
        return request;
    }

    private static Map<String, Object> permutationRequest() {
        Map<String, Object> request = assignRequest();
        request.put("cycleIndex", request.remove("periodIndex"));
        return request;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> body(ResponseEntity<?> response) {
        return (Map<String, Object>) response.getBody();
    }

    static List<Object[]> badInputs() {
        return Arrays.asList(
            new Object[] {"clusterUnit", null},
            new Object[] {"clusterUnit", 42},
            new Object[] {"seed", null},
            new Object[] {"seed", 1L},
            new Object[] {"seed", 1},
            new Object[] {"seed", "1.5"},
            new Object[] {"seed", "0x10"},
            new Object[] {"seed", ""},
            new Object[] {"seed", "9223372036854775808"},
            new Object[] {"seed", "-9223372036854775809"},
            new Object[] {"armCount", null},
            new Object[] {"armCount", "2"},
            new Object[] {"armCount", 2.0});
    }

    @ParameterizedTest
    @ValueSource(ints = {1, 0, -3, 1001, Integer.MAX_VALUE})
    void rejectsArmCountsOutsideTheContractWith400WithoutCallingTheAssigner(int armCount) {
        WrongFunctions functions = new WrongFunctions();
        WrapperController controller = new WrapperController(functions);

        Map<String, Object> assign = assignRequest();
        assign.put("armCount", armCount);
        assertEquals(HttpStatus.BAD_REQUEST, controller.switchbackAssign(assign).getStatusCode());

        Map<String, Object> permutation = permutationRequest();
        permutation.put("armCount", armCount);
        assertEquals(HttpStatus.BAD_REQUEST, controller.switchbackPermutation(permutation).getStatusCode());
        assertEquals(0, functions.calls.get());
    }

    @ParameterizedTest
    @ValueSource(ints = {1, 0, -3})
    void linkedAssignerRejectsTooFewArmsWith400(int armCount) {
        assumeTrue(SwitchbackFunctions.LINKED.isAvailable(), "linked core-api has no SwitchbackAssigner");
        WrapperController controller = new WrapperController();

        Map<String, Object> assign = assignRequest();
        assign.put("armCount", armCount);
        assertEquals(HttpStatus.BAD_REQUEST, controller.switchbackAssign(assign).getStatusCode());

        Map<String, Object> permutation = permutationRequest();
        permutation.put("armCount", armCount);
        assertEquals(HttpStatus.BAD_REQUEST, controller.switchbackPermutation(permutation).getStatusCode());
    }

    @ParameterizedTest
    @MethodSource("badInputs")
    void assignRejectsBadInputWith400(String field, Object value) {
        Map<String, Object> request = assignRequest();
        request.put(field, value);
        ResponseEntity<?> response = new WrapperController(new FixedFunctions()).switchbackAssign(request);
        assertEquals(HttpStatus.BAD_REQUEST, response.getStatusCode());
        assertTrue(body(response).get("error") instanceof String);
        assertEquals(java.util.Collections.emptyList(), body(response).get("events"));
    }

    @ParameterizedTest
    @MethodSource("badInputs")
    void permutationRejectsBadInputWith400(String field, Object value) {
        Map<String, Object> request = permutationRequest();
        request.put(field, value);
        ResponseEntity<?> response = new WrapperController(new FixedFunctions()).switchbackPermutation(request);
        assertEquals(HttpStatus.BAD_REQUEST, response.getStatusCode());
        assertTrue(body(response).get("error") instanceof String);
        assertEquals(java.util.Collections.emptyList(), body(response).get("events"));
    }

    @Test
    void numericPeriodIndexIsRejectedWith400() {
        Map<String, Object> request = assignRequest();
        request.put("periodIndex", 5);
        assertEquals(HttpStatus.BAD_REQUEST,
            new WrapperController(new FixedFunctions()).switchbackAssign(request).getStatusCode());

        Map<String, Object> permutation = permutationRequest();
        permutation.put("cycleIndex", 5);
        assertEquals(HttpStatus.BAD_REQUEST,
            new WrapperController(new FixedFunctions()).switchbackPermutation(permutation).getStatusCode());
    }

    @Test
    void absentAssignerAnswers501() {
        WrapperController controller = new WrapperController(ABSENT);
        ResponseEntity<?> unavailable = controller.switchbackAssign(assignRequest());
        assertEquals(HttpStatus.NOT_IMPLEMENTED, unavailable.getStatusCode());
        assertEquals(java.util.Collections.emptyList(), body(unavailable).get("events"));
        assertEquals(HttpStatus.NOT_IMPLEMENTED,
            controller.switchbackPermutation(permutationRequest()).getStatusCode());
    }

    @Test
    void bucketEndpointIsGone() throws Exception {
        MockMvc mvc = MockMvcBuilders.standaloneSetup(new WrapperController(new FixedFunctions())).build();
        mvc.perform(post("/switchback/bucket").contentType(MediaType.APPLICATION_JSON)
                .content("{\"clusterKey\":\"market_1\",\"seedHi\":0,\"seedLo\":1,\"clusterCount\":10}"))
            .andExpect(status().isNotFound());
        mvc.perform(post("/switchback/assign").contentType(MediaType.APPLICATION_JSON)
                .content("{\"clusterUnit\":\"market_1\",\"periodIndex\":\"0\",\"seed\":\"0\",\"armCount\":2}"))
            .andExpect(status().isOk());
    }

    @Test
    void unreadableBodiesGetTheErrorEnvelopeOnBothRoutes() throws Exception {
        MockMvc mvc = MockMvcBuilders.standaloneSetup(new WrapperController(new FixedFunctions())).build();
        for (String route : Arrays.asList("/switchback/assign", "/switchback/permutation")) {
            for (String body : Arrays.asList("null", "\"text\"", "7", "[]", "{", "")) {
                mvc.perform(post(route).contentType(MediaType.APPLICATION_JSON).content(body))
                    .andExpect(status().isBadRequest())
                    .andExpect(content().json("{\"error\":\"the request body must be a JSON object\",\"events\":[]}", true));
            }
        }
    }

    @Test
    void failingProbeStillServesTheAssignersActualValues() {
        try (org.mockito.MockedStatic<SwitchbackSelfTest> probe = org.mockito.Mockito.mockStatic(SwitchbackSelfTest.class)) {
            probe.when(SwitchbackSelfTest::run).thenReturn(false);
            probe.when(SwitchbackSelfTest::runIntegralFloat).thenReturn(false);
            WrongFunctions available = new WrongFunctions();
            WrapperController controller = new WrapperController(available);
            assertEquals(false, controller.capabilities().get("switchback"));
            assertTrue(available.isAvailable());
            assertEquals(HttpStatus.OK, controller.switchbackAssign(assignRequest()).getStatusCode());
            assertEquals(9, body(controller.switchbackAssign(assignRequest())).get("result"));
            Map<String, Object> request = permutationRequest();
            request.put("armCount", 3);
            assertEquals(HttpStatus.OK, controller.switchbackPermutation(request).getStatusCode());
            assertEquals(Arrays.asList(2, 1, 0), body(controller.switchbackPermutation(request)).get("result"));
        }
    }

    @Test
    void wrongGoldenValuesAreNotSubstitutedByTheRoutes() {
        WrongFunctions wrong = new WrongFunctions();
        assertFalse(SwitchbackSelfTest.checkGoldenSample(wrong));
        assertTrue(wrong.calls.get() > 0);

        WrapperController controller = new WrapperController(wrong);
        ResponseEntity<?> assign = controller.switchbackAssign(assignRequest());
        assertEquals(HttpStatus.OK, assign.getStatusCode());
        assertEquals(9, body(assign).get("result"));

        Map<String, Object> request = permutationRequest();
        request.put("armCount", 3);
        ResponseEntity<?> permutation = controller.switchbackPermutation(request);
        assertEquals(HttpStatus.OK, permutation.getStatusCode());
        assertEquals(Arrays.asList(2, 1, 0), body(permutation).get("result"));
    }
}
