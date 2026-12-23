# syntax=docker/dockerfile:1

# ---- builder: resolve and install Python dependencies into a venv -------------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
COPY pyproject.toml ./
# Install only the dependencies (the code is copied in the runtime stage).
RUN python - <<'PY' > requirements.txt
import tomllib
print("\n".join(tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]))
PY
RUN pip install -r requirements.txt
# The Spanish name recogniser of the visits (docs/spec/visits.md, models/NOTICE.md): in the
# image, never downloaded at run time.
RUN pip install --no-deps "es-core-news-md @ https://github.com/explosion/spacy-models/releases/download/es_core_news_md-3.8.0/es_core_news_md-3.8.0-py3-none-any.whl#sha256=478b8bb3f3e8eb149192f7d80e7cd64f990b7e9bccbc5329df41a57e86326be2"

# ---- runtime -------------------------------------------------------------------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    DATA_DIR=/data \
    TZ=Europe/Madrid

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        postgresql-client tzdata libgl1 libglib2.0-0 \
        sane-utils sane-airscan \
        ffmpeg fonts-roboto rclone rsync \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 1000 phototag \
    && useradd --system --uid 1000 --gid phototag --home /app --shell /usr/sbin/nologin phototag

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
# No model is in the repository or the image (models/remote.json): the one-off «models»
# service downloads them to a NAS folder when deploying (docs/spec/restore-ai.md), so they
# survive rebuilds and the clone and the image stay small. The test stage gets them
# mounted: docker run -v "$PWD/models":/app/models:ro phototag:test
COPY --chown=phototag:phototag . .

RUN mkdir -p /data/scans/inbox /data/scans/processed /data/photos /data/export /data/backups \
        /data/videos /data/music /data/cache /data/models /data/local/thumbs /data/local/previews \
        /data/drive /data/local-copy \
    && chown -R phototag:phototag /data \
    && chmod +x docker/entrypoint.sh \
    && DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput \
    && chown -R phototag:phototag /app/staticfiles

USER phototag
EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["web"]

# ---- test: runtime + dev tools (docker build --target test .) ------------------
FROM runtime AS test
USER root
# gettext: makemessages/compilemessages for the translation catalogs (locale/).
RUN apt-get update && apt-get install -y --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "pytest>=8.3" "pytest-django>=4.9" "ruff>=0.7"
USER phototag
ENTRYPOINT []
CMD ["pytest", "-q", "-p", "no:cacheprovider", "--heavy"]
