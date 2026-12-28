# Sandbox image for the C++ execution template: g++, CMake and GoogleTest.
# Build:  docker build -t ala-sandbox-cpp:12-1 runner/images/cpp
# To support more libraries, add their -dev packages here and change the tag.
FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c

RUN apt-get update \
 && apt-get install -y --no-install-recommends g++ cmake make libgtest-dev libgmock-dev \
 && rm -rf /var/lib/apt/lists/*
