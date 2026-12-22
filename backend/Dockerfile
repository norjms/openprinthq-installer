# syntax=docker/dockerfile:1.7
# The manager from source. Used by the development compose file (target api) and as the reference the
# compiled build is compared against.
#
# The full image also holds the built installer screens (V1-UI-05). They come from the named build context
# `ui`, the frontend folder, so the main context stays ./backend:
#   docker build --build-context ui=frontend -f backend/Dockerfile backend

# The screens are plain files, the same on every processor, so they are built on the build machine's own.
FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS ui-build
WORKDIR /ui
COPY --from=ui package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY --from=ui . .
RUN npm run build && test -f build/200.html

FROM python:3.12-slim-bookworm AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AHI_DATA_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY manager ./manager
EXPOSE 18367
HEALTHCHECK --interval=5s --timeout=3s --start-period=20s --retries=6 CMD ["python", "-m", "manager", "--healthcheck"]
CMD ["python", "-m", "manager"]

FROM api
COPY --from=ui-build /ui/build /app/ui
ENV AHI_UI_DIR=/app/ui
# Which release this is, as in Dockerfile.compiled: only for trying an update with a build from source.
ARG AHI_RELEASE_NUMBER=""
ARG AHI_RELEASE_VERSION=""
ENV AHI_RELEASE_NUMBER=$AHI_RELEASE_NUMBER AHI_RELEASE_VERSION=$AHI_RELEASE_VERSION
