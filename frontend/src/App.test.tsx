import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import ModelViewer from './components/ModelViewer';

vi.mock('@google/model-viewer', () => ({}));
const fetchMock = vi.fn<typeof fetch>();
vi.stubGlobal('fetch', fetchMock);

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => Response.json([]));
});

describe('Scanner', () => {
  it('opens the upload form by default', () => {
    render(<App />);
    expect(screen.getByText('Drone 3D Scanner')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Új szkennelés' })).toBeInTheDocument();
  });

  it('opens the scan library', async () => {
    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: 'Szkennelések' }));
    expect(await screen.findByText('Még nincs szkennelés.')).toBeInTheDocument();
  });

  it('uploads footage from different angles as a single scan', async () => {
    render(<App />);
    fireEvent.change(screen.getByLabelText('Szkennelés neve'), { target: { value: 'Roof' } });
    fireEvent.change(screen.getByLabelText('Fotók és videók'), {
      target: { files: [new File(['nadir'], 'roof.mov'), new File(['orbit'], 'side.mp4')] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Feldolgozás indítása' }));

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
      const form = post?.[1]?.body as FormData;
      expect(form?.get('name')).toBe('Roof');
      expect(form?.getAll('files').map(file => (file as File).name)).toEqual(['roof.mov', 'side.mp4']);
    });
  });

  it('switches from the GLB model to the orthophoto and supports downloading both', () => {
    const { container } = render(<ModelViewer job={{
      id: 7,
      name: 'Tető',
      status: 'COMPLETED',
      created_at: '2026-11-26T00:00:00Z',
      model_path: '/public/7/model.glb',
      orthophoto_path: '/public/7/orthophoto.tif',
    }} />);

    expect(container.querySelector('model-viewer')).toHaveAttribute('src', '/api/public/7/model.glb?v=2026-11-26T00%3A00%3A00Z');
    expect(screen.getByRole('link', { name: 'GLB letöltése' })).toHaveAttribute('download');
    fireEvent.click(screen.getByRole('button', { name: 'Felülnézet' }));
    expect(screen.getByRole('img', { name: 'Tető felülnézete' })).toHaveAttribute('src', '/api/public/7/orthophoto.png?v=2026-11-26T00%3A00%3A00Z');
    expect(screen.getByRole('link', { name: 'TIFF letöltése' })).toHaveAttribute('href', '/api/jobs/7/download/orthophoto');
  });

  it('shows live ODM stage and opens the live processing log', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith('/jobs/')) {
        return Response.json([{
          id: 9,
          name: 'Udvar',
          status: 'PROCESSING_ODM',
          progress_stage: 'openmvs',
          processing_log_path: '/jobs/9/log',
          created_at: '2026-12-25T21:30:00Z',
        }]);
      }
      if (url.endsWith('/jobs/9/log?lines=80')) {
        return new Response('[INFO] Running openmvs stage\nDensifying point cloud...', {
          headers: { 'Content-Type': 'text/plain' },
        });
      }
      return Response.json([]);
    });

    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: 'Szkennelések' }));

    expect(await screen.findByText('Sűrű pontfelhő készítése')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Napló' }));
    expect(await screen.findByText(/Densifying point cloud/)).toBeInTheDocument();
  });

  it('opens the intermediate 2D and 3D preview panel while exportable model is still processing', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith('/jobs/')) {
        return Response.json([{
          id: 11,
          name: 'Ház',
          status: 'PROCESSING_ODM',
          progress_stage: 'openmvs',
          preview_topview_path: '/jobs/11/preview/topview',
          preview_pointcloud_path: '/jobs/11/preview/pointcloud',
          created_at: '2026-12-26T00:15:00Z',
        }]);
      }
      return Response.json([]);
    });

    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: 'Szkennelések' }));

    const previewButton = await screen.findByRole('button', { name: 'Előnézet' });
    fireEvent.click(previewButton);
    expect(await screen.findByText(/exportálható 3D modell és felülnézet még készül/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '2D felülnézet' }));
    expect(screen.getByRole('img', { name: 'Ház előzetes 2D felülnézete' })).toHaveAttribute('src', '/api/jobs/11/preview/topview');
  });

  it('allows deleting a queued scan from the library', async () => {
    const confirmMock = vi.fn(() => true);
    vi.stubGlobal('confirm', confirmMock);
    try {
      fetchMock.mockImplementation(async (input, init) => {
        const url = String(input);
        if (init?.method === 'DELETE' && url.endsWith('/jobs/12')) {
          return Response.json({ status: 'ok' });
        }
        if (url.endsWith('/jobs/')) {
          return Response.json([{
            id: 12,
            name: 'Sorban álló',
            status: 'PENDING',
            created_at: '2026-12-26T01:30:00Z',
          }]);
        }
        return Response.json([]);
      });

      render(<App />);
      fireEvent.click(screen.getByRole('button', { name: 'Szkennelések' }));

      const removeButton = await screen.findByRole('button', { name: 'Eltávolítás a sorból: Sorban álló' });
      fireEvent.click(removeButton);
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledWith('/api/jobs/12', { method: 'DELETE' });
      });
    } finally {
      vi.unstubAllGlobals();
      vi.stubGlobal('fetch', fetchMock);
    }
  });
});
