from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import mimetypes
from pathlib import Path
import shutil
from typing import Literal
import uuid

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text, update
from sqlalchemy.orm import Session

import database
import models
import processing
import schemas

APP_VERSION = "1.2.0"
FINISHED_STATUSES = (models.JobStatus.COMPLETED, models.JobStatus.FAILED)
DELETABLE_STATUSES = (*FINISHED_STATUSES, models.JobStatus.PENDING)
mimetypes.add_type("model/gltf-binary", ".glb")


def enqueue_job(app: FastAPI, job_id: int, captures: list[Path]):
    future = app.state.worker.submit(processing.process_scan_task, job_id, captures)
    app.state.futures[job_id] = future
    future.add_done_callback(
        lambda done, jid=job_id, futures=app.state.futures: futures.pop(jid, None)
        if futures.get(jid) is done else None
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    (database.DATA_DIR / "public").mkdir(exist_ok=True)
    models.Base.metadata.create_all(bind=database.engine)
    processing.cleanup_orphan_odm_containers()
    resumed: list[tuple[int, list[Path]]] = []
    with database.SessionLocal() as db:
        db.execute(
            update(models.ScanJob)
            .where(models.ScanJob.status.not_in(DELETABLE_STATUSES))
            .values(status=models.JobStatus.FAILED, error_message="The scanner restarted during processing. Upload the capture again.")
        )
        pending_jobs = (
            db.query(models.ScanJob)
            .filter(models.ScanJob.status == models.JobStatus.PENDING)
            .order_by(models.ScanJob.id.asc())
            .all()
        )
        for job in pending_jobs:
            job_folder = database.DATA_DIR / str(job.id)
            captures = sorted(path for path in job_folder.glob("source_*") if path.is_file())
            if captures:
                resumed.append((job.id, captures))
            else:
                job.status = models.JobStatus.FAILED
                job.error_message = "Uploaded files were missing after restart. Upload the capture again."
        db.commit()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="scanner") as worker:
        app.state.worker = worker
        app.state.futures = {}
        for job_id, captures in resumed:
            enqueue_job(app, job_id, captures)
        yield


