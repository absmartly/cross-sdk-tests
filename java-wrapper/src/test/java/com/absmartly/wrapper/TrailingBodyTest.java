package com.absmartly.wrapper;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;

// The whole application, so application.properties configures the JSON reader as it does in the image.
@SpringBootTest
@AutoConfigureMockMvc
class TrailingBodyTest {
    @Autowired
    private MockMvc mvc;

    @Test
    void aValidObjectFollowedByMoreInputIsUnreadable() throws Exception {
        for (String index : new String[] {"periodIndex", "cycleIndex"}) {
            String route = index.equals("periodIndex") ? "/switchback/assign" : "/switchback/permutation";
            String valid = "{\"clusterUnit\":\"market_1\",\"" + index + "\":\"0\",\"seed\":\"0\",\"armCount\":2}";
            mvc.perform(post(route).contentType(MediaType.APPLICATION_JSON).content(valid)).andExpect(status().isOk());
            for (String extra : new String[] {" x", "{}"}) {
                mvc.perform(post(route).contentType(MediaType.APPLICATION_JSON).content(valid + extra))
                    .andExpect(status().isBadRequest())
                    .andExpect(content().json("{\"error\":\"the request body must be a JSON object\",\"events\":[]}", true));
            }
        }
    }
}
