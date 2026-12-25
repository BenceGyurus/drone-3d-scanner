import '@google/model-viewer';
import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Box, Download, Map, Maximize, Minimize } from 'lucide-react';
import { type Job, API_URL } from '../api';

function ModelStage({ url, name }: { url: string; name: string }) {
  const viewer = useRef<HTMLElement>(null);
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    const element = viewer.current;
    if (!element) return;
    const onLoad = () => setStatus('ready');
    const onError = () => setStatus('error');
    element.addEventListener('load', onLoad);
    element.addEventListener('error', onError);
    return () => {
      element.removeEventListener('load', onLoad);
      element.removeEventListener('error', onError);
    };
  }, []);

  return (
    <div className="viewport model-stage">
      <model-viewer ref={viewer} src={url} alt={`${name} 3D modellje`} camera-controls
        camera-orbit="30deg 50deg 100%" touch-action="pan-y" />
      {status === 'loading' && <p className="viewport-message" role="status">3D modell betöltése…</p>}
      {status === 'error' && <p className="viewport-message" role="alert">A 3D modell nem tölthető be. A fájlt alább letöltheted.</p>}
    </div>
  );
}

interface ModelViewerProps {
  job: Job;
  onBack?: () => void;
}

export default function ModelViewer({ job, onBack }: ModelViewerProps) {
  const [view, setView] = useState<'model' | 'ortho'>(job.model_path ? 'model' : 'ortho');
  const [nativeSize, setNativeSize] = useState(false);
  const [orthoFailed, setOrthoFailed] = useState(false);
  const model = job.model_path && `${API_URL}${job.model_path}`;
  const orthophoto = job.orthophoto_path && `${API_URL}${job.orthophoto_path}`;
  const downloadUrl = `${API_URL}/jobs/${job.id}/download`;
  const preview = orthophoto && orthophoto.replace(/\.tiff?$/i, '.png');
  const isGlb = Boolean(model && /\.glb$/i.test(model));
  const assetVersion = `?v=${encodeURIComponent(job.created_at)}`;
  const coordinates = isGlb && job.latitude != null && job.longitude != null
    ? `${job.latitude.toFixed(5)}, ${job.longitude.toFixed(5)}`
    : null;

  return (
    <section className="result" aria-labelledby="result-heading">
      {onBack && <button className="back-button" onClick={onBack}><ArrowLeft size={17} aria-hidden="true" /> Szkennelések</button>}
      <div className="page-heading result-heading">
        <h1 id="result-heading">{job.name}</h1>
        {coordinates && <span className="coordinates">{coordinates}</span>}
      </div>

      <div className="result-toolbar">
        <div className="view-switch" role="group" aria-label="Nézet">
          {model && <button className="button" aria-pressed={view === 'model'} onClick={() => setView('model')}>
            <Box size={17} aria-hidden="true" /> 3D modell
          </button>}
          {orthophoto && <button className="button" aria-pressed={view === 'ortho'} onClick={() => setView('ortho')}>
            <Map size={17} aria-hidden="true" /> Felülnézet
          </button>}
        </div>
        {view === 'ortho' && preview && !orthoFailed && (
          <button className="button" aria-pressed={nativeSize} onClick={() => setNativeSize(previous => !previous)}>
            {nativeSize ? <Minimize size={16} aria-hidden="true" /> : <Maximize size={16} aria-hidden="true" />}
            {nativeSize ? 'Kép igazítása' : 'Teljes előnézeti méret'}
          </button>
        )}
        <div className="download-row">
          {model && <a className="button primary" href={`${downloadUrl}/model`} download><Download size={17} aria-hidden="true" /> {isGlb ? 'GLB letöltése' : 'OBJ letöltése'}</a>}
          {orthophoto && <a className="button" href={`${downloadUrl}/orthophoto`} download><Download size={17} aria-hidden="true" /> TIFF letöltése</a>}
        </div>
      </div>

      {view === 'model' && model && (
        isGlb ? <ModelStage url={model + assetVersion} name={job.name} /> :
          <p className="viewport-message-static">Ez egy korábbi OBJ-modell. Letölthető és megnyitható egy 3D szerkesztőben.</p>
      )}
      {view === 'ortho' && preview && (orthoFailed
        ? <p className="viewport-message-static" role="status">Az előnézet nem érhető el. A teljes felbontású TIFF letölthető.</p>
        : <div className={`viewport orthophoto${nativeSize ? ' native-size' : ''}`} tabIndex={0} aria-label="Felülnézet">
            <img src={preview + assetVersion} alt={`${job.name} felülnézete`} onError={() => setOrthoFailed(true)} />
          </div>
      )}

    </section>
  );
}
