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

ENV TZ=Asia/Shanghai

WORKDIR /app

COPY --from=builder /src/target/release/weekend-radar /app/weekend-radar
COPY --from=web /web/dist /app/web/dist
COPY config.ini /app/config.ini
COPY docs /app/docs
RUN mkdir -p /app/data/reports

VOLUME ["/app/data"]

ENTRYPOINT ["/app/weekend-radar"]
CMD ["--plan"]
