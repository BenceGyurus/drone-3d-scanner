declare module 'three' {
  export class Color {
    constructor(value: string | number);
  }
  export class Vector3 {
    x: number;
    y: number;
    z: number;
    set(x: number, y: number, z: number): this;
  }
  export class Scene {
    background: Color | null;
    add(object: unknown): this;
  }
  export class PerspectiveCamera {
    aspect: number;
    near: number;
    far: number;
    position: Vector3;
    constructor(fov?: number, aspect?: number, near?: number, far?: number);
    lookAt(x: number, y: number, z: number): void;
    updateProjectionMatrix(): void;
  }
  export class WebGLRenderer {
    domElement: HTMLCanvasElement;
    constructor(params?: { antialias?: boolean; powerPreference?: string });
    setPixelRatio(value: number): void;
    setSize(width: number, height: number, updateStyle?: boolean): void;
    render(scene: Scene, camera: PerspectiveCamera): void;
    dispose(): void;
  }
  export class BufferAttribute {
    constructor(array: ArrayLike<number>, itemSize: number, normalized?: boolean);
  }
  export class BufferGeometry {
    setAttribute(name: string, attribute: BufferAttribute): this;
    dispose(): void;
  }
  export class PointsMaterial {
    constructor(params?: { size?: number; vertexColors?: boolean; sizeAttenuation?: boolean });
    dispose(): void;
  }
  export class Points {
    constructor(geometry: BufferGeometry, material: PointsMaterial);
  }
}

declare module 'three/examples/jsm/controls/OrbitControls.js' {
  import type { PerspectiveCamera } from 'three';

  export class OrbitControls {
    enableDamping: boolean;
    dampingFactor: number;
    target: { set(x: number, y: number, z: number): void };
    constructor(camera: PerspectiveCamera, domElement: HTMLElement);
    update(): boolean;
    dispose(): void;
  }
}
