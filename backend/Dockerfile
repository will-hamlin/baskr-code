# baskr backend — container image
# Python 3.13: 3.14 has no prebuilt ml-dtypes wheel (redisvl dep) and fails to build.
FROM python:3.13-slim

# pymupdf and hiredis build cleanly from wheels on slim; no extra apt deps needed.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install deps first for layer caching.
COPY requirements.lock .
RUN python -m pip install --require-hashes -r requirements.lock

# App code.
COPY . .

# A container platform can set its own $PORT.
ENV PORT=8000
EXPOSE 8000

# Shell form so $PORT expands at runtime.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT}