app = FastAPI(title="Drone 3D Scanner API", version=APP_VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.mount("/public", StaticFiles(directory=database.DATA_DIR / "public", check_dir=False), name="public")


@app.post("/jobs/", response_model=schemas.ScanJob)
def create_job(
    request: Request,
    name: str = Form(...),
    video: UploadFile | None = File(None),
    files: list[UploadFile] | None = File(None),
    db: Session = Depends(database.get_db),
):
    captures = [*(files or []), *([video] if video else [])]
    extensions = [Path(capture.filename or "").suffix.lower() for capture in captures]
    if not name.strip() or not captures:
        raise HTTPException(400, "Enter a scan name and add JPEG photos or videos.")
    if any(ext not in processing.VIDEO_EXTENSIONS | processing.PHOTO_EXTENSIONS for ext in extensions):
        raise HTTPException(400, "Supported formats are JPEG, MP4, MOV and AVI.")
    if all(ext in processing.PHOTO_EXTENSIONS for ext in extensions) and len(captures) < 3:
        raise HTTPException(400, "Add at least 3 overlapping JPEG photos.")
    if any(capture.size == 0 for capture in captures):
        raise HTTPException(400, "One of the selected files is empty.")

    # Stage large uploads before acquiring the SQLite write lock.
    staging = database.DATA_DIR / f"upload-{uuid.uuid4().hex}"
    staging.mkdir()
    folder = None
    try:
        names = []
        for index, (capture, extension) in enumerate(zip(captures, extensions)):
            filename = f"source_{index:04d}{extension}"
            with (staging / filename).open("wb") as destination:
                shutil.copyfileobj(capture.file, destination)
            names.append(filename)

        job = models.ScanJob(name=name.strip(), status=models.JobStatus.PENDING)
        db.add(job)
        db.flush()
        job_folder = staging.rename(database.DATA_DIR / str(job.id))
        folder = job_folder
        db.commit()
    except Exception:
        db.rollback()
        shutil.rmtree(folder or staging, ignore_errors=True)
        raise

    db.refresh(job)
    response = schemas.ScanJob.model_validate(job)
    enqueue_job(request.app, job.id, [job_folder / name for name in names])
    return response


@app.get("/jobs/", response_model=list[schemas.ScanJob])
def get_jobs(db: Session = Depends(database.get_db)):
    jobs = db.query(models.ScanJob).order_by(models.ScanJob.created_at.desc(), models.ScanJob.id.desc()).all()
    return [job_response(job) for job in jobs]


@app.get("/jobs/{job_id}", response_model=schemas.ScanJob)
def get_job(job_id: int, db: Session = Depends(database.get_db)):
    return job_response(find_job(db, job_id))


def find_job(db, job_id):
    job = db.get(models.ScanJob, job_id)
    if job is None:
        raise HTTPException(404, "Scan not found.")
    return job


def job_response(job):
    result = schemas.ScanJob.model_validate(job)
    job_folder = database.DATA_DIR / str(job.id)
    if job.status == models.JobStatus.PROCESSING_ODM:
        result.progress_stage = processing.ACTIVE_STAGES.get(job.id)
    if job.status != models.JobStatus.COMPLETED:
        if log_path(job.id).is_file():
            result.processing_log_path = f"/jobs/{job.id}/log"
        if processing.find_topview_preview(job_folder) is not None:
            result.preview_topview_path = f"/jobs/{job.id}/preview/topview"
        if (job_folder / "opensfm" / "reconstruction.json").is_file():
            result.preview_pointcloud_path = f"/jobs/{job.id}/preview/pointcloud"
    return result


def log_path(job_id):
    return database.DATA_DIR / str(job_id) / "processing.log"


@app.get("/jobs/{job_id}/preview/topview")
def get_topview_preview(job_id: int, db: Session = Depends(database.get_db)):
    find_job(db, job_id)
    path = processing.find_topview_preview(database.DATA_DIR / str(job_id))
    if path is None:
        raise HTTPException(404, "No topview preview is available yet.")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/jobs/{job_id}/preview/pointcloud")
def get_pointcloud_preview(job_id: int, db: Session = Depends(database.get_db)):
    find_job(db, job_id)
    path = processing.build_pointcloud_preview(database.DATA_DIR / str(job_id))
    if path is None:
        raise HTTPException(404, "No point cloud preview is available yet.")
    return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@app.get("/jobs/{job_id}/log")
def download_log(
    job_id: int,
    lines: int | None = Query(None, ge=1, le=500),
    db: Session = Depends(database.get_db),
):
    find_job(db, job_id)
    path = log_path(job_id)
    if not path.is_file():
        raise HTTPException(404, "No processing log is available.")
    if lines is not None:
        return PlainTextResponse(
            processing.read_log_tail(path, lines),
            headers={"Cache-Control": "no-store"},
        )
    return FileResponse(path, media_type="text/plain", filename=f"scan-{job_id}.log")


@app.get("/jobs/{job_id}/download/{artifact}")
def download_result(
    job_id: int,
    artifact: Literal["model", "orthophoto"],
    db: Session = Depends(database.get_db),
):
    job = find_job(db, job_id)
    asset = job.model_path if artifact == "model" else job.orthophoto_path
    if job.status != models.JobStatus.COMPLETED or asset is None:
        raise HTTPException(404, "Scan result not found.")
    path = database.DATA_DIR / "public" / str(job_id) / Path(asset).name
    if not path.is_file():
        raise HTTPException(404, "Scan result not found.")
    return FileResponse(path, filename=f"scan-{job_id}-{path.name}", headers={"Cache-Control": "no-store"})


@app.delete("/jobs/{job_id}")
def delete_job(job_id: int, request: Request, db: Session = Depends(database.get_db)):
    # Serialize removal with uploads that can reuse a deleted SQLite row ID.
    db.execute(text("BEGIN IMMEDIATE"))
    job = find_job(db, job_id)
    if job.status not in DELETABLE_STATUSES:
        raise HTTPException(409, "Wait for the scan to finish before deleting it.")
    if job.status == models.JobStatus.PENDING:
        future = request.app.state.futures.get(job_id)
        if future is not None and not future.cancel() and not future.done():
            raise HTTPException(409, "The scan has already started processing.")
        request.app.state.futures.pop(job_id, None)

    for folder in [database.DATA_DIR / str(job_id), database.DATA_DIR / "public" / str(job_id)]:
        if folder.exists():
            shutil.rmtree(folder)
    for old_upload in (database.DATA_DIR / "uploads").glob(f"{job_id}_*"):
        old_upload.unlink()

    db.delete(job)
    db.commit()
    return {"status": "ok"}
