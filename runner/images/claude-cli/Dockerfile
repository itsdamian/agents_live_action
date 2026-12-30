# Claude Code for the session lines (specs/claude-session-lines, plan S5): one executable and its hook.
# The runner copies /opt/claude into a volume and mounts that read-only into the image of the project's
# language, so no language needs an image of its own.
# Another version: change it here, the tag in compose.runner.yml and in runner/sessions.py, and run the
# session tests; gateway/rules.py lists what this version sends.
FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS build
RUN npm install -g --no-audit --no-fund @anthropic-ai/claude-code@2.1.358 \
 && mkdir /opt/claude && cp -L /usr/local/bin/claude /opt/claude/claude
COPY --chmod=755 guard.sh /opt/claude/
COPY --chmod=644 settings.json /opt/claude/

FROM debian:bookworm-slim
COPY --from=build /opt/claude /opt/claude
CMD ["/opt/claude/claude", "--version"]
