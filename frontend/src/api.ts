export const API_URL = import.meta.env.VITE_API_URL || '/api';

export type Job = {
  id: number;
  name: string;
  status: string;
  progress_stage?: string | null;
  error_message?: string | null;
  processing_log_path?: string | null;
  preview_topview_path?: string | null;
  preview_pointcloud_path?: string | null;
  latitude?: number | null;
  longitude?: number | null;
  model_path?: string | null;
  orthophoto_path?: string | null;
  created_at: string;
};
