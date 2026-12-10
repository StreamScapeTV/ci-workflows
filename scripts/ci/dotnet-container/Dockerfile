# Central fixed toolchain profile of the .NET container workflow (ci-dotnet.yml, ci-workflows #1302).
# Not a repository input: a repository's tracked .ci/<stage>.sh runs inside this image and owns every product
# command; the image only makes the toolchain those scripts check for (dotnet, node/corepack, helm, python3, git)
# available. Everything is pinned: the .NET SDK image by digest, Node and Helm by version and SHA-256.
# The Playwright system libraries of Chromium (ui-test, #1303) are installed here as root, because a stage runs as the runner uid
# without sudo and `playwright install --with-deps` cannot install packages there; the Chromium binary itself is downloaded by the
# repository's own .ci/test-ui.sh at run time into the ephemeral home (no browser is baked into the image).
# Change a pin here (reviewed) and in docs/ci-conventions/dotnet.md together.
FROM mcr.microsoft.com/dotnet/sdk@sha256:aff8e56307cc2389d1b07d60a2d9512402361d445be6e24630e1edf89ae50bcd

ARG NODE_VERSION=22.23.2
ARG NODE_SHA256=b294a556e639d64338823920e5866c21c02741742d2e1529ee1a225c1ec9252a
ARG HELM_VERSION=3.18.6
ARG HELM_SHA256=3f43c0aa57243852dd542493a0f54f1396c0bc8ec7296bbb2c01e802010819ce
ARG PLAYWRIGHT_VERSION=1.63.0

USER root
RUN set -eux; \
    test "$(uname -m)" = x86_64; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3 jq ca-certificates curl git; \
    rm -rf /var/lib/apt/lists/*; \
    curl -fsSL -o /tmp/node.tar.gz "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.gz"; \
    echo "${NODE_SHA256}  /tmp/node.tar.gz" | sha256sum --check --strict -; \
    tar -xzf /tmp/node.tar.gz -C /usr/local --strip-components=1 --exclude=CHANGELOG.md --exclude=README.md --exclude=LICENSE; \
    rm /tmp/node.tar.gz; \
    corepack enable; \
    curl -fsSL -o /tmp/helm.tar.gz "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz"; \
    echo "${HELM_SHA256}  /tmp/helm.tar.gz" | sha256sum --check --strict -; \
    tar -xzf /tmp/helm.tar.gz -C /usr/local/bin --strip-components=1 linux-amd64/helm; \
    rm /tmp/helm.tar.gz; \
    npm_config_cache=/tmp/npm-cache npx --yes "playwright@${PLAYWRIGHT_VERSION}" install-deps chromium; \
    rm -rf /tmp/npm-cache /var/lib/apt/lists/*; \
    dotnet --version; node --version; corepack --version; helm version --short; python3 --version; git --version
