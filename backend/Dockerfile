# Playwright 1.52.0 supports Debian 12; keep the base on bookworm.
FROM python:3.12-slim-bookworm

WORKDIR /app

ENV PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m playwright install --with-deps chromium
# Thai fonts for the server-rendered weekly orders PDF.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-thai-tlwg \
    && rm -rf /var/lib/apt/lists/*

COPY app/ ./app/

CMD ["python", "-m", "app.jobs.pos_sales_job"]