ARG NODE_IMAGE=node:22-bookworm-slim
FROM ${NODE_IMAGE}

ARG PI_PACKAGE=@earendil-works/pi-coding-agent
ARG PI_VERSION=1.10.0

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    git \
    python3 \
    python3-pip \
    python3-pytest \
    python3-venv \
  && rm -rf /var/lib/apt/lists/*

RUN npm install -g --ignore-scripts "${PI_PACKAGE}@${PI_VERSION}" \
  && npm cache clean --force

COPY docker/eval-agent.sh /usr/local/bin/eval-agent
COPY docker/eval-proxy.mjs /usr/local/bin/eval-proxy.mjs
RUN chmod 0755 /usr/local/bin/eval-agent /usr/local/bin/eval-proxy.mjs

WORKDIR /workspace
CMD ["pi"]
