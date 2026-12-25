import { useEffect, useRef, useState } from 'react';
import { ChevronRight, RefreshCw, Trash2 } from 'lucide-react';
import { API_URL, type Job } from '../api';

const statusLabel: Record<string, string> = {
  PENDING: 'Sorban áll',
  EXTRACTING_FRAMES: 'Felvételek előkészítése',
  UPLOADING_TO_ODM: 'Felvételek előkészítése',
  PROCESSING_ODM: '3D rekonstrukció',
  DOWNLOADING_RESULTS: 'Eredmények mentése',
  COMPLETED: 'Elkészült',
  FAILED: 'Sikertelen',
};
const dateFormat = new Intl.DateTimeFormat('hu-HU', { dateStyle: 'medium', timeStyle: 'short' });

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
    if (deleting.current || !window.confirm(`Törlöd ezt a szkennelést? ${job.name}`)) return;
    deleting.current = true;
    setDeleteError('');
    try {
      const response = await fetch(`${API_URL}/jobs/${job.id}`, { method: 'DELETE' });
      if (!response.ok) throw new Error();
      setJobs(previous => previous.filter(item => item.id !== job.id));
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
          const hasResults = job.status === 'COMPLETED' && (job.model_path || job.orthophoto_path);
          return (
            <li key={job.id}>
              <div className="scan-row">
                <div className="scan-title">
                  <h2>{job.name}</h2>
                  <time dateTime={job.created_at}>{dateFormat.format(new Date(job.created_at))}</time>
                </div>
                <span className="scan-status" data-status={job.status}>{statusLabel[job.status] ?? job.status}</span>
                <div className="scan-actions">
                  {hasResults && (
                    <button className="button" onClick={() => onViewJob(job)}>
                      Megnyitás <ChevronRight size={16} aria-hidden="true" />
                    </button>
                  )}
                  {finished && (
                    <button className="icon-button" onClick={() => void deleteJob(job)}
                      aria-label={`Törlés: ${job.name}`}>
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
                  {job.processing_log_path && (
                    <a href={`${API_URL}${job.processing_log_path}`}>Feldolgozási napló letöltése</a>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
