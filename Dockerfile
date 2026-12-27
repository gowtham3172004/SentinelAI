# Sentinel AI service image: ingest API, detection, the worker (investigations, notifications)
# and the operator CLI. Runtime dependencies are installed from the lockfile with hash checking.
FROM python:3.12-slim AS build
RUN pip install --no-cache-dir uv==0.13.6
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src ./src
RUN uv export --frozen --no-dev --no-emit-project --format requirements-txt -o /requirements.txt \
 && uv build --wheel --out-dir /dist

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SENTINELAI_DATA_DIR=/data
# git: code intelligence reads repository mirrors through git objects (never a working tree).
# docker-cli (client only, no daemon): drives the opt-in sandbox on a host or remote daemon.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git docker-cli openssh-client \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /requirements.txt /tmp/requirements.txt
COPY --from=build /dist/*.whl /tmp/
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt \
 && pip install --no-cache-dir --no-deps /tmp/*.whl \
 && rm -f /tmp/*.whl /tmp/requirements.txt \
 && useradd --uid 10002 --create-home sentinel \
 && install -d -o 10002 -g 10002 /data
USER 10002
VOLUME ["/data"]
ENTRYPOINT ["sentinelai"]
CMD ["--help"]
