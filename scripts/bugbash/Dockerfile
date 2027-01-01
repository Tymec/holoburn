# The app image plus what the mock scenarios need and the app image leaves out: the script that makes the test files
# and httpx (the seeder fills the library through FastAPI's test client). Only for bug bashes, never published.
ARG BASE=holodisc-test:latest
FROM ${BASE}
RUN pip install --no-cache-dir httpx
# /app is the app folder, so the seeder looks for the scripts in /scripts.
COPY scripts/mock_assets /scripts/mock_assets
