# syntax=docker/dockerfile:1.29

# The course evaluation captcha reader (serve.py). ddddocr's model ships inside
# its wheel, so nothing is downloaded at start.

FROM python:3.13-slim-bookworm

# Pinned by tag and digest like the backend's, and bumped by Renovate.
COPY --from=ghcr.io/astral-sh/uv:0.12.24@sha256:3af4716e991d6956a41e573eab705d0ee08500cd829ed30293eb8472f372c65a /uv /usr/local/bin/

WORKDIR /app
ENV UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

COPY serve.py ./

RUN groupadd --system --gid 10001 tigerduck \
    && useradd --system --uid 10001 --gid tigerduck --no-create-home \
        --home-dir /nonexistent --shell /usr/sbin/nologin tigerduck
USER tigerduck

EXPOSE 40003
CMD ["/app/.venv/bin/python", "serve.py"]
