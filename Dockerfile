# One image: the API, the worker, and the console at the same address.
FROM node:22-alpine AS console
WORKDIR /web
COPY apps/web/package.json apps/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY apps/web ./
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[postgres]" "alembic>=1.14" && useradd --create-home --uid 10001 invarpay \
 && mkdir /data && chown invarpay /data
COPY alembic.ini ./
COPY migrations ./migrations
COPY --from=console /web/out ./console
USER invarpay
ENV CONSOLE_DIR=/app/console DATABASE_URL=sqlite:////data/invarpay.db
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=4s --start-period=40s \
  CMD python -c "import os,urllib.request as r; r.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/health/ready')"
CMD ["sh", "-c", "exec invarpay serve --host 0.0.0.0 --port ${PORT:-8000}"]
