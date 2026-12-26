from datetime import datetime

from pydantic import BaseModel, ConfigDict

from models import JobStatus


class ScanJob(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: JobStatus
    progress_stage: str | None = None
    error_message: str | None = None
    processing_log_path: str | None = None
    preview_topview_path: str | None = None
    preview_pointcloud_path: str | None = None
    model_path: str | None = None
    orthophoto_path: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    created_at: datetime
    updated_at: datetime | None = None
