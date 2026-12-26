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


def test_can_delete_queued_job_and_cancel_it(api):
    import threading

    client, process, _, data_dir = api
    started = threading.Event()
    release = threading.Event()
    executed = []

    def slow_first(job_id, captures):
        executed.append(job_id)
        if len(executed) == 1:
            started.set()
            release.wait(timeout=5)

    process.side_effect = slow_first
    first_id = upload_video(client, name="Running").json()["id"]
    assert started.wait(timeout=5)

    queued_id = upload_video(client, name="Queued").json()["id"]
    assert client.delete(f"/jobs/{queued_id}").status_code == 200
    assert not (data_dir / str(queued_id)).exists()
    assert client.get(f"/jobs/{queued_id}").status_code == 404

    release.set()
    app.state.worker.submit(lambda: None).result()
    assert executed == [first_id]


def test_cannot_delete_job_while_processing(api):
    client, _, sessions, data_dir = api
    job_id = upload_video(client).json()["id"]
    with sessions() as db:
        db.get(ScanJob, job_id).status = JobStatus.PROCESSING_ODM
        db.commit()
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


def test_running_scan_exposes_intermediate_2d_and_3d_previews(api):
    import json
    import struct

    client, _, sessions, data_dir = api
    job_id = upload_video(client).json()["id"]
    opensfm = data_dir / str(job_id) / "opensfm"
    (opensfm / "stats").mkdir(parents=True)
    (opensfm / "stats" / "topview.png").write_bytes(b"\x89PNG\r\n\x1a\npreview")
    (opensfm / "reconstruction.json").write_text(json.dumps([{
        "points": {
            "1": {"coordinates": [10.0, 20.0, 30.0], "color": [255, 10, 0]},
            "2": {"coordinates": [12.0, 24.0, 36.0], "color": [0, 128, 255]},
            "3": {"coordinates": [14.0, 22.0, 33.0], "color": [50, 60, 70]},
        },
    }]))
    with sessions() as db:
        db.get(ScanJob, job_id).status = JobStatus.PROCESSING_ODM
        db.commit()

    job = client.get(f"/jobs/{job_id}").json()
    assert job["preview_topview_path"] == f"/jobs/{job_id}/preview/topview"
    assert job["preview_pointcloud_path"] == f"/jobs/{job_id}/preview/pointcloud"

    topview = client.get(job["preview_topview_path"])
    assert topview.status_code == 200
    assert topview.content == b"\x89PNG\r\n\x1a\npreview"

    cloud = client.get(job["preview_pointcloud_path"])
    assert cloud.status_code == 200
    count, = struct.unpack("<I", cloud.content[:4])
    assert count == 3
    assert len(cloud.content) == 4 + 3 * 12 + 3 * 3
    # Median is (12, 22, 33); first point (10, 20, 30) rotated Z-up -> Y-up is (-2, -3, 2).
    x, y, z = struct.unpack("<3f", cloud.content[4:16])
    assert (x, y, z) == pytest.approx((-2.0, -3.0, 2.0))
    assert list(cloud.content[4 + 36:4 + 39]) == [255, 10, 0]


def test_lifespan_resumes_pending_jobs_and_fails_interrupted_jobs(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    database.Base.metadata.create_all(bind=engine)

    with sessions() as db:
        running = ScanJob(name="Interrupted", status=JobStatus.PROCESSING_ODM)
        queued = ScanJob(name="Queued", status=JobStatus.PENDING)
        db.add_all([running, queued])
        db.commit()
        running_id, queued_id = running.id, queued.id

    queued_dir = tmp_path / str(queued_id)
    queued_dir.mkdir()
    capture = queued_dir / "source_0000.mp4"
    capture.write_bytes(b"video")

    with patch("main.processing.process_scan_task") as process, patch(
        "main.processing.cleanup_orphan_odm_containers"
    ) as cleanup, TestClient(app) as client:
        app.state.worker.submit(lambda: None).result()
        assert client.get(f"/jobs/{running_id}").json()["status"] == "FAILED"
        assert client.get(f"/jobs/{queued_id}").json()["status"] == "PENDING"

    cleanup.assert_called_once()
    process.assert_called_once_with(queued_id, [capture])
    engine.dispose()
