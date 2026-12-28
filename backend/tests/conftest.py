from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

API_DIR = Path(__file__).resolve().parents[1]
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

_TMP = Path(tempfile.mkdtemp(prefix="pdfchat-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["DATA_DIR"] = str(_TMP / "data")
os.environ["INGESTION_MODE"] = "inline"
os.environ["LOCAL_STREAM_DELAY_MS"] = "0"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["ADMIN_REQUIRE_MFA"] = "false"
os.environ["ADMIN_SECRET_KEY"] = "test-admin-secret-key-distinct-0123456789abcdef"
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-suite-0123456789"
os.environ["ENVIRONMENT"] = "test"
os.environ["FRONTEND_URL"] = "http://localhost:3000"
for _var in (
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "EMBEDDING_BASE_URL",
    "EMBEDDING_API_KEY",
    "EMBEDDING_MODEL",
    "OCR_MODEL",
    "OCR_BASE_URL",
    "OCR_API_KEY",
):
    os.environ[_var] = ""

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session", autouse=True)
def _cleanup_tmp():
    yield
    shutil.rmtree(_TMP, ignore_errors=True)
