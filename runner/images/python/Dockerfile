# Sandbox image for the Python execution template: CPython and pytest (the sandbox has no network).
# Build:  docker build -t ala-sandbox-python:3.13-1 runner/images/python
# To support more packages, add them here and change the tag.
FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7

RUN pip install --no-cache-dir --root-user-action=ignore pytest==9.2.0
