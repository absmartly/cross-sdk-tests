FROM node:24-alpine AS sdk-builder

WORKDIR /javascript-sdk
COPY javascript-sdk/package*.json ./
COPY javascript-sdk/ ./
RUN npm install && npm run build && \
    mv "$(npm pack --silent --ignore-scripts)" /tmp/javascript-sdk.tgz

WORKDIR /vue2-sdk
COPY vue2-sdk/package*.json ./
COPY vue2-sdk/ ./
# Build against the pinned javascript-sdk checkout (packed like a registry
# release), not the registry copy the lockfile would pull.
RUN npm install && \
    rm -rf node_modules/@absmartly/javascript-sdk && \
    mkdir -p node_modules/@absmartly/javascript-sdk && \
    tar -xzf /tmp/javascript-sdk.tgz -C node_modules/@absmartly/javascript-sdk --strip-components=1
RUN NODE_OPTIONS=--openssl-legacy-provider npm run build

FROM sdk-builder AS tester
WORKDIR /vue2-sdk
CMD ["npm", "test"]

FROM sdk-builder AS server
WORKDIR /app
COPY cross-sdk-tests/vue2-wrapper/package*.json ./
RUN npm install

# Ensure the local SDKs are properly linked in wrapper's node_modules
RUN rm -rf /app/node_modules/@absmartly/javascript-sdk /app/node_modules/@absmartly/vue2-sdk 2>/dev/null || true && \
    mkdir -p /app/node_modules/@absmartly && \
    ln -sf /javascript-sdk /app/node_modules/@absmartly/javascript-sdk && \
    ln -sf /vue2-sdk /app/node_modules/@absmartly/vue2-sdk

# Symlink Vue to vue2-sdk's node_modules to ensure single Vue instance
RUN rm -rf /vue2-sdk/node_modules/vue /vue2-sdk/node_modules/@absmartly 2>/dev/null || true && \
    mkdir -p /vue2-sdk/node_modules/@absmartly && \
    ln -sf /app/node_modules/vue /vue2-sdk/node_modules/vue && \
    ln -sf /javascript-sdk /vue2-sdk/node_modules/@absmartly/javascript-sdk

COPY cross-sdk-tests/vue2-wrapper/server.js ./
COPY cross-sdk-tests/javascript-wrapper/holdoutSelfTest.js ./
COPY cross-sdk-tests/javascript-wrapper/assignmentRulesSelfTest.js ./
COPY cross-sdk-tests/javascript-wrapper/sharedVariableKeysSelfTest.js ./
COPY cross-sdk-tests/javascript-wrapper/selfTestCapabilities.js ./

FROM server AS wrapper-tests
COPY cross-sdk-tests/javascript-wrapper/capabilities.test.js ./
RUN node --test capabilities.test.js && touch /wrapper-tests.passed

# As in javascript-wrapper/Dockerfile: the marker makes a failing wrapper test fail the image build.
FROM server
COPY --from=wrapper-tests /wrapper-tests.passed /wrapper-tests.passed

EXPOSE 3000

CMD ["node", "server.js"]
