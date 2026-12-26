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
    odm_calls = []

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
        odm_calls.append(cmd)
        assert "--fast-orthophoto" not in cmd
        assert "--gltf" in cmd
        assert "--use-3dmesh" in cmd
        assert sorted(p.read_bytes() for p in (job_folder / "images").glob("*")) == [
            b"photo 0", b"photo 1", b"photo 2",
        ]
        if "--rerun-from" in cmd:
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

    raster_meta = {"size": original_size, "metadata": {"IMAGE_STRUCTURE": {"COMPRESSION": "DEFLATE"}}}
    with patch("processing.run_odm", side_effect=run_odm), patch(
        "processing.create_orthophoto_preview", side_effect=create_preview
    ), patch("processing.raster_info", return_value=raster_meta):
        processing.process_scan_task(job_id, photos)

    assert len(odm_calls) == 2
    assert "--end-with" in odm_calls[0] and "odm_filterpoints" in odm_calls[0]
    assert "--rerun-from" in odm_calls[1] and "odm_meshing" in odm_calls[1]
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

    def extract(video, pattern, fps=processing.DEFAULT_VIDEO_FPS):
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


def test_odm_container_uses_live_container_id_after_watchtower_recreate(tmp_path, monkeypatch):
    live_id = "36e15de6923f759a3c491fe9fa3c569b998b62e5ef933a42a2730c693dd54d58"
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        f"100 90 8:1 /var/lib/docker/containers/{live_id}/hostname /etc/hostname rw - ext4 /dev/sda1 rw\n"
    )
    monkeypatch.setattr(processing, "CONTAINER_ID_PATTERNS", ((mountinfo, processing.CONTAINER_ID_PATTERNS[0][1]),))
    monkeypatch.setattr(processing.socket, "gethostname", lambda: "f7d3ad892e57")
    monkeypatch.setenv("ODM_DISCOVER_DATA_MOUNT", "1")
    monkeypatch.delenv("HOST_DATA_DIR", raising=False)

    inspect_calls = []

    def fake_run(cmd, **kwargs):
        inspect_calls.append(cmd)
        return type("Result", (), {"returncode": 0, "stdout": "/srv/scanner/data\n", "stderr": ""})()

    with patch("processing.subprocess.run", side_effect=fake_run):
        command = processing.odm_container(4)

    assert inspect_calls == [[
        "docker", "inspect", "--format",
        '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}',
        live_id,
    ]]
    assert "type=bind,source=/srv/scanner/data/4,target=/datasets/4" in command


def test_odm_container_prefers_explicit_host_data_dir(monkeypatch):
    monkeypatch.setenv("ODM_DISCOVER_DATA_MOUNT", "1")
    monkeypatch.setenv("HOST_DATA_DIR", "/custom/host/data")

    with patch("processing.subprocess.run") as run:
        command = processing.odm_container(7)

    run.assert_not_called()
    assert "type=bind,source=/custom/host/data/7,target=/datasets/7" in command


def test_run_odm_streams_log_and_tracks_active_stage(tmp_path):
    log_path = tmp_path / "processing.log"
    observed = []

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            self.stdout = [
                b"\x1b[39m[INFO] Running dataset stage\x1b[0m\n",
                b"\x1b[39m[INFO] Running openmvs stage\x1b[0m\n",
            ]

        def wait(self):
            observed.append(processing.ACTIVE_STAGES.get(42))
            return 0

    try:
        with patch("processing.subprocess.Popen", FakeProcess):
            processing.run_odm(["docker", "run"], log_path=log_path, job_id=42)
        assert observed == ["openmvs"]
        assert "Running openmvs stage" in log_path.read_text()
    finally:
        processing.ACTIVE_STAGES.pop(42, None)


def test_video_extraction_fps_caps_total_frames_for_long_videos(monkeypatch):
    monkeypatch.delenv("VIDEO_FPS", raising=False)
    monkeypatch.delenv("VIDEO_MAX_FRAMES", raising=False)

    with patch("processing.video_duration_seconds", return_value=180.0):
        assert processing.video_extraction_fps([Path("long.mp4")]) == pytest.approx(120 / 180)

    with patch("processing.video_duration_seconds", return_value=30.0):
        assert processing.video_extraction_fps([Path("short.mp4")]) == pytest.approx(2.0)

    with patch("processing.video_duration_seconds", side_effect=[90.0, 90.0]):
        assert processing.video_extraction_fps([Path("a.mp4"), Path("b.mp4")]) == pytest.approx(120 / 180)

    with patch("processing.video_duration_seconds", return_value=None):
        assert processing.video_extraction_fps([Path("unknown.mp4")]) == pytest.approx(2.0)


