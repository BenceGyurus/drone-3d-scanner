import { lazy, Suspense, useState } from 'react';
import { ScanLine } from 'lucide-react';
import './App.css';
import Upload from './components/Upload';
import Library from './components/Library';
import type { Job } from './api';

const ModelViewer = lazy(() => import('./components/ModelViewer'));

function App() {
  const [page, setPage] = useState<'upload' | 'library'>('upload');
  const [viewingJob, setViewingJob] = useState<Job | null>(null);

  function navigate(next: typeof page) {
    setPage(next);
    setViewingJob(null);
  }

  return (
    <>
      <header className="app-header">
        <div className="header-inner">
          <span className="brand"><ScanLine size={22} aria-hidden="true" /> Drone 3D Scanner</span>
          <nav className="navigation" aria-label="Fő navigáció">
            <button aria-current={page === 'upload' ? 'page' : undefined} onClick={() => navigate('upload')}>Új szkennelés</button>
            <button aria-current={page === 'library' ? 'page' : undefined} onClick={() => navigate('library')}>Szkennelések</button>
          </nav>
        </div>
      </header>

      <main className="workspace">
        {viewingJob ? (
          <Suspense fallback={<p role="status">Megjelenítő betöltése…</p>}>
            <ModelViewer key={viewingJob.id} job={viewingJob} onBack={() => setViewingJob(null)} />
          </Suspense>
        ) : page === 'upload' ? (
          <Upload onUploadSuccess={() => navigate('library')} />
        ) : (
          <Library onViewJob={setViewingJob} onNewScan={() => navigate('upload')} />
        )}
      </main>
    </>
  );
}

export default App;
