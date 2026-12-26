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


def odm_command(job_id, *extra_args):
    return [
        *odm_container(job_id),
        "--project-path", "/datasets", "--gltf", "--use-3dmesh",
        "--pc-quality", os.getenv("ODM_POINT_CLOUD_QUALITY", "high"),
        "--mesh-size", "300000",
        "--orthophoto-resolution", str(ORTHOPHOTO_RESOLUTION),
        "--max-concurrency", os.getenv("ODM_MAX_CONCURRENCY", "2"),
        *extra_args,
        str(job_id),
    ]


PLY_TYPES = {
    "char": ("b", 1),
    "int8": ("b", 1),
    "uchar": ("B", 1),
    "uint8": ("B", 1),
    "short": ("h", 2),
    "int16": ("h", 2),
    "ushort": ("H", 2),
    "uint16": ("H", 2),
    "int": ("i", 4),
    "int32": ("i", 4),
    "uint": ("I", 4),
    "uint32": ("I", 4),
    "float": ("f", 4),
    "float32": ("f", 4),
    "double": ("d", 8),
    "float64": ("d", 8),
}


def prune_point_cloud_outliers(ply_path: Path, radius_multiplier: float = 5.0) -> tuple[int, int]:
    """Remove non-finite and extreme far-field outlier points that collapse PoissonRecon's octree."""
    if not ply_path.is_file() or not ply_path.stat().st_size:
        return (0, 0)

    header_lines: list[bytes] = []
    endian: str | None = None
    vertex_count = 0
    vertex_line_index = -1
    current_element: str | None = None
    props: dict[str, tuple[int, str]] = {}
    stride = 0

    with ply_path.open("rb") as source:
        while True:
            raw = source.readline()
            if not raw:
                return (0, 0)
            header_lines.append(raw)
            text = raw.decode("ascii", errors="replace").strip()
            parts = text.split()
            if text == "end_header":
                break
            if not parts:
                continue
            if parts[0] == "format" and len(parts) >= 2:
                if parts[1] == "binary_little_endian":
                    endian = "<"
                elif parts[1] == "binary_big_endian":
                    endian = ">"
                else:
                    return (0, 0)
            elif parts[0] == "element" and len(parts) == 3:
                current_element = parts[1]
                count = int(parts[2])
                if current_element == "vertex":
                    vertex_count = count
                    vertex_line_index = len(header_lines) - 1
                elif count > 0:
                    return (0, 0)
            elif parts[0] == "property" and current_element == "vertex":
                if len(parts) != 3 or parts[1] not in PLY_TYPES:
                    return (0, 0)
                fmt, size = PLY_TYPES[parts[1]]
                props[parts[2]] = (stride, fmt)
                stride += size

        header_end = source.tell()
        if endian is None or vertex_count < 100 or stride <= 0 or vertex_line_index < 0:
            return (0, vertex_count)
        if not all(axis in props for axis in ("x", "y", "z")):
            return (0, vertex_count)
        if header_end + vertex_count * stride > ply_path.stat().st_size:
            return (0, vertex_count)

        xyz_packed = (
            props["x"][0] == 0
            and props["x"][1] == props["y"][1] == props["z"][1]
            and props["y"][0] == props["x"][0] + struct.calcsize(props["x"][1])
            and props["z"][0] == props["y"][0] + struct.calcsize(props["y"][1])
        )
        xyz_struct = struct.Struct(f"{endian}{props['x'][1] * 3}") if xyz_packed else None
        axis_structs = [
            (props[axis][0], struct.Struct(f"{endian}{props[axis][1]}"))
            for axis in ("x", "y", "z")
        ]
        normal_names = next(
            (names for names in (("nx", "ny", "nz"), ("normalx", "normaly", "normalz"))
             if all(name in props for name in names)),
            None,
        )
        normal_structs = (
            [(props[name][0], struct.Struct(f"{endian}{props[name][1]}")) for name in normal_names]
            if normal_names else ()
        )

        def read_xyz(buf: bytes, offset: int) -> tuple[float, float, float]:
            if xyz_struct is not None:
                return xyz_struct.unpack_from(buf, offset)
            return (
                axis_structs[0][1].unpack_from(buf, offset + axis_structs[0][0])[0],
                axis_structs[1][1].unpack_from(buf, offset + axis_structs[1][0])[0],
                axis_structs[2][1].unpack_from(buf, offset + axis_structs[2][0])[0],
            )

        def normals_finite(buf: bytes, offset: int) -> bool:
            for rel, st in normal_structs:
                if not math.isfinite(st.unpack_from(buf, offset + rel)[0]):
                    return False
            return True

        chunk_vertices = 65536
        sample_step = max(1, vertex_count // 50000)
        samples: list[tuple[float, float, float]] = []
        seen = 0
        while seen < vertex_count:
            count = min(chunk_vertices, vertex_count - seen)
            chunk = source.read(count * stride)
            if len(chunk) < count * stride:
                return (0, vertex_count)
            start_local = (-seen) % sample_step
            for local in range(start_local, count, sample_step):
                off = local * stride
                x, y, z = read_xyz(chunk, off)
                if math.isfinite(x) and math.isfinite(y) and math.isfinite(z) and normals_finite(chunk, off):
                    samples.append((x, y, z))
            seen += count

        if len(samples) < 100:
            return (0, vertex_count)

        mid = len(samples) // 2
        mx = sorted(point[0] for point in samples)[mid]
        my = sorted(point[1] for point in samples)[mid]
        mz = sorted(point[2] for point in samples)[mid]
        dists = sorted(math.hypot(x - mx, y - my, z - mz) for x, y, z in samples)
        r95 = dists[int(0.95 * (len(dists) - 1))]
        max_r_sq = max(r95 * radius_multiplier, 1e-3) ** 2

        source.seek(header_end)
        body_tmp = ply_path.with_suffix(".body.tmp")
        out_tmp = ply_path.with_suffix(".pruned.tmp")
        kept = 0
        removed = 0
        try:
            with body_tmp.open("wb") as body:
                remaining = vertex_count
                while remaining > 0:
                    count = min(chunk_vertices, remaining)
                    chunk = source.read(count * stride)
                    out_buf = bytearray()
                    for local in range(count):
                        off = local * stride
                        x, y, z = read_xyz(chunk, off)
                        dx, dy, dz = x - mx, y - my, z - mz
                        if (
                            math.isfinite(x)
                            and math.isfinite(y)
                            and math.isfinite(z)
                            and dx * dx + dy * dy + dz * dz <= max_r_sq
                            and normals_finite(chunk, off)
                        ):
                            out_buf.extend(chunk[off:off + stride])
                            kept += 1
                        else:
                            removed += 1
                    if out_buf:
                        body.write(out_buf)
                    remaining -= count

            if removed == 0 or kept < 100:
                return (0, vertex_count)

            eol = b"\r\n" if header_lines[vertex_line_index].endswith(b"\r\n") else b"\n"
            header_lines[vertex_line_index] = f"element vertex {kept}".encode("ascii") + eol
            with out_tmp.open("wb") as output, body_tmp.open("rb") as body:
                for line in header_lines:
                    output.write(line)
                shutil.copyfileobj(body, output)
            out_tmp.replace(ply_path)
            return (removed, kept)
        finally:
            body_tmp.unlink(missing_ok=True)
            out_tmp.unlink(missing_ok=True)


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
    if len(coords) >= 20:
        dists = sorted(math.hypot(x - mx, y - my, z - mz) for x, y, z in coords)
        max_r_sq = max(dists[int(0.95 * (len(dists) - 1))] * 5.0, 1e-3) ** 2
        filtered_coords = []
        filtered_colors = bytearray()
        for idx, (x, y, z) in enumerate(coords):
            dx, dy, dz = x - mx, y - my, z - mz
            if dx * dx + dy * dy + dz * dz <= max_r_sq:
                filtered_coords.append((x, y, z))
                filtered_colors.extend(colors[idx * 3:idx * 3 + 3])
        if filtered_coords:
            coords = filtered_coords
            colors = filtered_colors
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


def publish_orthophoto(source: Path, destination: Path, info: dict):
    compression = (info.get("metadata") or {}).get("IMAGE_STRUCTURE", {}).get("COMPRESSION")
    if compression:
        source.rename(destination)
        return
    # ODM omits GeoTIFF compression for non-georeferenced scans; compress losslessly before publishing.
    subprocess.run(
        ["gdal_translate", "-q", "-of", "GTiff",
         "-co", "TILED=YES", "-co", "COMPRESS=DEFLATE",
         "-co", "PREDICTOR=2", "-co", "BIGTIFF=IF_SAFER",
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
            run_odm(odm_command(job_id, "--end-with", "odm_filterpoints"), log_path=log_path, job_id=job_id)
            removed, kept = prune_point_cloud_outliers(job_folder / "odm_filterpoints" / "point_cloud.ply")
            if removed:
                log.info("Scan %s: pruned %d extreme outlier point(s) from point cloud (%d kept)", job_id, removed, kept)
            run_odm(odm_command(job_id, "--rerun-from", "odm_meshing"), log_path=log_path, job_id=job_id)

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
                info = raster_info(orthophoto)

            job.status = JobStatus.DOWNLOADING_RESULTS
            db.commit()
            log.info("Scan %s: publishing GLB model and orthophoto", job_id)
            staging.mkdir()
            create_orthophoto_preview(orthophoto, staging / "orthophoto.png")
            write_y_up_model(model, staging / "model.glb")
            publish_orthophoto(orthophoto, staging / "orthophoto.tif", info)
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
