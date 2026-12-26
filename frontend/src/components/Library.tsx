import { Suspense, lazy, useEffect, useRef, useState } from 'react';
import { Box, ChevronRight, Eye, Map, RefreshCw, Terminal, Trash2 } from 'lucide-react';
import { API_URL, type Job } from '../api';

const PointCloudPreview = lazy(() => import('./PointCloudPreview'));

const statusLabel: Record<string, string> = {
  PENDING: 'Sorban áll',
  EXTRACTING_FRAMES: 'Felvételek előkészítése',
  UPLOADING_TO_ODM: 'Felvételek előkészítése',
  PROCESSING_ODM: '3D rekonstrukció',
  DOWNLOADING_RESULTS: 'Eredmények mentése',
  COMPLETED: 'Elkészült',
  FAILED: 'Sikertelen',
};
const stageLabel: Record<string, string> = {
  pulling: 'ODM image letöltése',
  dataset: 'Képek betöltése',
  split: 'Adathalmaz előkészítése',
  merge: 'Adathalmaz egyesítése',
  opensfm: 'Kamera-pozíciók és párosítás',
  openmvs: 'Sűrű pontfelhő készítése',
  odm_filterpoints: 'Pontfelhő tisztítása',
  odm_meshing: '3D háló építése',
  mvs_texturing: 'Textúrázás',
  odm_georeferencing: 'Georeferálás',
  odm_dem: 'Domborzatmodell',
  odm_orthophoto: 'Felülnézeti ortofotó',
  rerender_orthophoto: 'Felülnézet újragenerálása',
  odm_report: 'Összegzés',
  odm_postprocess: 'Véglegesítés',
};
const dateFormat = new Intl.DateTimeFormat('hu-HU', { dateStyle: 'medium', timeStyle: 'short' });

function LiveLog({ path, active }: { path: string; active: boolean }) {
  const [content, setContent] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const output = useRef<HTMLPreElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function fetchLog() {
      try {
        const response = await fetch(`${API_URL}${path}?lines=80`, { signal: controller.signal });
        if (!response.ok) throw new Error();
        const text = await response.text();
        if (controller.signal.aborted) return;
        setContent(text);
        setError('');
      } catch {
        if (!controller.signal.aborted) setError('A feldolgozási napló jelenleg nem olvasható.');
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (active) timer = setTimeout(fetchLog, 5000);
        }
      }
    }

    void fetchLog();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, active]);

  useEffect(() => {
    if (output.current) output.current.scrollTop = output.current.scrollHeight;
  }, [content]);

  return (
    <div className="live-log-panel">
      <div className="live-log-header">
        <span>{active ? 'Élő feldolgozási napló (utolsó 80 sor)' : 'Feldolgozási napló (utolsó 80 sor)'}</span>
        <a href={`${API_URL}${path}`}>Teljes napló letöltése</a>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && !content && <p className="live-log-empty" role="status">Napló betöltése…</p>}
      {!loading && !error && !content && <p className="live-log-empty">Még nincs naplóbejegyzés.</p>}
      {content && <pre ref={output} className="live-log">{content}</pre>}
    </div>
  );
}

function PreviewPanel({ job, active }: { job: Job; active: boolean }) {
  const [mode, setMode] = useState<'pointcloud' | 'topview'>(
    job.preview_pointcloud_path ? 'pointcloud' : 'topview',
  );
  const [topviewFailed, setTopviewFailed] = useState(false);
  const activeMode = mode === 'pointcloud' && job.preview_pointcloud_path
    ? 'pointcloud'
    : (job.preview_topview_path ? 'topview' : 'pointcloud');

  return (
    <div className="preview-panel">
      <div className="preview-panel-header">
        <p className="preview-banner">
          {active
            ? 'Előzetes vázlat — a részletes, exportálható 3D modell és felülnézet még készül.'
            : 'Előzetes vázlat a feldolgozásból.'}
        </p>
        {job.preview_pointcloud_path && job.preview_topview_path && (
          <div className="preview-switch" role="group" aria-label="Előnézet módja">
            <button
              className="button"
              aria-pressed={activeMode === 'pointcloud'}
              onClick={() => setMode('pointcloud')}
            >
              <Box size={15} aria-hidden="true" /> 3D vázlat
            </button>
            <button
              className="button"
              aria-pressed={activeMode === 'topview'}
              onClick={() => setMode('topview')}
            >
              <Map size={15} aria-hidden="true" /> 2D felülnézet
            </button>
          </div>
        )}
      </div>

      {activeMode === 'pointcloud' && job.preview_pointcloud_path && (
        <Suspense fallback={<p className="live-log-empty" role="status">Előzetes 3D pontfelhő betöltése…</p>}>
          <PointCloudPreview path={job.preview_pointcloud_path} />
        </Suspense>
      )}
      {activeMode === 'topview' && job.preview_topview_path && (
        topviewFailed
          ? <p className="live-log-empty" role="status">A 2D vázlat jelenleg nem tölthető be.</p>
          : <div className="preview-topview">
              <img
                src={`${API_URL}${job.preview_topview_path}`}
                alt={`${job.name} előzetes 2D felülnézete`}
                onError={() => setTopviewFailed(true)}
              />
            </div>
      )}
    </div>
  );
}

interface LibraryProps {
  onViewJob: (job: Job) => void;
  onNewScan: () => void;
}

