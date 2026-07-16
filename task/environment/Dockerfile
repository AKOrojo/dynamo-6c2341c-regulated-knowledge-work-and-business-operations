# Pin the base image by digest.  This is one of the pre-approved
# TB2 base images; the agent and the verifier share this single
# image, and the verifier's test dependencies (pytest,
# pytest-json-ctrf, rapidfuzz) are baked in here so test.sh installs
# nothing at verify time.
FROM public.ecr.aws/docker/library/python:3.13-slim-bookworm@sha256:01f42367a0a94ad4bc17111776fd66e3500c1d87c15bbd6055b7371d39c124fb

# System packages.  Don't pin apt versions (they go stale); update
# the index and clean the list in the same layer.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Pinned Python packages.  The agent uses rapidfuzz for entity
# resolution; the verifier needs pytest + pytest-json-ctrf.  Both
# are baked into the shared image so test.sh never has to install
# anything at verify time.
RUN pip install --no-cache-dir \
    rapidfuzz==3.14.5 \
    pytest==8.4.1 \
    pytest-json-ctrf==0.3.5

WORKDIR /app

# Copy only the seed data into the agent image.  The verifier overlays
# /tests/ at verify time; solution/ is never copied.
COPY environment/data/ /app/data/

# Pre-create the parent directory of every output the agent must
# write.  This also gives a clean working directory for the agent.
RUN mkdir -p /app/output

# Set environment variables that the agent's solution and the
# verifier's tests read (with sensible defaults baked in so the
# agent's /solution/solve.sh and /tests/test.sh Just Work when
# Harbor mounts them at their canonical paths).
ENV DYNAMO_DATA_DIR=/app/data
ENV DYNAMO_OUT_DIR=/app/output
ENV DYNAMO_TESTS_DIR=/tests
ENV DYNAMO_OUTPUT_DIR=/app/output
