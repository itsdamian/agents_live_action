# Sandbox image for the Rust execution template: the stable toolchain and rustfmt.
# Build:  docker build -t ala-sandbox-rust:1.100-1 runner/images/rust
FROM rust:1-slim-bookworm@sha256:47145dcd375f5f2a29b245a79009b5a341c6001cf42e9bff5f5e5ab9f4abf16a

RUN rustup component add rustfmt && chmod -R a+rX /usr/local/rustup /usr/local/cargo
