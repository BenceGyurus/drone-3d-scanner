from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
from main import app
from models import JobStatus, ScanJob


@pytest.fixture
def api(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)

    with patch("main.processing.process_scan_task") as process, TestClient(app) as client:
        yield client, process, sessions, tmp_path
    engine.dispose()


def upload_video(client, name="Test Scan", filename="test.MP4"):
    return client.post("/jobs/", data={"name": name}, files={"video": (filename, b"video", "video/mp4")})


def test_still_accepts_single_video(api):
    client, _, _, data_dir = api
    response = upload_video(client)
    assert response.status_code == 200
    job = response.json()
    assert job["name"] == "Test Scan"
    assert job["status"] == "PENDING"
    assert (data_dir / str(job["id"]) / "source_0000.mp4").read_bytes() == b"video"


def test_queues_one_scan_with_multiple_sources(api):
    client, process, _, data_dir = api
    response = client.post(
        "/jobs/",
        data={"name": "Roof"},
        files=[
            ("files", ("same-name.MOV", b"first", "video/quicktime")),
            ("files", ("same-name.MOV", b"second", "video/quicktime")),
            ("files", ("DJI_003.JPG", b"photo with EXIF", "image/jpeg")),
        ],
    )
    assert response.status_code == 200
    job_id = response.json()["id"]
    captures = sorted((data_dir / str(job_id)).iterdir())
    assert [file.read_bytes() for file in captures] == [b"first", b"second", b"photo with EXIF"]
    app.state.worker.submit(lambda: None).result()
    process.assert_called_once_with(job_id, captures)


def test_rejects_unsupported_format(api):
    client, _, _, _ = api
    assert upload_video(client, filename="scan.txt").status_code == 400


def test_rejects_incomplete_photo_only_scan(api):
    client, _, _, _ = api
    response = client.post(
        "/jobs/", data={"name": "Incomplete"},
        files=[("files", ("first.JPG", b"photo", "image/jpeg"))],
    )
    assert response.status_code == 400
    assert client.get("/jobs/").json() == []


def test_get_jobs_lists_newest_first(api):
    client, _, _, _ = api
    upload_video(client, name="Older")
    upload_video(client, name="Newer")
    assert [job["name"] for job in client.get("/jobs/").json()] == ["Newer", "Older"]


def test_cannot_delete_job_while_queued(api):
    client, _, _, data_dir = api
    job_id = upload_video(client).json()["id"]
    assert client.delete(f"/jobs/{job_id}").status_code == 409
    assert (data_dir / str(job_id)).is_dir()


def test_failed_scan_exposes_log_and_delete_cleans_up_files(api):
    client, _, sessions, data_dir = api
    job_id = upload_video(client).json()["id"]
    log_path = data_dir / str(job_id) / "processing.log"
    log_path.write_text("ODM diagnostic details.")
    with sessions() as db:
        db.get(ScanJob, job_id).status = JobStatus.FAILED
        db.commit()

    log_link = client.get(f"/jobs/{job_id}").json()["processing_log_path"]
    assert client.get(log_link).text == "ODM diagnostic details."
    assert client.delete(f"/jobs/{job_id}").status_code == 200
    assert client.get(f"/jobs/{job_id}").status_code == 404
    assert not (data_dir / str(job_id)).exists()


def test_completed_model_download_is_an_attachment(api):
    client, _, sessions, data_dir = api
    job_id = upload_video(client).json()["id"]
    public = data_dir / "public" / str(job_id)
    public.mkdir()
    (public / "model.glb").write_bytes(b"glTF model")
    with sessions() as db:
        job = db.get(ScanJob, job_id)
        job.status = JobStatus.COMPLETED
        job.model_path = f"/public/{job_id}/model.glb"
        db.commit()

    response = client.get(f"/jobs/{job_id}/download/model")
    assert response.status_code == 200
    assert response.content == b"glTF model"
    assert response.headers["content-disposition"] == f'attachment; filename="scan-{job_id}-model.glb"'
    assert client.get(f"/jobs/{job_id}/download/orthophoto").status_code == 404


def test_running_scan_exposes_stage_and_tail_log(api):
    client, _, sessions, data_dir = api
    job_id = upload_video(client).json()["id"]
    log_path = data_dir / str(job_id) / "processing.log"
    log_path.write_text("\x1b[39m[INFO] Running opensfm stage\x1b[0m\nline 2\nline 3\n")
    with sessions() as db:
        db.get(ScanJob, job_id).status = JobStatus.PROCESSING_ODM
        db.commit()

    with patch.dict("main.processing.ACTIVE_STAGES", {job_id: "opensfm"}):
        job = client.get(f"/jobs/{job_id}").json()

    assert job["progress_stage"] == "opensfm"
    assert job["processing_log_path"] == f"/jobs/{job_id}/log"

    tail = client.get(f"{job['processing_log_path']}?lines=2")
    assert tail.status_code == 200
    assert tail.text == "line 2\nline 3"
    assert tail.headers["cache-control"] == "no-store"

    full_tail = client.get(f"{job['processing_log_path']}?lines=10")
    assert full_tail.text == "[INFO] Running opensfm stage\nline 2\nline 3"
