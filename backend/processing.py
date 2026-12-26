from array import array
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess

import database
from models import JobStatus, ScanJob

log = logging.getLogger("uvicorn.error")
DATA_DIR = database.DATA_DIR
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi"}
PHOTO_EXTENSIONS = {".jpg", ".jpeg"}
ODM_IMAGE = "opendronemap/odm@sha256:c0d9a0c56fcb97277b9a9f0c30f2c274afb14344ec378c9bb1d231623017596b"
ORTHOPHOTO_RESOLUTION = 2
DEFAULT_VIDEO_FPS = 2.0
DEFAULT_VIDEO_MAX_FRAMES = 120
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
STAGE_PATTERN = re.compile(r"\[INFO\]\s+Running\s+([a-z0-9_]+)\s+stage", re.IGNORECASE)
ACTIVE_STAGES: dict[int, str] = {}


def video_duration_seconds(video: Path) -> float | None:
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode:
        return None
    try:
        duration = float(result.stdout.strip())
    except ValueError:
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def video_extraction_fps(videos: list[Path]) -> float:
    max_fps = float(os.getenv("VIDEO_FPS", str(DEFAULT_VIDEO_FPS)))
    max_frames = int(os.getenv("VIDEO_MAX_FRAMES", str(DEFAULT_VIDEO_MAX_FRAMES)))
    if max_frames <= 0:
        return max_fps
    durations = [duration for video in videos if (duration := video_duration_seconds(video)) is not None]
    if len(durations) != len(videos) or not durations:
        return max_fps
    total_duration = sum(durations)
    return min(max_fps, max(0.05, max_frames / total_duration))


def extract_frames(video, pattern, fps: float = DEFAULT_VIDEO_FPS):
    fps_value = f"{fps:.4f}".rstrip("0").rstrip(".")
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:v:0",
         "-vf", f"fps={fps_value}", "-q:v", "2", "-threads", "2", str(pattern)],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(f"Could not read video. FFmpeg: {result.stderr.strip()[-800:]}")


CONTAINER_ID_PATTERNS = (
    (Path("/proc/self/mountinfo"), re.compile(r"/containers/([0-9a-f]{64})/(?:hostname|hosts|resolv\.conf)\b")),
    (Path("/proc/self/cgroup"), re.compile(r"(?:docker[-/]|cri-containerd-)([0-9a-f]{64})\b")),
)


def current_container_id():
    # Watchtower preserves the old container's hostname on recreate, so read the live ID from /proc first.
    for path, pattern in CONTAINER_ID_PATTERNS:
        try:
            match = pattern.search(path.read_text())
        except OSError:
            continue
        if match:
            return match.group(1)
    return socket.gethostname()


ODM_MANAGED_LABEL = "scanner.managed=1"


def cleanup_orphan_odm_containers():
    image = os.getenv("ODM_IMAGE", ODM_IMAGE)
    container_ids = []
    for filter_expr in (f"label={ODM_MANAGED_LABEL}", f"ancestor={image}"):
        try:
            listed = subprocess.run(
                ["docker", "ps", "-q", "--filter", filter_expr],
                capture_output=True,
                text=True,
            )
        except OSError:
            return
        if listed.returncode != 0:
            continue
        for line in listed.stdout.splitlines():
            cid = line.strip()
            if cid and cid not in container_ids:
                container_ids.append(cid)
    if not container_ids:
        return
    log.warning("Stopping %d orphaned ODM container(s): %s", len(container_ids), ", ".join(container_ids))
    subprocess.run(["docker", "rm", "-f", *container_ids], capture_output=True, text=True)


