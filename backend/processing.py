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

log = logging.getLogger(__name__)
DATA_DIR = database.DATA_DIR
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi"}
PHOTO_EXTENSIONS = {".jpg", ".jpeg"}
ODM_IMAGE = "opendronemap/odm@sha256:c0d9a0c56fcb97277b9a9f0c30f2c274afb14344ec378c9bb1d231623017596b"
ORTHOPHOTO_RESOLUTION = 2


def extract_frames(video, pattern):
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", "0:v:0",
         "-vf", "fps=2", "-q:v", "2", "-threads", "2", str(pattern)],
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
    run_odm(command, log_path=log_path)
    detail.replace(orthophoto)


def run_odm(cmd, log_path):
    with log_path.open("ab") as output:
        start = output.tell()
        result = subprocess.run(cmd, stdout=output, stderr=subprocess.STDOUT)
    if result.returncode == 0:
        return

    with log_path.open("rb") as output:
        output.seek(max(start, log_path.stat().st_size - 8192))
        tail = output.read().decode("utf-8", errors="replace").strip()
    if result.returncode == 137 or "Killed" in tail or "Error code 137" in tail:
        raise RuntimeError("ODM was killed. Check available RAM or lower ODM_POINT_CLOUD_QUALITY.")
    if result.returncode == 125:
        raise RuntimeError(f"Docker could not start ODM. {tail[-800:]}")
    raise RuntimeError(
        f"ODM failed (exit {result.returncode}). Check photo overlap and sharpness, "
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
            for index, source in enumerate(captures):
                if source.suffix in VIDEO_EXTENSIONS:
                    extract_frames(source, images / f"capture_{index:04d}_%06d.jpg")
                else:
                    # Keep original EXIF and avoid storing two copies of large JPEG inputs.
                    os.link(source, images / f"capture_{index:04d}.jpg")

            if len(list(images.iterdir())) < 3:
                raise RuntimeError("A scan needs at least 3 overlapping photos or video frames.")

            job.status = JobStatus.PROCESSING_ODM
            db.commit()
            log_path = job_folder / "processing.log"
            run_odm(odm_command(job_id), log_path=log_path)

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
        except Exception as error:
            log.exception("Scan %s failed", job_id)
            db.rollback()
            if published:
                shutil.rmtree(public, ignore_errors=True)
            job.status = JobStatus.FAILED
            job.error_message = str(error)
            db.commit()
