# syntax=docker/dockerfile:1
# Servio 3.0 runtime image: API server, MCP server and mock registry servers share one image.
FROM python:3.12.7-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    SERVIO_SPECS_DIR=/app/specs \
    SERVIO_NLTK_DATA_DIR=/opt/servio/nltk_data \
    SERVIO_API_HOST=0.0.0.0 \
    SERVIO_API_PORT=8000 \
    SERVIO_MCP_HOST=0.0.0.0 \
    SERVIO_MCP_PORT=8300

WORKDIR /app

# curl is used by Compose healthchecks and the demo script.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Install the project (README is referenced by pyproject.toml) and copy specs.
COPY pyproject.toml README.md ./
COPY src ./src
COPY specs ./specs
COPY docker ./docker

RUN pip install --upgrade pip \
    && pip install . \
    && chmod +x /app/docker/entrypoint.sh \
    && mkdir -p /opt/servio/nltk_data \
    && python -c "import nltk; nltk.download('wordnet', download_dir='/opt/servio/nltk_data', quiet=True); nltk.download('omw-1.4', download_dir='/opt/servio/nltk_data', quiet=True)" \
    && chmod -R a+rX /opt/servio/nltk_data \
    && useradd --create-home --uid 10001 servio \
    && chown -R servio:servio /app /opt/servio

USER servio

EXPOSE 8000 8300 8101 8102

# Overridden per Compose service (servio-api, servio-registry, or docker/entrypoint.sh).
CMD ["servio-api"]
