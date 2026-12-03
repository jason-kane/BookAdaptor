FROM mcr.microsoft.com/playwright:v1.65.1-noble
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/test-runner
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
WORKDIR /workspace
ENV NODE_PATH=/opt/test-runner/node_modules
ENTRYPOINT ["python3", "/workspace/scripts/run_test_suite.py", "ui"]
