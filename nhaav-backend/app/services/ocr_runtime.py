"""Runtime preflight for the OCR binaries.

The document pipeline shells out to ``tesseract`` (pytesseract) and to
``pdftoppm`` (poppler, for scanned PDFs). Neither ships with Python, so a host
that lacks them accepts an upload, stores it, and then fails extraction — with
the process still reporting healthy.

:func:`check_ocr_runtime` reports what is missing as plain strings. It never
raises: the API must start on a machine that has no OCR tooling, and an operator
(or a readiness probe) decides what to do with the answer.
"""
from __future__ import annotations

import shutil


def check_ocr_runtime() -> list[str]:
    """Human-readable list of missing OCR dependencies (empty when healthy)."""
    problems: list[str] = []
    if shutil.which("tesseract") is None:
        problems.append(
            "tesseract binary not found on PATH (needed by pytesseract for "
            "scanned documents and images)"
        )
    if shutil.which("pdftoppm") is None:
        problems.append(
            "pdftoppm binary not found on PATH (needed by pdf2image/poppler "
            "to rasterize scanned PDFs)"
        )
    return problems
