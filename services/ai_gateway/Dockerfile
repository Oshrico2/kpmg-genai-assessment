FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements/base.txt requirements/gateway.txt requirements/
RUN pip install -r requirements/gateway.txt
COPY shared/ shared/
COPY services/__init__.py services/
COPY services/ai_gateway/ services/ai_gateway/
RUN useradd -m -u 10001 app && mkdir -p var && chown -R app /app/var
USER app
EXPOSE 8003
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8003/health')"
CMD ["uvicorn", "--factory", "services.ai_gateway.app.main:create_app", "--host", "0.0.0.0", "--port", "8003"]
