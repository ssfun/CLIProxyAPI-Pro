ARG GITHUB_TOKEN=""

FROM debian:bookworm@sha256:1d04200c2ece1d4d75a2a6f8e11ebce7d86a2ae28b34bb2c9cbb3ee9f4953e75 AS management

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl jq; \
    rm -rf /var/lib/apt/lists/*

ARG GITHUB_TOKEN
ARG PRO_MANAGEMENT_REPO=ssfun/CLIProxyAPI-Pro
ARG PRO_MANAGEMENT_VERSION=""
ARG PRO_MANAGEMENT_DIGEST=""

RUN set -eux; \
    auth_header=""; \
    if [ -n "$GITHUB_TOKEN" ]; then auth_header="Authorization: Bearer $GITHUB_TOKEN"; fi; \
    management_release_endpoint="latest"; \
    if [ -n "$PRO_MANAGEMENT_VERSION" ]; then \
      management_release_endpoint="tags/${PRO_MANAGEMENT_VERSION}"; \
    fi; \
    if [ -n "$auth_header" ]; then \
      management_asset_api="$(curl -fsSL -H "$auth_header" "https://api.github.com/repos/${PRO_MANAGEMENT_REPO}/releases/${management_release_endpoint}" | jq -er '[.assets[] | select(.name == "management.html") | .url][0]')"; \
      curl -fsSL -H "$auth_header" -H "Accept: application/octet-stream" "$management_asset_api" -o /tmp/pro-management.html; \
    elif [ -n "$PRO_MANAGEMENT_VERSION" ]; then \
      curl -fsSL --retry 3 "https://github.com/${PRO_MANAGEMENT_REPO}/releases/download/${PRO_MANAGEMENT_VERSION}/management.html" -o /tmp/pro-management.html; \
    else \
      management_asset_api="$(curl -fsSL "https://api.github.com/repos/${PRO_MANAGEMENT_REPO}/releases/${management_release_endpoint}" | jq -er '[.assets[] | select(.name == "management.html") | .url][0]')"; \
      curl -fsSL -H "Accept: application/octet-stream" "$management_asset_api" -o /tmp/pro-management.html; \
    fi; \
    test -s /tmp/pro-management.html; \
    if [ -n "$PRO_MANAGEMENT_DIGEST" ]; then \
      test "${PRO_MANAGEMENT_DIGEST#sha256:}" != "$PRO_MANAGEMENT_DIGEST"; \
      echo "${PRO_MANAGEMENT_DIGEST#sha256:}  /tmp/pro-management.html" | sha256sum -c -; \
    fi

FROM golang:1.27-bookworm@sha256:ce59b41415e2524ae99926fe1f37ce48ba8c194dcbd2a56a65436cdcefa2bd34 AS builder

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl jq python3 build-essential git; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /src/CLIProxyAPI

ARG CLIPROXY_REPO=router-for-me/CLIProxyAPI
ARG CLIPROXY_VERSION=""
ARG CLIPROXY_COMMIT=""
ARG GITHUB_TOKEN

RUN set -eux; \
    auth_header=""; \
    if [ -n "$GITHUB_TOKEN" ]; then auth_header="Authorization: Bearer $GITHUB_TOKEN"; fi; \
    if [ -z "$CLIPROXY_VERSION" ]; then \
      if [ -n "$auth_header" ]; then \
        CLIPROXY_VERSION="$(curl -fsSL -H "$auth_header" "https://api.github.com/repos/${CLIPROXY_REPO}/releases/latest" | jq -r '.tag_name')"; \
      else \
        CLIPROXY_VERSION="$(curl -fsSL "https://api.github.com/repos/${CLIPROXY_REPO}/releases/latest" | jq -r '.tag_name')"; \
      fi; \
    fi; \
    test -n "$CLIPROXY_VERSION"; \
    test "$CLIPROXY_VERSION" != "null"; \
    source_ref="${CLIPROXY_COMMIT:-refs/tags/${CLIPROXY_VERSION}}"; \
    curl -fsSL "https://github.com/${CLIPROXY_REPO}/archive/${source_ref}.tar.gz" -o /tmp/cliproxy.tar.gz; \
    tar -xzf /tmp/cliproxy.tar.gz --strip-components=1 -C /src/CLIProxyAPI; \
    rm /tmp/cliproxy.tar.gz; \
    echo "$CLIPROXY_VERSION" > /tmp/cliproxy-version

COPY cliproxyapi-pro-core/embeddedusage /tmp/embeddedusage
COPY cliproxyapi-pro-core/patches /tmp/patches

RUN python3 /tmp/patches/apply_upstream_patches.py

RUN go mod tidy

ARG CLIPROXY_BUILD_VERSION=""
ARG SOURCE_DATE_EPOCH=""
ARG TARGETOS
ARG TARGETARCH

RUN set -eux; \
    CLIPROXY_SOURCE_VERSION="$(cat /tmp/cliproxy-version)"; \
    if [ -z "$CLIPROXY_BUILD_VERSION" ]; then CLIPROXY_BUILD_VERSION="$CLIPROXY_SOURCE_VERSION"; fi; \
    if [ -n "$SOURCE_DATE_EPOCH" ]; then \
      BUILD_DATE="$(date -u -d "@${SOURCE_DATE_EPOCH}" +%Y-%m-%dT%H:%M:%SZ)"; \
    else \
      BUILD_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"; \
    fi; \
    CGO_ENABLED=1 GOOS=${TARGETOS:-linux} GOARCH=${TARGETARCH:-amd64} go build -buildvcs=false -trimpath \
      -ldflags="-s -w -X 'main.Version=${CLIPROXY_BUILD_VERSION}' -X 'main.Commit=release-${CLIPROXY_SOURCE_VERSION}' -X 'main.BuildDate=${BUILD_DATE}'" \
      -o /out/CLIProxyAPI ./cmd/server/

FROM debian:bookworm@sha256:1d04200c2ece1d4d75a2a6f8e11ebce7d86a2ae28b34bb2c9cbb3ee9f4953e75

ARG TARGETARCH

RUN mkdir -p /CLIProxyAPI/usage /CLIProxyAPI/static

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl tzdata; \
    rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/komari-monitor/komari-agent:latest /app/komari-agent /CLIProxyAPI/komari-agent

WORKDIR /CLIProxyAPI

COPY --from=builder /out/CLIProxyAPI /CLIProxyAPI/CLIProxyAPI
COPY --from=builder /src/CLIProxyAPI/config.example.yaml /CLIProxyAPI/config.example.yaml
COPY --from=management /tmp/pro-management.html /CLIProxyAPI/static/management.html
COPY cliproxyapi-pro-core/entrypoint.sh /CLIProxyAPI/entrypoint.sh

ENV TZ=Asia/Shanghai
ENV MANAGEMENT_STATIC_PATH=/CLIProxyAPI/static/management.html
ENV USAGE_DATA_DIR=/CLIProxyAPI/usage
ENV USAGE_DB_PATH=/CLIProxyAPI/usage/usage.sqlite
ENV USAGE_BATCH_SIZE=100
ENV USAGE_POLL_INTERVAL_MS=500
ENV USAGE_QUERY_LIMIT=50000
ENV USAGE_QUEUE_RETENTION_SECONDS=3600
ENV USAGE_QUEUE_MAX_ITEMS=100000
ENV USAGE_QUEUE_MAX_BYTES=268435456

VOLUME ["/CLIProxyAPI/usage"]

EXPOSE 8317

RUN chmod -R 777 /CLIProxyAPI && chmod +x /CLIProxyAPI/entrypoint.sh

CMD ["/CLIProxyAPI/entrypoint.sh"]
