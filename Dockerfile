# ---------- 第一阶段：构建前端 ----------
FROM node:20-alpine AS web

WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---------- 第二阶段：构建 Rust 二进制 ----------
FROM rust:1-bookworm AS builder

WORKDIR /src
COPY Cargo.toml Cargo.lock* ./
COPY src/ ./src/
RUN cargo build --release

# ---------- 第三阶段：运行时镜像 ----------
FROM debian:bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Shanghai \
    RADAR_CONFIG_DIR=/app/data/config

WORKDIR /app

COPY --from=builder /src/target/release/weekend-radar /app/weekend-radar
COPY --from=web /web/dist /app/web/dist
COPY config.ini /app/config.ini
COPY docs /app/docs
RUN groupadd --system radar && useradd --system --gid radar --home-dir /app --shell /usr/sbin/nologin radar \
    && mkdir -p /app/data/reports /app/data/config \
    && chown -R radar:radar /app

USER radar
VOLUME ["/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD bash -c 'exec 3<>/dev/tcp/127.0.0.1/8000 && printf "GET /api/health HTTP/1.0\r\nHost: localhost\r\n\r\n" >&3 && grep -q "\"status\":\"ok\"" <&3'

ENTRYPOINT ["/app/weekend-radar"]
CMD ["--plan"]
