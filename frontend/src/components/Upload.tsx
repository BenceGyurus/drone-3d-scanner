import { useState, type FormEvent } from 'react';
import { UploadCloud, X } from 'lucide-react';
import { API_URL } from '../api';

const photoExtension = /\.jpe?g$/i;
const fileExtension = /\.(jpe?g|mp4|mov|avi)$/i;

export default function Upload({ onUploadSuccess }: { onUploadSuccess: () => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [name, setName] = useState('');
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState('');

  function addFiles(selection: FileList | File[]) {
    const incoming = Array.from(selection);
    if (incoming.length === 0 || uploading) return;
    if (incoming.some(file => !fileExtension.test(file.name) || file.size === 0)) {
      setError('JPEG, MP4, MOV vagy AVI fájlokat válassz. Az üres fájlokat hagyd ki.');
      return;
    }
    setFiles(previous => [...previous, ...incoming]);
    setName(previous => previous || incoming[0].name.replace(/\.[^.]+$/, ''));
    setError('');
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || files.length === 0 || uploading) return;
    if (files.every(file => photoExtension.test(file.name)) && files.length < 3) {
      setError('Adj hozzá legalább három átfedő fotót.');
      return;
    }
    setUploading(true);
    setError('');
    const form = new FormData();
    form.append('name', name.trim());
    for (const file of files) form.append('files', file);

    try {
      const response = await fetch(`${API_URL}/jobs/`, { method: 'POST', body: form });
      if (!response.ok) {
        setError('Nem sikerült elindítani a szkennelést. Ellenőrizd a fájlokat és próbáld újra.');
        return;
      }
      onUploadSuccess();
    } catch {
      setError('A szerver nem érhető el. Próbáld újra, ha helyreállt a kapcsolat.');
    } finally {
      setUploading(false);
    }
  }

  const size = new Intl.NumberFormat('hu-HU', { maximumFractionDigits: 1 }).format(
    files.reduce((total, file) => total + file.size, 0) / (1024 * 1024),
  );

  return (
    <div className="capture-layout">
      <section aria-labelledby="capture-heading">
        <h1 id="capture-heading">Új szkennelés</h1>
        <p className="intro">Töltsd fel ugyanannak a helyszínnek a felvételeit a 3D modellhez és a felülnézethez.</p>

        <form className="capture-form" onSubmit={handleSubmit} aria-busy={uploading}>
          <label className="field-label" htmlFor="scan-name">Szkennelés neve</label>
          <input id="scan-name" className="name-field" value={name}
            onChange={event => setName(event.target.value)} placeholder="Például Kerti ház" required disabled={uploading} />

          <div className={`drop-area${dragging ? ' is-dragging' : ''}`}
            onDragOver={event => { event.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={event => {
              event.preventDefault();
              setDragging(false);
              addFiles(event.dataTransfer.files);
            }}>
            <input
              className="file-field"
              id="captures"
              type="file"
              accept=".jpg,.jpeg,.mp4,.mov,.avi"
              aria-labelledby="capture-label"
              aria-describedby="drop-description file-formats"
              multiple
              disabled={uploading}
              onChange={event => {
                if (event.target.files) addFiles(event.target.files);
                event.target.value = '';
              }}
            />
            <label htmlFor="captures" className="drop-label">
              <UploadCloud aria-hidden="true" size={26} />
              <strong id="capture-label">Fotók és videók</strong>
              <span id="drop-description">Válassz fájlokat, vagy húzd őket ide.</span>
            </label>
            <p id="file-formats" className="file-formats">JPEG, MP4, MOV, AVI</p>
          </div>

          {files.length > 0 && (
            <div className="source-summary">
              <p role="status">{files.length} fájl <span>{size} MB</span></p>
              <ul className="source-list">
                {files.map((file, index) => (
                  <li key={`${index}-${file.name}`}>
                    <span>{file.name}</span>
                    <button type="button" className="icon-button" disabled={uploading}
                      aria-label={`Eltávolítás: ${file.name}`}
                      onClick={() => setFiles(previous => previous.filter((_, position) => index !== position))}>
                      <X size={16} aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {error && <p className="error" role="alert">{error}</p>}
          <button type="submit" className="button primary" disabled={!name.trim() || !files.length || uploading}>
            {uploading ? 'Feltöltés folyamatban…' : 'Feldolgozás indítása'}
          </button>
        </form>
      </section>

      <aside className="capture-notes" aria-labelledby="capture-guide">
        <h2 id="capture-guide">Felvételi útmutató</h2>
        <dl>
          <dt>Udvar</dt>
          <dd>Repülj párhuzamos sávokban, lefelé néző kamerával. A fa és az épületek mellé készíts ferde felvételeket is.</dd>
          <dt>Tető</dt>
          <dd>Járd körbe az épületet, lehetőleg különböző magasságokból. A tetősíkok és az eresz több képen is szerepeljenek.</dd>
          <dt>Részletesség</dt>
          <dd>Az eredeti, éles drónfotók őrzik meg a legtöbb részletet. A szomszédos felvételek nagyjából háromnegyede fedje egymást.</dd>
        </dl>
      </aside>
    </div>
  );
}
