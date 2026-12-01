FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/vrp
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY migraciones ./migraciones
COPY scripts ./scripts
COPY alembic.ini ./
RUN useradd --system --uid 10001 vrp && mkdir -p /srv/vrp/datos && chown -R vrp /srv/vrp
USER vrp
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/listo')"
# Cada proceso uvicorn corre su propio despachador + pool de solvers; la cola en PostgreSQL los coordina.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
