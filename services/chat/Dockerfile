FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements/base.txt requirements/chat.txt requirements/
RUN pip install -r requirements/chat.txt && python -c "from wordfreq import top_n_list; top_n_list('he', 10); top_n_list('en', 10)"
COPY shared/ shared/
COPY services/__init__.py services/
COPY services/chat/ services/chat/
COPY knowledge/__init__.py knowledge/parser.py knowledge/glossary.py knowledge/build_index.py knowledge/
RUN useradd -m -u 10001 app && mkdir -p var knowledge/index && chown -R app /app/var /app/knowledge/index
USER app
EXPOSE 8002
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8002/health')"
CMD ["uvicorn", "--factory", "services.chat.app.main:create_app", "--host", "0.0.0.0", "--port", "8002"]