def test_cleanup_orphan_odm_containers_removes_labeled_containers():
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["docker", "ps"] and "label=scanner.managed=1" in cmd:
            return type("Result", (), {"returncode": 0, "stdout": "abc123\ndef456\n", "stderr": ""})()
        if cmd[:2] == ["docker", "ps"]:
            return type("Result", (), {"returncode": 0, "stdout": "def456\nghi789\n", "stderr": ""})()
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    with patch("processing.subprocess.run", side_effect=fake_run):
        processing.cleanup_orphan_odm_containers()

    assert calls == [
        ["docker", "ps", "-q", "--filter", "label=scanner.managed=1"],
        ["docker", "ps", "-q", "--filter", f"ancestor={processing.ODM_IMAGE}"],
        ["docker", "rm", "-f", "abc123", "def456", "ghi789"],
    ]


def write_binary_ply(path: Path, vertices: list[tuple[float, float, float, float, float, float, int, int, int, int]]):
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"element vertex {len(vertices)}\n"
        "property float x\n"
        "property float y\n"
        "property float z\n"
        "property float nx\n"
        "property float ny\n"
        "property float nz\n"
        "property uchar red\n"
        "property uchar green\n"
        "property uchar blue\n"
        "property uchar views\n"
        "end_header\n"
    ).encode("ascii")
    body = b"".join(struct.pack("<6f4B", *vertex) for vertex in vertices)
    path.write_bytes(header + body)


def test_prune_point_cloud_outliers_drops_far_and_non_finite_points(tmp_path):
    ply = tmp_path / "point_cloud.ply"
    clean_vertices = [
        (float(i % 20) - 10.0, float(i // 20) - 5.0, float(i % 5), 0.0, 0.0, 1.0, 120, 130, 140, 3)
        for i in range(200)
    ]
    outliers = [
        (10_000_000.0, 0.0, 0.0, 0.0, 0.0, 1.0, 255, 255, 255, 2),
        (0.0, float("nan"), 0.0, 0.0, 0.0, 1.0, 255, 255, 255, 2),
        (1.0, 1.0, 1.0, float("inf"), 0.0, 1.0, 255, 255, 255, 2),
    ]
    write_binary_ply(ply, clean_vertices + outliers)

    removed, kept = processing.prune_point_cloud_outliers(ply)

    assert removed == 3
    assert kept == 200
    raw = ply.read_bytes()
    header_end = raw.index(b"end_header\n") + len(b"end_header\n")
    assert b"element vertex 200\n" in raw[:header_end]
    assert len(raw) - header_end == 200 * struct.calcsize("<6f4B")

    # Re-running on an already clean cloud makes no changes.
    assert processing.prune_point_cloud_outliers(ply) == (0, 200)


def test_build_pointcloud_preview_filters_extreme_outliers(tmp_path):
    opensfm = tmp_path / "opensfm"
    opensfm.mkdir()
    points = {
        str(i): {"coordinates": [float(i % 10), float(i // 10), 1.0], "color": [100, 150, 200]}
        for i in range(30)
    }
    points["outlier"] = {"coordinates": [10_000_000.0, 0.0, 0.0], "color": [255, 0, 0]}
    (opensfm / "reconstruction.json").write_text(json.dumps([{"points": points}]))

    preview = processing.build_pointcloud_preview(tmp_path)
    assert preview is not None
    data = preview.read_bytes()
    count, = struct.unpack("<I", data[:4])
    assert count == 30
    coords = struct.unpack(f"<{count * 3}f", data[4:4 + count * 12])
    assert max(abs(value) for value in coords) < 50.0


def test_publish_orthophoto_compresses_uncompressed_geotiff(tmp_path):
    source = tmp_path / "odm_orthophoto.tif"
    destination = tmp_path / "out.tif"
    source.write_bytes(b"raw-tif")

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        destination.write_bytes(b"compressed-tif")

    with patch("processing.subprocess.run", side_effect=fake_run):
        processing.publish_orthophoto(source, destination, {"size": [4000, 4000]})

    assert len(calls) == 1
    assert calls[0][:4] == ["gdal_translate", "-q", "-of", "GTiff"]
    assert "COMPRESS=DEFLATE" in calls[0]
    assert "TILED=YES" in calls[0]
    assert destination.read_bytes() == b"compressed-tif"

    source2 = tmp_path / "compressed.tif"
    destination2 = tmp_path / "out2.tif"
    source2.write_bytes(b"already-compressed")
    with patch("processing.subprocess.run") as run:
        processing.publish_orthophoto(
            source2, destination2, {"size": [4000, 4000], "metadata": {"IMAGE_STRUCTURE": {"COMPRESSION": "DEFLATE"}}}
        )
    run.assert_not_called()
    assert destination2.read_bytes() == b"already-compressed"
