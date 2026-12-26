import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { API_URL } from '../api';

const numberFormat = new Intl.NumberFormat('hu-HU');

function robustRadius(positions: Float32Array, count: number): number {
  const step = Math.max(1, Math.floor(count / 2000));
  const distances: number[] = [];
  for (let i = 0; i < count; i += step) {
    const x = positions[i * 3];
    const y = positions[i * 3 + 1];
    const z = positions[i * 3 + 2];
    distances.push(Math.hypot(x, y, z));
  }
  if (!distances.length) return 10;
  distances.sort((a, b) => a - b);
  return Math.max(distances[Math.floor(distances.length * 0.92)] || 10, 1);
}

export default function PointCloudPreview({ path }: { path: string }) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [pointCount, setPointCount] = useState<number | null>(null);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const controller = new AbortController();
    let frameId = 0;
    let renderer: THREE.WebGLRenderer | null = null;
    let controls: OrbitControls | null = null;
    let geometry: THREE.BufferGeometry | null = null;
    let material: THREE.PointsMaterial | null = null;
    let observer: ResizeObserver | null = null;

    async function load() {
      try {
        const response = await fetch(`${API_URL}${path}`, { signal: controller.signal });
        if (!response.ok) throw new Error();
        const buffer = await response.arrayBuffer();
        if (controller.signal.aborted || !container) return;
        if (buffer.byteLength < 4) throw new Error();

        const view = new DataView(buffer);
        const count = view.getUint32(0, true);
        if (count === 0 || buffer.byteLength < 4 + count * 15) throw new Error();

        const positions = new Float32Array(buffer, 4, count * 3);
        const colors = new Uint8Array(buffer, 4 + count * 12, count * 3);
        const radius = robustRadius(positions, count);

        const scene = new THREE.Scene();
        scene.background = new THREE.Color('#242e2a');

        const width = Math.max(container.clientWidth, 300);
        const height = Math.max(container.clientHeight, 280);
        const camera = new THREE.PerspectiveCamera(50, width / height, radius * 0.005, radius * 40);
        camera.position.set(radius * 1.15, radius * 0.95, radius * 1.15);
        camera.lookAt(0, 0, 0);

        renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'low-power' });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setSize(width, height);
        container.replaceChildren(renderer.domElement);

        geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
        geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3, true));
        material = new THREE.PointsMaterial({ size: 2.8, vertexColors: true, sizeAttenuation: false });
        scene.add(new THREE.Points(geometry, material));

        controls = new OrbitControls(camera, renderer.domElement);
        controls.enableDamping = true;
        controls.dampingFactor = 0.08;
        controls.target.set(0, 0, 0);
        controls.update();

        const activeRenderer = renderer;
        const activeControls = controls;
        observer = new ResizeObserver(() => {
          const nextWidth = Math.max(container.clientWidth, 1);
          const nextHeight = Math.max(container.clientHeight, 1);
          camera.aspect = nextWidth / nextHeight;
          camera.updateProjectionMatrix();
          activeRenderer.setSize(nextWidth, nextHeight);
        });
        observer.observe(container);

        const render = () => {
          activeControls.update();
          activeRenderer.render(scene, camera);
          frameId = requestAnimationFrame(render);
        };
        render();

        setPointCount(count);
        setStatus('ready');
      } catch {
        if (!controller.signal.aborted) setStatus('error');
      }
    }

    void load();
    return () => {
      controller.abort();
      cancelAnimationFrame(frameId);
      observer?.disconnect();
      controls?.dispose();
      geometry?.dispose();
      material?.dispose();
      renderer?.dispose();
      container.replaceChildren();
    };
  }, [path]);

  return (
    <div className="preview-stage">
      <div ref={containerRef} className="preview-canvas" aria-label="Előzetes 3D pontfelhő" />
      {status === 'loading' && <p className="viewport-message" role="status">Előzetes 3D pontfelhő betöltése…</p>}
      {status === 'error' && <p className="viewport-message" role="alert">Az előzetes 3D pontfelhő nem jeleníthető meg.</p>}
      {status === 'ready' && pointCount !== null && (
        <p className="preview-hint">{numberFormat.format(pointCount)} pont · húzással forgatható, görgővel nagyítható</p>
      )}
    </div>
  );
}
