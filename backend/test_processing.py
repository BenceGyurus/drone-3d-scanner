import json
from pathlib import Path
import struct
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
import processing
from models import Base, JobStatus, ScanJob


BIN_CHUNK = struct.pack("<I4s", 4, b"BIN\0") + b"mesh"


def odm_model_bytes():
    metadata = b'{"asset":{"version":"2.0"},"nodes":[{"mesh":0}],"scenes":[{"nodes":[0]}]}'
    metadata += b" " * (-len(metadata) % 4)
    return struct.pack("<4sIII4s", b"glTF", 2, 20 + len(metadata) + len(BIN_CHUNK), len(metadata), b"JSON") + metadata + BIN_CHUNK


@pytest.fixture
def scan(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(bind=engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(processing, "DATA_DIR", tmp_path)
    monkeypatch.delenv("ODM_DISCOVER_DATA_MOUNT", raising=False)

    with sessions() as db:
        job = ScanJob(name="Roof and yard", status=JobStatus.PENDING)
        db.add(job)
        db.commit()
        job_id = job.id

    job_folder = tmp_path / str(job_id)
    job_folder.mkdir()
    photos = []
    for index in range(3):
        image = job_folder / f"capture_{index}.jpg"
        image.write_bytes(f"photo {index}".encode())
        photos.append(image)
    return sessions, job_id, job_folder, photos


@pytest.mark.parametrize("original_size", [(1800, 1300), (90, 60)])
def test_full_reconstruction_publishes_both_results(scan, original_size):
    sessions, job_id, job_folder, photos = scan
    rerendered = False

    def run_odm(cmd, **kwargs):
        nonlocal rerendered
        if "--entrypoint" in cmd:
            assert cmd[cmd.index("--entrypoint") + 1].endswith("/odm_orthophoto")
            resolution = float(cmd[cmd.index("-resolution") + 1])
            assert resolution == pytest.approx(1137.7777778)
            detail = job_folder / "odm_orthophoto" / "odm_orthophoto_detail.tif"
            detail.write_bytes(b"orthophoto with more detail")
            rerendered = True
            return
        assert "--fast-orthophoto" not in cmd
        assert "--gltf" in cmd
        assert "--use-3dmesh" in cmd
        assert sorted(p.read_bytes() for p in (job_folder / "images").glob("*")) == [
            b"photo 0", b"photo 1", b"photo 2",
        ]
        texturing = job_folder / "odm_texturing"
        texturing.mkdir()
        (texturing / "odm_textured_model_geo.glb").write_bytes(odm_model_bytes())
        ortho = job_folder / "odm_orthophoto"
        ortho.mkdir()
        (ortho / "odm_orthophoto.tif").write_bytes(b"orthophoto")

    def create_preview(source, destination):
        expected = b"orthophoto with more detail" if original_size[0] == 90 else b"orthophoto"
        assert source.read_bytes() == expected
        destination.write_bytes(b"preview")

    with patch("processing.run_odm", side_effect=run_odm), patch(
        "processing.create_orthophoto_preview", side_effect=create_preview
    ), patch("processing.raster_info", return_value={"size": original_size}):
        processing.process_scan_task(job_id, photos)

    assert rerendered == (original_size[0] == 90)
    with sessions() as db:
        job = db.get(ScanJob, job_id)
        assert job.status == JobStatus.COMPLETED, job.error_message
        assert job.model_path == f"/public/{job_id}/model.glb"
        assert job.orthophoto_path == f"/public/{job_id}/orthophoto.tif"
        assert job.latitude is None

    public_folder = job_folder.parent / "public" / str(job_id)
    model = (public_folder / "model.glb").read_bytes()
    magic, version, size, json_size, chunk = struct.unpack("<4sIII4s", model[:20])
    assert (magic, version, size, chunk) == (b"glTF", 2, len(model), b"JSON")
    scene = json.loads(model[20:20 + json_size])
    assert scene["scenes"] == [{"nodes": [1]}]
    assert scene["nodes"][1]["children"] == [0]
    assert scene["nodes"][1]["rotation"] == pytest.approx([-0.70710678, 0, 0, 0.70710678])
    assert model[20 + json_size:] == BIN_CHUNK
    assert (public_folder / "orthophoto.png").read_bytes() == b"preview"
    expected = b"orthophoto with more detail" if original_size[0] == 90 else b"orthophoto"
    assert (public_folder / "orthophoto.tif").read_bytes() == expected
    assert not job_folder.exists()


def test_missing_output_never_completes_or_publishes_partial_result(scan):
    sessions, job_id, job_folder, photos = scan
    texturing = job_folder / "odm_texturing"
    texturing.mkdir()
    (texturing / "odm_textured_model_geo.glb").write_bytes(b"glTF model")
    with patch("processing.run_odm"):
        processing.process_scan_task(job_id, photos)

    with sessions() as db:
        job = db.get(ScanJob, job_id)
        assert job.status == JobStatus.FAILED
        assert "orthophoto" in job.error_message
        assert job.model_path is None
    assert not (job_folder.parent / "public" / str(job_id)).exists()
    assert all(p.exists() for p in photos)


def test_too_few_frames_fails_before_odm(scan):
    sessions, job_id, _, photos = scan
    with patch("processing.run_odm") as odm:
        processing.process_scan_task(job_id, photos[:2])
    odm.assert_not_called()
    with sessions() as db:
        job = db.get(ScanJob, job_id)
        assert job.status == JobStatus.FAILED
        assert "at least 3" in job.error_message


def test_separate_videos_do_not_overwrite_frames(scan):
    sessions, job_id, job_folder, _ = scan
    video_paths = [job_folder / "first.mp4", job_folder / "second.mov"]
    for video in video_paths:
        video.write_bytes(b"video")

    def extract(video, pattern):
        for index in (1, 2):
            Path(str(pattern) % index).write_bytes(f"{video.name}:{index}".encode())

    def inspect_frames(*args, **kwargs):
        assert sorted(p.read_text() for p in (job_folder / "images").glob("*")) == [
            "first.mp4:1", "first.mp4:2", "second.mov:1", "second.mov:2",
        ]
        raise RuntimeError("ODM failed: not enough overlap")

    with patch("processing.extract_frames", side_effect=extract), patch(
        "processing.run_odm", side_effect=inspect_frames
    ):
        processing.process_scan_task(job_id, video_paths)

    with sessions() as db:
        job = db.get(ScanJob, job_id)
        assert job.status == JobStatus.FAILED
        assert "not enough overlap" in job.error_message
