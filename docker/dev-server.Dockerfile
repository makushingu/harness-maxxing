FROM node:22-bookworm-slim AS node-runtime

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# The API installs OpenCode's pinned Linux package with npm into its persistent state volume.
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_NO_MANAGED_PYTHON=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app/server
COPY server/pyproject.toml server/uv.lock ./
COPY server/maxxing ./maxxing
RUN uv sync --frozen --no-dev

ENV PATH="/opt/venv/bin:$PATH"
EXPOSE 8801
