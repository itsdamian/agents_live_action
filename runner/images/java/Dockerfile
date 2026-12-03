# Sandbox image for the Java execution template: JDK 21 + Maven with a pre-filled local
# repository, because the sandbox has no network and Maven needs its plugins even to compile.
# Build:  docker build -t ala-sandbox-java:21-1 runner/images/java
# Extend the warm-up list in warmup/pom.xml (one place) to support more dependencies.
FROM maven:3.9.16-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320

# The local repository lives outside any home directory: the sandbox runs as uid 65534 with a
# read-only root filesystem and HOME=/tmp.
RUN mkdir -p /opt/m2/repository \
 && printf '<settings><localRepository>/opt/m2/repository</localRepository></settings>\n' \
    > /usr/share/maven/ref/settings-docker.xml \
 && cp /usr/share/maven/ref/settings-docker.xml /usr/share/maven/conf/settings.xml

COPY warmup /tmp/warmup
# Online, once, at build time: compile, test (surefire + the JUnit platform provider) and package.
# Maven Central answers 429 (Too Many Requests) when several builds start from the same address, e.g.
# parallel CI jobs, so a failed attempt is retried (up to 5 times, waiting longer each time). Artifacts
# that were already downloaded stay in the local repository, so a retry only fetches what is missing.
RUN cd /tmp/warmup \
 && for attempt in 1 2 3 4 5; do \
      mvn -B -q package && break; \
      if [ "$attempt" = 5 ]; then echo "mvn failed after $attempt attempts" >&2; exit 1; fi; \
      echo "mvn attempt $attempt failed; retrying in $((attempt * 15))s" >&2; sleep $((attempt * 15)); \
    done \
 && rm -rf /tmp/warmup \
 && chmod -R a+rX /opt/m2

# No ENTRYPOINT/CMD of its own: the runner starts it with "sleep" and execs the commands.
