# The TORQVA application image: the backend plus the built frontend, for Simulation and analysis. No serial device, no firmware build tools, and no Edge AI
# toolchain (backend/requirements-edge-ai.txt). Build from the repository root: docker compose build. See docs/deployment/DOCKER.md.
# Base images are pinned by digest; to move them, `docker buildx imagetools inspect <tag>` and replace both the tag comment and the digest.

# node:24-slim
FROM node@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS frontend
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/vite.config.js ./
COPY frontend/public ./public
COPY frontend/src ./src
RUN npx vite build

# python:3.13-slim
FROM python@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS python-build
RUN python -m venv /opt/venv
COPY docker/app/build-requirements.lock backend/requirements.lock /tmp/
# Some locked packages ship only as source. They are built with the hashed build tools below, not with whatever an isolated build environment would download.
RUN /opt/venv/bin/pip install --no-cache-dir --require-hashes -r /tmp/build-requirements.lock \
 && /opt/venv/bin/pip install --no-cache-dir --require-hashes --no-build-isolation -r /tmp/requirements.lock \
 && /opt/venv/bin/pip uninstall -y setuptools wheel packaging pip

# python:3.13-slim
FROM python@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
# The system pip is not needed at run time.
RUN python -m pip uninstall -y pip \
 && useradd --uid 10001 --user-group --no-create-home --home-dir /tmp --shell /usr/sbin/nologin torqva \
 && mkdir /data && chown torqva:torqva /data && chmod 0700 /data
COPY --from=python-build /opt/venv /opt/venv

# The repository layout is kept: the backend finds config, docs and firmware sources relative to its own files.
WORKDIR /app
COPY README.md ./
COPY config ./config
COPY docs ./docs
COPY firmware ./firmware
COPY backend/main.py ./backend/
COPY backend/torqva ./backend/torqva
COPY --from=frontend /frontend/dist ./frontend/dist
COPY docker/app/entrypoint.py docker/app/healthcheck.py ./docker/
# Compiled here because the file system is read-only at run time.
RUN /opt/venv/bin/python -m compileall -q /app/backend /app/docker

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/backend \
    HOME=/tmp \
    TORQVA_DATA_DIR=/data \
    TORQVA_SECRETS_DIR=/data/secrets \
    TORQVA_FRONTEND_DIST=/app/frontend/dist \
    TORQVA_AUTOCONNECT=0
# Named volumes copy the ownership of /data when they are first created.
VOLUME ["/data"]
USER 10001:10001
WORKDIR /app/backend
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["python", "/app/docker/healthcheck.py"]
ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
