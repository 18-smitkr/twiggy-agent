FROM node:22-bookworm-slim AS frontend-build
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.14-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings
WORKDIR /app/backend
COPY backend/requirements-production.lock /tmp/requirements-production.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check \
    -r /tmp/requirements-production.lock
COPY backend/ /app/backend/
COPY mcp-server/ /app/mcp-server/
CMD ["uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]

FROM nginx:stable-alpine AS web
COPY --from=frontend-build /src/frontend/dist/ /usr/share/nginx/html/
COPY deploy/production/nginx.conf /etc/nginx/templates/default.conf.template
