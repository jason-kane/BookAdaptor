FROM node:24-bookworm-slim AS javascript
WORKDIR /opt/test-runner
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

FROM bookadaptor-app:latest
COPY --from=javascript /usr/local/bin/node /usr/local/bin/node
COPY --from=javascript /opt/test-runner/node_modules /opt/test-runner/node_modules
WORKDIR /workspace
ENTRYPOINT ["python", "/workspace/scripts/run_test_suite.py", "unit"]
