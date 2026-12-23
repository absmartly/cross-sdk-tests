FROM gradle:8.5-jdk11 AS sdk-builder

WORKDIR /build

# SDK_SOURCE_DIR lets local validation point at an unreleased SDK checkout (e.g. a
# feature-branch worktree) that sits alongside cross-sdk-tests in the build context.
# CI clones the 1.x line (sdk-branches.sh "java-sdk-v1") into the "java-sdk-v1" sibling; see
# docker-compose.local-sdk.yml for the override, which takes the directory from JAVA_SDK_V1_DIR.
ARG SDK_SOURCE_DIR=java-sdk-v1

COPY ${SDK_SOURCE_DIR} /build/java-sdk
# Install the jar into the local Maven repo under the version the SDK's own pom
# declares (java-sdk VERSION), and record it for the wrapper build. A mismatch
# between the path version and the pom version makes Gradle ignore mavenLocal
# and silently resolve the released core-api from Maven Central instead.
RUN cd /build/java-sdk && ./gradlew :core-api:jar :core-api:generatePomFileForReleasePublication -x test && \
    POM=/build/java-sdk/core-api/build/publications/release/pom-default.xml && \
    CORE_API_VERSION=$(sed -n 's:^  <version>\(.*\)</version>$:\1:p' "$POM" | head -1) && \
    test -n "$CORE_API_VERSION" && \
    DEST=/root/.m2/repository/com/absmartly/sdk/core-api/${CORE_API_VERSION} && \
    mkdir -p "$DEST" && \
    cp /build/java-sdk/core-api/build/libs/core-api.jar "$DEST/core-api-${CORE_API_VERSION}.jar" && \
    cp "$POM" "$DEST/core-api-${CORE_API_VERSION}.pom" && \
    echo "$CORE_API_VERSION" > /root/.m2/core-api.version
# The java-sdk commit, reported by GET /health; empty when the tree is modified, git status fails
# or it is not a git checkout, so a recording cannot claim a pinned commit it was not built from.
# A linked worktree (SDK_SOURCE_DIR) copies only its .git pointer, not the metadata it refers to,
# so it reports no commit: record shared-variable-key scenarios from a standalone clone.
# Dockerfile.dockerignore also keeps out the local Git configuration and reftable refs, so a checkout that
# needs them to resolve HEAD or to look clean reports no commit.
RUN cd /build/java-sdk && \
    if head=$(git rev-parse HEAD 2>/dev/null) && status=$(git status --porcelain 2>/dev/null) \
        && [ -z "$status" ]; then echo "$head"; fi > /root/.m2/sdk-commit.txt

FROM gradle:8.5-jdk17 AS builder

WORKDIR /build

COPY --from=sdk-builder /root/.m2 /root/.m2
COPY cross-sdk-tests/java-v1-wrapper /build/java-wrapper
RUN mkdir -p /build/java-wrapper/src/main/resources && \
    cp /root/.m2/sdk-commit.txt /build/java-wrapper/src/main/resources/sdk-commit.txt
RUN cd /build/java-wrapper && gradle test bootJar --no-daemon

# core-api's own tests run on the JDK that can build it, not the wrapper's.
FROM sdk-builder AS tester
WORKDIR /build/java-sdk
RUN ./gradlew :core-api:compileTestJava -x test
CMD ["./gradlew", ":core-api:test", "--rerun-tasks"]

FROM amazoncorretto:17

WORKDIR /app

COPY --from=builder /build/java-wrapper/build/libs/*.jar /app/app.jar

EXPOSE 3000

CMD ["java", "-jar", "/app/app.jar"]
