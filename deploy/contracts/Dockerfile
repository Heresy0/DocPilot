FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install local OCR tools with both contract languages available offline at runtime.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=5 -o Acquire::https::Timeout=60 -o APT::Update::Error-Mode=any update \
    && apt-get -o Acquire::Retries=5 -o Acquire::https::Timeout=60 install --no-install-recommends -y \
        poppler-utils \
        tesseract-ocr \
        tesseract-ocr-chi-sim \
        tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-contracts.txt ./
RUN python -m pip install -r requirements-contracts.txt \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app app \
    && install -d -o app -g app /app/data/contracts

COPY backend backend

USER app
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.app.contracts.main:app", "--host", "0.0.0.0", "--port", "8000"]
