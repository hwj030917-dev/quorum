# Quorum — stdlib-only Python app (no pip install)
FROM python:3.12-slim

WORKDIR /app
COPY . /app

ENV PORT=8080 \
    QUORUM_HOST=0.0.0.0 \
    QUORUM_DB=/tmp/quorum.db

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/api/health',timeout=4)" || exit 1

CMD ["sh", "-c", "python3 -m quorum serve --host 0.0.0.0 --port ${PORT:-8080}"]