export default function Library({ onViewJob, onNewScan }: LibraryProps) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState('');
  const [deleteError, setDeleteError] = useState('');
  const [openLogId, setOpenLogId] = useState<number | null>(null);
  const [openPreviewId, setOpenPreviewId] = useState<number | null>(null);
  const deleting = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function fetchJobs() {
      try {
        const response = await fetch(`${API_URL}/jobs/`, { signal: controller.signal });
        if (!response.ok) throw new Error();
        const next: Job[] = await response.json();
        if (controller.signal.aborted) return;
        setJobs(next);
        setError('');
      } catch {
        if (!controller.signal.aborted) setError('Nem sikerült betölteni a szkenneléseket.');
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          timer = setTimeout(fetchJobs, 5000);
        }
      }
    }

    void fetchJobs();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [refresh]);

  async function deleteJob(job: Job) {
    const prompt = job.status === 'PENDING'
      ? `Eltávolítod a sorból ezt a szkennelést? ${job.name}`
      : `Törlöd ezt a szkennelést? ${job.name}`;
    if (deleting.current || !window.confirm(prompt)) return;
    deleting.current = true;
    setDeleteError('');
    try {
      const response = await fetch(`${API_URL}/jobs/${job.id}`, { method: 'DELETE' });
      if (!response.ok) throw new Error();
      setJobs(previous => previous.filter(item => item.id !== job.id));
      if (openLogId === job.id) setOpenLogId(null);
      if (openPreviewId === job.id) setOpenPreviewId(null);
      setRefresh(previous => previous + 1);
    } catch {
      setDeleteError('Nem sikerült törölni a szkennelést.');
    } finally {
      deleting.current = false;
    }
  }

  return (
    <section aria-labelledby="library-heading">
      <div className="page-heading">
        <h1 id="library-heading">Szkennelések</h1>
        <button className="button" aria-label="Szkennelések frissítése" onClick={() => setRefresh(previous => previous + 1)}>
          <RefreshCw size={16} aria-hidden="true" /> Frissítés
        </button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {deleteError && <p className="error" role="alert">{deleteError}</p>}
      {loading && <p role="status">Betöltés…</p>}
      {!loading && !error && !jobs.length && (
        <div className="empty-library">
          <p>Még nincs szkennelés.</p>
          <button className="button primary" onClick={onNewScan}>Felvételek feltöltése</button>
        </div>
      )}

      <ul className="scans">
        {jobs.map(job => {
          const finished = job.status === 'COMPLETED' || job.status === 'FAILED';
          const deletable = finished || job.status === 'PENDING';
          const hasResults = job.status === 'COMPLETED' && (job.model_path || job.orthophoto_path);
          const hasPreview = !hasResults && Boolean(job.preview_pointcloud_path || job.preview_topview_path);
          const stage = job.progress_stage ? (stageLabel[job.progress_stage] ?? job.progress_stage) : null;
          const logOpen = openLogId === job.id && Boolean(job.processing_log_path);
          const previewOpen = openPreviewId === job.id && hasPreview;
          return (
            <li key={job.id}>
              <div className="scan-row">
                <div className="scan-title">
                  <h2>{job.name}</h2>
                  <time dateTime={job.created_at}>{dateFormat.format(new Date(job.created_at))}</time>
                </div>
                <div className="scan-status-group">
                  <span className="scan-status" data-status={job.status}>{statusLabel[job.status] ?? job.status}</span>
                  {stage && <span className="scan-stage">{stage}</span>}
                </div>
                <div className="scan-actions">
                  {hasPreview && (
                    <button
                      className="button"
                      aria-expanded={previewOpen}
                      onClick={() => setOpenPreviewId(current => (current === job.id ? null : job.id))}
                    >
                      <Eye size={15} aria-hidden="true" /> Előnézet
                    </button>
                  )}
                  {job.processing_log_path && (
                    <button
                      className="button"
                      aria-expanded={logOpen}
                      onClick={() => setOpenLogId(current => (current === job.id ? null : job.id))}
                    >
                      <Terminal size={15} aria-hidden="true" /> Napló
                    </button>
                  )}
                  {hasResults && (
                    <button className="button" onClick={() => onViewJob(job)}>
                      Megnyitás <ChevronRight size={16} aria-hidden="true" />
                    </button>
                  )}
                  {deletable && (
                    <button className="icon-button" onClick={() => void deleteJob(job)}
                      aria-label={job.status === 'PENDING' ? `Eltávolítás a sorból: ${job.name}` : `Törlés: ${job.name}`}>
                      <Trash2 size={17} aria-hidden="true" />
                    </button>
                  )}
                </div>
              </div>
              {!hasResults && job.status === 'COMPLETED' && (
                <p className="scan-error">Ehhez a szkenneléshez nincs megnyitható fájl. Futtasd újra az eredeti felvételekből.</p>
              )}
              {job.error_message && (
                <div className="scan-error">
                  <p>{job.error_message}</p>
                  {job.processing_log_path && !logOpen && (
                    <a href={`${API_URL}${job.processing_log_path}`}>Feldolgozási napló letöltése</a>
                  )}
                </div>
              )}
              {previewOpen && <PreviewPanel job={job} active={!finished} />}
              {logOpen && job.processing_log_path && (
                <LiveLog path={job.processing_log_path} active={!finished} />
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
