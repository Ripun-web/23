# RB WHATSAPP MANAGER - single Python service.
# No Node.js or npm at any stage. Chromium for Playwright is installed at build time.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

COPY . .
RUN mkdir -p /data && chmod 700 /data

# Railway injects PORT. Local runs default to 8000. The app binds 0.0.0.0.
ENV RB_DATA_DIR=/data
EXPOSE 8000

CMD ["python", "start.py"]
