# Production dependency lock

Status: **adopted (Phase 3C).** The production `Dockerfile` installs
`requirements.production.lock.txt` with `pip install --require-hashes`.

## Files

- `requirements.txt` is the human-edited input. It still lists `pytest`, which
  is test-only.
- `requirements.lock.txt` is a full development/audit environment snapshot. It
  includes test and audit tooling and is not used by the production image.
- `requirements.production.lock.txt` is the runtime-only lock. It contains 64
  exact `==` pins, each with a SHA-256 hash. It excludes `pytest` and
  test/audit tooling.
- `Dockerfile` keeps `python:3.13-slim`, the OCR system packages
  (`tesseract-ocr`, `poppler-utils`, `libglib2.0-0`, `libgl1`), non-root
  `appuser`, the existing `CMD`, and `RUN_MIGRATIONS_ON_START` behaviour. It
  copies the lock and runs
  `pip install --no-cache-dir --require-hashes -r requirements.production.lock.txt`.
- `.dockerignore` keeps secrets and local data out of the build context:
  `.env*`, uploads, receipts, backups, database/SQL files, tests,
  `app/test_*.py`, development requirements, VCS metadata and editor files.

## Hash pins and target architecture

- The hashes were resolved in `python:3.13-slim` on Linux `amd64` (CPython
  3.13, manylinux x86_64) with
  `pip install --dry-run --ignore-installed --only-binary=:all: --report`.
- All 64 packages resolve to wheels. No source distribution fallback is
  needed, and every pin has one SHA-256 hash.
- The lock includes all runtime transitive dependencies. `pytest` and audit
  tooling are not in the production lock.
- Hashes are platform-specific. A build for another architecture (for example
  `linux/arm64`) must regenerate the lock on that platform. `--require-hashes`
  fails closed on a hash mismatch; do not reuse `amd64` hashes for another
  architecture.

## Verification (Phase 3C)

The actual repository `Dockerfile` was built in an isolated context with
synthetic decoy files (`.env`, `uploads/`, `backups/`, `local.db`, `tests/`).

- Image build: exit 0.
- Image `/app` contains only `alembic/`, `alembic.ini`, `app/` and
  `requirements.production.lock.txt`. The decoy files and
  `app/test_document_parser.py` are absent.
- `pip check`: `No broken requirements found.`
- `pip freeze` inventory matches all 64 lock pins: no missing, extra or
  version-mismatched packages.
- Runtime imports passed: `fastapi`, `starlette`, `sqlalchemy`, `psycopg`,
  `psycopg2`, `boto3`, `pymupdf`, `cv2`, `pytesseract`, `docx`, `openpyxl`,
  `cryptography`, `PIL`, `httpx`, `uvicorn`.
- OCR binaries: Tesseract 5.5.0 and `pdftoppm` (Poppler) 25.03.0.
- Runtime user: `uid=1000(appuser) gid=1000(appuser)`.
- Synthetic production configuration started uvicorn and `GET /health`
  returned HTTP 200 `{"status":"ok"}`.
- PostgreSQL migration tests: all 4 passed on a disposable local
  `postgres:16-alpine` instance at `127.0.0.1:55432` with
  `TEST_POSTGRES_DISPOSABLE=1`. The container and its test databases were
  removed afterwards.
- Note: `conftest.py` clears `TEST_POSTGRES_URL` and
  `TEST_POSTGRES_DISPOSABLE` before collection. To run the four migration
  tests, set those variables after conftest (for example with a temporary
  pytest plugin) or change the harness in a separate approved change.

## Regeneration (safe update)

Use the same Python version and target platform as the image. Do not edit the
lock by hand.

1. Create the production input from `requirements.txt` without test-only
   lines:

   ```sh
   grep -v '^pytest' requirements.txt > /tmp/nhaav-prod/requirements.production.in
   ```

2. Resolve the input and capture hashes in a disposable `python:3.13-slim`
   container (Linux `amd64`):

   ```sh
   docker run --rm -v "$(cygpath -m /tmp/nhaav-prod):/work" -w /work \
     python:3.13-slim sh -c \
     'python -m pip install --dry-run --ignore-installed --only-binary=:all: --report report.json -r requirements.production.in'
   ```

3. Convert `report.json` to the hash-pinned lock. Every `install` entry must
   be included, sorted by normalized package name, with one SHA-256 hash per
   pin:

   ```python
   import json, re

   data = json.load(open("report.json", encoding="utf-8"))
   rows = [
       (
           item["metadata"]["name"],
           item["metadata"]["version"],
           item["download_info"]["archive_info"]["hashes"]["sha256"],
       )
       for item in data["install"]
   ]
   rows.sort(key=lambda row: re.sub(r"[-_.]+", "-", row[0]).lower())
   lines = [
       f"{name}=={version} \\\n    --hash=sha256:{digest}"
       for name, version, digest in rows
   ]
   open("requirements.production.lock.txt", "w", encoding="utf-8", newline="").write(
       "\n".join(lines) + "\n"
   )
   ```

4. Verify the new lock before committing:

   ```sh
   docker run --rm -v "$(cygpath -m /tmp/nhaav-prod):/work" -w /work \
     python:3.13-slim sh -c \
     'python -m pip install --dry-run --require-hashes -r requirements.production.lock.txt'
   ```

   Then build the repository `Dockerfile` in an isolated context and repeat
   the checks above (`pip check`, inventory diff, imports, OCR binaries,
   non-root user, synthetic startup and `/health`).

5. Run `pip-audit` against the lock and the backend test suite. Review the
   diff before committing. A regeneration can change versions and must be
   tested.

For `linux/arm64`, add `--platform linux/arm64` to the container commands and
regenerate the hashes on that platform. Never mix hashes from different
architectures.
