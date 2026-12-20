# Nhaav Maritime backend — production container.
#
# Installs the SYSTEM OCR dependencies (tesseract-ocr, poppler-utils) that the
# document pipeline requires — these cannot go into the Python requirements
# files. There is
# NO OCR runtime preflight in app/main.py: this image provides the binaries, but
# a non-Docker deployment must install them itself or OCR jobs will fail at run
# time while the process still reports healthy.
#
# Required runtime environment (dashboard → Variables):
#   ENVIRONMENT=production, DATABASE_URL, JWT_SECRET, CORS_ORIGINS,
#   FRONTEND_URL, EMAIL_BACKEND=smtp + EMAIL_HOST/EMAIL_FROM/EMAIL_HOST_USER/
#   EMAIL_HOST_PASSWORD, or EMAIL_BACKEND=resend + RESEND_API_KEY/EMAIL_FROM,
#   PAYMENT_BANK_ACCOUNT_HOLDER/PAYMENT_BANK_NAME/
#   PAYMENT_BANK_ACCOUNT_NUMBER/PAYMENT_BANK_IFSC
# No secrets are baked into the image.
#
# IMPORTANT — uploaded files (verification documents, company brochures,
# payment receipts) are stored through app/services/storage_service.py.
# Production MUST set STORAGE_BACKEND=s3 together with S3_BUCKET,
# S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY (plus S3_REGION, and
# S3_ENDPOINT_URL for Supabase Storage / R2 / MinIO). The app refuses to boot
# in production with the local backend, because a container filesystem is
# discarded on every redeploy. STORAGE_BACKEND=local remains supported for
# development and staging, where /app/uploads can be mounted as a volume.

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# System dependencies:
#   tesseract-ocr      -> OCR engine binary used by pytesseract
#   poppler-utils      -> pdftoppm/pdfinfo used by pdf2image (scanned PDFs)
#   libglib2.0-0 libgl1 -> runtime libs opencv needs on slim images
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        poppler-utils \
        libglib2.0-0 \
        libgl1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Production runtime dependencies come from the verified, hash-pinned lock.
# requirements.txt stays the human-edited input and includes test tooling.
# Regenerate the lock per ops/PRODUCTION_DEPENDENCY_LOCK.md.
COPY requirements.production.lock.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.production.lock.txt

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

# Non-root runtime user
RUN useradd --create-home appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

# Migrations are NOT run automatically. Set RUN_MIGRATIONS_ON_START=true only
# when you deliberately want this container to apply them on boot; otherwise
# apply `alembic upgrade head` as a reviewed release step before the new image
# receives traffic. Schema is never created/mutated by the application itself;
# DATABASE_URL must point at a live PostgreSQL.
CMD ["sh", "-c", "if [ \"$RUN_MIGRATIONS_ON_START\" = \"true\" ]; then alembic upgrade head; fi && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
