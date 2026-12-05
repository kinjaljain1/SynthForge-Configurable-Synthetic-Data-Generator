# SynthForge: one image that serves the web app (wizard UI) and its API together, and runs the tests.
#
#   docker build -t synthforge .
#   docker run --rm -p 8080:8080 --env-file .env.example synthforge           # http://localhost:8080
#   docker run --rm --network=none synthforge python -m pytest -q code/test   # tests, offline
#
# Layout inside the image mirrors the repo, so the server finds the web app without configuration:
#   /app/code/src       the synthforge package (on PYTHONPATH)
#   /app/code/frontend  the no-build web app, inlined by the server on each request to GET /
#   /app/code/test      the pytest suite
#   /app/docs/Data and FAQs/UC08_SynthForge_Sample_Data.zip   the organisers' samples, used by the tests
# Everything is installed at build time; running the app or the tests needs no network.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/code/src \
    PYTEST_ADDOPTS="-p no:cacheprovider" \
    APP_PORT=8080

WORKDIR /app

# Dependencies first, so code changes do not reinstall them (pytest and httpx included for the tests).
COPY code/requirements.txt code/requirements.txt
RUN pip install --no-compile -r code/requirements.txt

# Only committed source paths (see .dockerignore, which allow-lists the same paths).
COPY code/src code/src
COPY code/frontend code/frontend
COPY code/test code/test
COPY ["docs/Data and FAQs/UC08_SynthForge_Sample_Data.zip", "docs/Data and FAQs/UC08_SynthForge_Sample_Data.zip"]

# Non-root user. The code stays root-owned and read-only to it; jobs and runs are written to /tmp
# (hence no pytest cache, see PYTEST_ADDOPTS above).
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin synthforge
USER synthforge

EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('APP_PORT', '8080'), timeout=4)" || exit 1

# Shell form via sh -c so APP_PORT from the environment is honoured; exec keeps python as PID 1 for signals.
CMD ["sh", "-c", "exec python -m synthforge serve --host 0.0.0.0 --port \"${APP_PORT:-8080}\""]
