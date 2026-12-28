# Sandbox image for the Node.js and TypeScript execution templates: Node, tsc and Node's own types.
# Build:  docker build -t ala-sandbox-node:24-1 runner/images/node
# To support more packages, add them here and change the tag.
FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202

# /node_modules, because Node and tsc look for node_modules in every parent of the project's folder.
RUN mkdir /opt/tools && cd /opt/tools && npm init -y >/dev/null \
 && npm install --no-audit --no-fund --save-exact typescript@7.1.2 @types/node@24.19.5 \
 && npm cache clean --force && ln -s /opt/tools/node_modules /node_modules
ENV PATH=/node_modules/.bin:$PATH
COPY --chmod=755 node-test /usr/local/bin/node-test
