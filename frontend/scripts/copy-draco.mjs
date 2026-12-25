import { copyFile, mkdir } from 'node:fs/promises';

const source = new URL('../node_modules/three/examples/jsm/libs/draco/gltf/', import.meta.url);
const destination = new URL('../public/draco/', import.meta.url);

await mkdir(destination, { recursive: true });
await Promise.all(
  ['draco_decoder.js', 'draco_decoder.wasm', 'draco_wasm_wrapper.js'].map(file =>
    copyFile(new URL(file, source), new URL(file, destination)),
  ),
);
