"""
main.py

Thin HTTP wrapper around the VIVE reconciliation pipeline, for an n8n
workflow to call. This package is a standalone copy of the pipeline code
(extraction, validation, matching, storage, blob archival) — it does not
import anything from the original vive_reconciliation_project repo, so it
can be moved to any location and still run on its own.

Endpoints:
    GET  /health              liveness check, no auth
    POST /extract              upload a PDF -> kicks off run_intake() in the
                                background, returns a statement_id right away
    GET  /extract/status/{id}  poll the background extraction job
    POST /generate-mock-erp    statement_id -> generate_mock_erp() + normalize
    POST /match                statement_id -> run_matching()

All pipeline logic lives in notebooks/ and src/ exactly as it does in the
original repo — this file only loads those entry points and exposes them
over HTTP. It does not reimplement extraction, validation, or matching.
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import uuid

from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse

# Every relative path in the copied pipeline code (config/..., lakehouse/...)
# is resolved against the process's current working directory, not against
# __file__ — the original notebooks assume they're launched from the repo
# root. Pin cwd to this file's directory so that holds regardless of where
# uvicorn is actually started from (systemd unit, Render start command,
# a different terminal cwd, etc).
REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(REPO_ROOT)
sys.path.insert(0, REPO_ROOT)

from dotenv import load_dotenv
load_dotenv()


def _load_module_from_path(module_name: str, relative_path: str):
    """Load a module whose filename starts with a digit (e.g.
    notebooks/01_document_intake.py) — `import notebooks.01_document_intake`
    is a SyntaxError since Python identifiers can't start with a digit, so
    this loads it directly from its file path instead."""
    full_path = os.path.join(REPO_ROOT, relative_path)
    spec = importlib.util.spec_from_file_location(module_name, full_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


document_intake = _load_module_from_path("document_intake", "notebooks/01_document_intake.py")
mock_erp_notebook = _load_module_from_path("generate_mock_erp", "notebooks/02_generate_mock_erp.py")

from src.matching.engine import run_matching
from src.lakehouse.connection import get_connection, _using_azure_sql
from src.lakehouse.migrations import apply_pending_migrations


def _setup_schema():
    """Bring the schema up to date on startup. apply_pending_migrations()
    runs the numbered SQLite-syntax migration files under migrations/ — that
    works for local SQLite, but would fail against Azure SQL (AUTOINCREMENT,
    PRAGMA, etc. aren't valid T-SQL). When AZURE_SQL_SERVER is set, use
    azure_sql_migrations.run_migrations() instead — the T-SQL equivalent
    schema creator built for exactly this backend."""
    if _using_azure_sql():
        from src.lakehouse import azure_sql_migrations
        created_tables, created_indexes = azure_sql_migrations.run_migrations()
        if created_tables:
            print(f"[startup] Azure SQL — created tables: {created_tables}")
        if created_indexes:
            print(f"[startup] Azure SQL — created indexes: {created_indexes}")
    else:
        conn = get_connection()
        try:
            newly_applied = apply_pending_migrations(conn)
        finally:
            conn.close()
        if newly_applied:
            print(f"[startup] SQLite — applied migrations: {newly_applied}")


app = FastAPI(title="VIVE Reconciliation API")


@app.on_event("startup")
def on_startup():
    _setup_schema()


def _check_api_key(x_api_key: str = Header(default=None)):
    expected = os.environ.get("RECONCILIATION_API_KEY")
    if not expected:
        return  # no key configured -- local testing, skip the check
    if x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


@app.get("/health")
def health():
    return {"status": "ok"}


# In-memory job store for background /extract runs, keyed by statement_id.
# This is a plain dict on the running process — it does not survive a
# container restart or scale beyond a single instance. That's fine for the
# current single-container demo deployment; if this ever needs to survive
# restarts or run across multiple replicas, it'll need a real backing store
# (e.g. a DB table) instead.
_extract_jobs = {}


def _run_extract_job(statement_id: str, tmp_dir: str, tmp_path: str, period: str):
    try:
        result = document_intake.run_intake(
            pdf_path=tmp_path,
            statement_id=statement_id,
            statement_period=period,
        )
        _extract_jobs[statement_id] = {"status": "done", "result": result}
    except Exception as e:
        _extract_jobs[statement_id] = {"status": "error", "error": str(e)}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@app.post("/extract", status_code=202)
def extract(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    statement_id: str = Form(default=None),
    period: str = Form(default=None),
    x_api_key: str = Header(default=None),
):
    _check_api_key(x_api_key)

    if not statement_id:
        statement_id = f"STMT-{uuid.uuid4().hex[:8].upper()}"

    tmp_dir = tempfile.mkdtemp(prefix="vive_extract_")
    tmp_path = os.path.join(tmp_dir, file.filename or "upload.pdf")
    with open(tmp_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    _extract_jobs[statement_id] = {"status": "processing"}
    background_tasks.add_task(_run_extract_job, statement_id, tmp_dir, tmp_path, period)

    return {"statement_id": statement_id, "status": "processing"}


@app.get("/extract/status/{statement_id}")
def extract_status(
    statement_id: str,
    x_api_key: str = Header(default=None),
):
    _check_api_key(x_api_key)

    job = _extract_jobs.get(statement_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"No extract job found for statement_id={statement_id!r}")
    return job


@app.post("/generate-mock-erp")
def generate_mock_erp_endpoint(
    statement_id: str = Form(...),
    x_api_key: str = Header(default=None),
):
    _check_api_key(x_api_key)

    try:
        result = mock_erp_notebook.run(statement_id)
        return JSONResponse(content=result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/match")
def match(
    statement_id: str = Form(...),
    x_api_key: str = Header(default=None),
):
    _check_api_key(x_api_key)

    try:
        result = run_matching(statement_id=statement_id)
        return JSONResponse(content=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), reload=True)