def odm_container(job_id, *options):
    configured_host_data = os.environ.get("HOST_DATA_DIR")
    host_data = Path(configured_host_data or DATA_DIR)
    if not configured_host_data and os.getenv("ODM_DISCOVER_DATA_MOUNT") == "1":
        container_id = current_container_id()
        result = subprocess.run(
            ["docker", "inspect", "--format",
             '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}',
             container_id],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            detail = result.stderr.strip() or f"exit {result.returncode}"
            raise RuntimeError(f"Docker cannot inspect the scanner container ({container_id}): {detail}")
        if not result.stdout.strip():
            raise RuntimeError("Docker cannot find the scanner data mount (/app/data).")
        host_data = Path(result.stdout.strip())

    return [
        "docker", "run", "--rm", "--shm-size", "1g",
        "-e", "PYTHONUNBUFFERED=1",
        "--label", ODM_MANAGED_LABEL,
        "--label", f"scanner.job={job_id}",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--mount", f"type=bind,source={host_data / str(job_id)},target=/datasets/{job_id}",
        *options,
        os.getenv("ODM_IMAGE", ODM_IMAGE),
    ]


def odm_command(job_id):
    return [
        *odm_container(job_id),
        "--project-path", "/datasets", "--gltf", "--use-3dmesh", "--optimize-disk-space",
        "--pc-quality", os.getenv("ODM_POINT_CLOUD_QUALITY", "high"),
        "--mesh-size", "300000",
        "--orthophoto-resolution", str(ORTHOPHOTO_RESOLUTION),
        "--max-concurrency", os.getenv("ODM_MAX_CONCURRENCY", "2"),
        str(job_id),
    ]


def rerender_local_orthophoto(job_id, orthophoto, log_path, long_side):
    # Without GPS, reconstruction units are arbitrary. Reuse the mesh at a useful pixel size.
    pixels_per_unit = 100 * 2048 / (ORTHOPHOTO_RESOLUTION * long_side)
    project = f"/datasets/{job_id}"
    detail = orthophoto.with_name("odm_orthophoto_detail.tif")
    threads = os.getenv("ODM_MAX_CONCURRENCY", "2")
    command = [
        *odm_container(
            job_id, "-e", f"OMP_NUM_THREADS={threads}",
            "--entrypoint", "/code/SuperBuild/install/bin/odm_orthophoto",
        ),
        "-inputFiles", f"{project}/odm_texturing/odm_textured_model_geo.obj",
        "-outputFile", f"{project}/odm_orthophoto/{detail.name}",
        "-logFile", f"{project}/odm_orthophoto/detail.log",
        "-outputCornerFile", f"{project}/odm_orthophoto/detail_corners.txt",
        "-resolution", str(pixels_per_unit),
    ]
    if job_id is not None:
        ACTIVE_STAGES[job_id] = "rerender_orthophoto"
    run_odm(command, log_path=log_path, job_id=job_id)
    detail.replace(orthophoto)


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE.sub("", text)


def read_log_tail(log_path: Path, lines: int) -> str:
    size = log_path.stat().st_size
    with log_path.open("rb") as handle:
        handle.seek(max(0, size - 65536))
        chunk = handle.read().decode("utf-8", errors="replace")
    cleaned = [strip_ansi(line).rstrip() for line in chunk.splitlines()]
    return "\n".join(cleaned[-lines:])


def find_topview_preview(job_folder: Path) -> Path | None:
    stats = job_folder / "opensfm" / "stats"
    for candidate in [stats / "topview.png", *sorted(stats.glob("topview*.png"))]:
        if candidate.is_file() and candidate.stat().st_size:
            return candidate
    return None


def build_pointcloud_preview(job_folder: Path, max_points: int = 60000) -> Path | None:
    source = job_folder / "opensfm" / "reconstruction.json"
    if not source.is_file() or not source.stat().st_size:
        return None
    cache = job_folder / "preview_points.bin"
    try:
        source_mtime = source.stat().st_mtime
        if cache.is_file() and cache.stat().st_mtime >= source_mtime and cache.stat().st_size >= 4:
            return cache
        reconstructions = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(reconstructions, list) or not reconstructions:
        return None

    best = max(reconstructions, key=lambda rec: len(rec.get("points") or {}) if isinstance(rec, dict) else 0)
    points_dict = best.get("points") if isinstance(best, dict) else None
    if not isinstance(points_dict, dict) or not points_dict:
        return None

    entries = list(points_dict.values())
    if len(entries) > max_points:
        step = len(entries) / max_points
        entries = [entries[int(index * step)] for index in range(max_points)]

    coords = []
    colors = bytearray()
    for point in entries:
        if not isinstance(point, dict):
            continue
        xyz = point.get("coordinates")
        rgb = point.get("color", (200, 200, 200))
        if not isinstance(xyz, list) or len(xyz) != 3:
            continue
        try:
            x, y, z = float(xyz[0]), float(xyz[1]), float(xyz[2])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            continue
        coords.append((x, y, z))
        for channel in (rgb if isinstance(rgb, list) and len(rgb) == 3 else (200, 200, 200)):
            colors.append(max(0, min(255, int(round(float(channel))))))

    if not coords:
        return None

    mid = len(coords) // 2
    mx = sorted(point[0] for point in coords)[mid]
    my = sorted(point[1] for point in coords)[mid]
    mz = sorted(point[2] for point in coords)[mid]
    positions = array("f")
    for x, y, z in coords:
        # Rotate OpenSfM Z-up into Three.js Y-up around the cloud's median center.
        positions.extend((x - mx, z - mz, -(y - my)))

    temp = cache.with_suffix(".tmp")
    with temp.open("wb") as output:
        output.write(struct.pack("<I", len(coords)))
        output.write(positions.tobytes())
        output.write(colors)
    temp.replace(cache)
    return cache


def _record_odm_line(job_id: int | None, raw_line: bytes):
    line = strip_ansi(raw_line.decode("utf-8", errors="replace")).strip()
    if not line:
        return
    if "Pulling from " in line or "Unable to find image" in line:
        if job_id is not None:
            ACTIVE_STAGES[job_id] = "pulling"
        log.info("Scan %s: %s", job_id, line)
        return
    if match := STAGE_PATTERN.search(line):
        stage = match.group(1).lower()
        if job_id is not None:
            ACTIVE_STAGES[job_id] = stage
        log.info("Scan %s: ODM stage -> %s", job_id, stage)
        return
    if any(marker in line for marker in ("[INFO] Loading ", "[INFO] Found ", "[INFO] Initializing ODM", "[ERROR]", "Status: Downloaded")):
        log.info("Scan %s: %s", job_id, line)


def run_odm(cmd, log_path, job_id: int | None = None):
    with log_path.open("ab") as output:
        start = output.tell()
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert process.stdout is not None
        for raw_line in process.stdout:
            output.write(raw_line)
            output.flush()
            _record_odm_line(job_id, raw_line)
        returncode = process.wait()
    if returncode == 0:
        return

    with log_path.open("rb") as output:
        output.seek(max(start, log_path.stat().st_size - 8192))
        tail = strip_ansi(output.read().decode("utf-8", errors="replace")).strip()
    if returncode == 137 or "Killed" in tail or "Error code 137" in tail:
        raise RuntimeError("ODM was killed. Check available RAM or lower ODM_POINT_CLOUD_QUALITY.")
    if returncode == 125:
        raise RuntimeError(f"Docker could not start ODM. {tail[-800:]}")
    raise RuntimeError(
        f"ODM failed (exit {returncode}). Check photo overlap and sharpness, "
        "then see the processing log for details."
    )


def raster_info(source):
    return json.loads(subprocess.check_output(["gdalinfo", "-json", str(source)], text=True))


def create_orthophoto_preview(source, destination):
    width, height = raster_info(source)["size"]
    scale = min(1, 4096 / max(width, height))
    subprocess.run(
        ["gdal_translate", "-q", "-of", "PNG", "-r", "average", "-outsize",
         str(max(1, round(width * scale))), str(max(1, round(height * scale))),
         str(source), str(destination)],
        check=True,
        env={**os.environ, "GDAL_PAM_ENABLED": "NO"},
    )


def write_y_up_model(source, destination):
    # ODM writes Z-up geometry. Rotate the scene to glTF's Y-up axis without re-encoding the mesh.
    with source.open("rb") as model, destination.open("wb") as output:
        magic, version, size, json_size, chunk = struct.unpack("<4sIII4s", model.read(20))
        if (magic, version, chunk) != (b"glTF", 2, b"JSON") or size != source.stat().st_size or json_size > size - 20:
            raise RuntimeError("ODM produced an invalid GLB model.")
        document = json.loads(model.read(json_size))
        nodes = document["nodes"]
        for scene in document["scenes"]:
            root = {
                "rotation": [-math.sqrt(0.5), 0, 0, math.sqrt(0.5)],
                "children": scene["nodes"],
            }
            scene["nodes"] = [len(nodes)]
            nodes.append(root)
        metadata = json.dumps(document, separators=(",", ":")).encode("utf-8")
        metadata += b" " * (-len(metadata) % 4)
        output.write(struct.pack("<4sIII4s", magic, version, size - json_size + len(metadata), len(metadata), chunk))
        output.write(metadata)
        shutil.copyfileobj(model, output)


def process_scan_task(job_id: int, captures: list[Path]):
    with database.SessionLocal() as db:
        job = db.get(ScanJob, job_id)
        if job is None:
            return

        job_folder = DATA_DIR / str(job_id)
        images = job_folder / "images"
        staging = job_folder / "results"
        public = DATA_DIR / "public" / str(job_id)
        published = False
        try:
            images.mkdir()
            job.status = JobStatus.EXTRACTING_FRAMES
            db.commit()
            log.info("Scan %s: preparing %d capture file(s)", job_id, len(captures))
            videos = [source for source in captures if source.suffix in VIDEO_EXTENSIONS]
            video_fps = video_extraction_fps(videos) if videos else DEFAULT_VIDEO_FPS
            if videos:
                log.info("Scan %s: extracting video frames at %.3g fps", job_id, video_fps)
            for index, source in enumerate(captures):
                if source.suffix in VIDEO_EXTENSIONS:
                    extract_frames(source, images / f"capture_{index:04d}_%06d.jpg", fps=video_fps)
                else:
                    # Keep original EXIF and avoid storing two copies of large JPEG inputs.
                    os.link(source, images / f"capture_{index:04d}.jpg")

            frame_count = len(list(images.iterdir()))
            if frame_count < 3:
                raise RuntimeError("A scan needs at least 3 overlapping photos or video frames.")

            job.status = JobStatus.PROCESSING_ODM
            db.commit()
            log.info("Scan %s: extracted %d images, starting ODM", job_id, frame_count)
            log_path = job_folder / "processing.log"
            run_odm(odm_command(job_id), log_path=log_path, job_id=job_id)

            model = job_folder / "odm_texturing" / "odm_textured_model_geo.glb"
            orthophoto = job_folder / "odm_orthophoto" / "odm_orthophoto.tif"
            for source, description in [(model, "the GLB model"), (orthophoto, "the orthophoto")]:
                if not source.is_file() or not source.stat().st_size:
                    raise RuntimeError(f"ODM did not produce {description}. See the processing log.")

            georeferenced = (job_folder / "odm_georeferencing" / "proj.txt").is_file()
            info = raster_info(orthophoto)
            if georeferenced:
                extent = info.get("wgs84Extent", {}).get("coordinates")
                if extent and extent[0]:
                    longitude, latitude = zip(*extent[0])
                    job.latitude = (min(latitude) + max(latitude)) / 2
                    job.longitude = (min(longitude) + max(longitude)) / 2
            elif (long_side := max(info["size"])) < 1536:
                rerender_local_orthophoto(job_id, orthophoto, log_path, long_side)

            job.status = JobStatus.DOWNLOADING_RESULTS
            db.commit()
            log.info("Scan %s: publishing GLB model and orthophoto", job_id)
            staging.mkdir()
            create_orthophoto_preview(orthophoto, staging / "orthophoto.png")
            write_y_up_model(model, staging / "model.glb")
            orthophoto.rename(staging / "orthophoto.tif")
            public.parent.mkdir(exist_ok=True)
            staging.rename(public)
            published = True
            job.model_path = f"/public/{job_id}/model.glb"
            job.orthophoto_path = f"/public/{job_id}/orthophoto.tif"
            try:
                shutil.rmtree(job_folder)
            except OSError:
                log.exception("Could not clean up scan %s", job_id)
            job.status = JobStatus.COMPLETED
            db.commit()
            log.info("Scan %s: completed", job_id)
        except Exception as error:
            log.exception("Scan %s failed", job_id)
            db.rollback()
            if published:
                shutil.rmtree(public, ignore_errors=True)
            job.status = JobStatus.FAILED
            job.error_message = str(error)
            db.commit()
        finally:
            ACTIVE_STAGES.pop(job_id, None)
