# syntax=docker/dockerfile:1.28.0@sha256:bb22d9815c728170f72750f4e5b0d672e06176142e1d602c7e66c050100b7e5b
#
# The iki-worker image: the worker and what runs commands, without any plugin.
# Build from the repository root:
#   docker build -f worker/Dockerfile -t iki-worker .
#
# A deployment builds its own image on top, with its plugins' code and their
# environments (deploy/worker.Dockerfile). Every base image is pinned by
# digest; the runtime stage applies Debian security updates at build time.

ARG RUST_IMAGE=rust:1.93.0-slim-trixie@sha256:760ad1d638d70ebbd0c61e06210e1289cbe45ff6425e3ea6e01241de3e14d08e
ARG DEBIAN_IMAGE=debian:trixie-slim@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2

# micromamba runs commands in conda environments, so their activation scripts run.
FROM mambaorg/micromamba:2.3.3@sha256:800e7ade3ffe29c9a9ac2026163131495f8197c3852e572c5835beb4e8a33cd6 AS micromamba

# --- Build ----------------------------------------------------------------------
# A static (musl) binary, as releases are: the container tier copies it into plugins'
# own images (ADR 0061), whatever C library they have, if any.
FROM ${RUST_IMAGE} AS build
# apt retries, because a name that doesn't resolve on the first try shouldn't fail a build: the
# image builds on machines running several builds at once, where a DNS lookup or a mirror
# connection times out under load. Without this, a build that was only unlucky fails with
# "Temporary failure resolving 'deb.debian.org'" and the whole gate runs again. Eight tries, not
# three: apt backs off between them, so eight keep trying for about two minutes where three gave
# up after about six seconds, and the outages seen on the test machine outlasted six seconds.
ARG APT_RETRY="-o Acquire::Retries=8 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30"
RUN apt-get $APT_RETRY update \
 && apt-get $APT_RETRY install -y --no-install-recommends musl-tools file \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY worker/Cargo.toml worker/Cargo.lock worker/rust-toolchain.toml ./
RUN rustup target add "$(uname -m)-unknown-linux-musl"
COPY worker/crates crates
# The target cache outlives the build, and every checkout built on this machine shares it.
# Cargo calls a crate fresh when its sources are older than its last build there, and COPY
# keeps the checkout's times: a branch checked out before main's last build here would get
# main's binary. So the sources are touched first, and cargo rebuilds Iki's own crates
# from them; their dependencies, from the registry, keep their cached builds. Locked, so
# a build that touched its sources can't run beside another one and get its output.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/src/target,sharing=locked \
    target="$(uname -m)-unknown-linux-musl" \
 && find Cargo.toml Cargo.lock rust-toolchain.toml crates -exec touch {} + \
 && cargo build --release --locked --target "$target" -p iki-worker -p iki-collector \
 && file "target/$target/release/iki-worker" | grep -Eq "static(-pie|ally) linked" \
 && ! file "target/$target/release/iki-worker" | grep -q interpreter \
 && install -m 0755 "target/$target/release/iki-worker" "target/$target/release/iki-collector" /usr/local/bin/

# --- Runtime --------------------------------------------------------------------
FROM ${DEBIAN_IMAGE} AS runtime
ARG APT_RETRY="-o Acquire::Retries=8 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30"
RUN apt-get $APT_RETRY update \
 && apt-get $APT_RETRY upgrade -y --no-install-recommends \
 && apt-get $APT_RETRY install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 iki \
 && useradd --system --uid 10001 --gid iki --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin iki \
 && mkdir -p /opt/iki/plugins /opt/iki/envs /opt/iki/python
COPY --from=build /usr/local/bin/iki-worker /usr/local/bin/iki-collector /usr/local/bin/
COPY --from=micromamba /usr/bin/micromamba /usr/local/bin/micromamba
# Plugin code and environments are root's and read-only to the worker; each
# job writes only in its own directory under IKI_WORK_DIR.
ENV IKI_PLUGINS_DIR=/opt/iki/plugins \
    IKI_WORK_DIR=/tmp/iki-worker \
    MAMBA_ROOT_PREFIX=/opt/iki/mamba
LABEL org.opencontainers.image.title="iki-worker" \
      org.opencontainers.image.source="https://github.com/yogesh-dhande/iki" \
      org.opencontainers.image.licenses="Apache-2.0"
# Numeric UID so Kubernetes can verify runAsNonRoot.
USER 10001:10001
ENTRYPOINT ["iki-worker"]
CMD ["start"]
