# Changelog

A projekt a [Semantic Versioning](https://semver.org/) szabályait követi (`MAJOR.MINOR.PATCH`).

## [1.2.1]

### Javítva
- Extrém távoli pontfelhő-kiugrók (pl. horizont/égbolt zaj, `NaN`/`Inf` értékek) szűrése az `odm_filterpoints` és `odm_meshing` fázisok között, megelőzve a `PoissonRecon` octree összeomlását és a `texrecon` (`Building BVH from 0 faces`, `exit 134`) hibát, valamint a hiányos 3D mesh-eket.
- Kiugró pontok kiszűrése a félutas 3D ritka pontfelhő előnézetből is, így a kamera közelítése nem csúszik el távoli zajpontok miatt.
- Veszteségmentes GeoTIFF (`DEFLATE`, csempézett) tömörítés publikáláskor a nem georeferált (pl. videós) ortofotókhoz, jelentősen csökkentve a fájlméretet.

## [1.2.0]

### Hozzáadva
- Félutas előzetes vázlat feldolgozás közben: az `opensfm` fázis után azonnal megnyitható a forgatható **3D pontfelhő-előnézet** (`Three.js`) és a **2D felülnézeti vázlat** (`topview.png`), amíg az exportálható textúrázott 3D modell még készül.
- Sorban álló (`PENDING`) szkennelések törlése a felületről és a háttér-worker sorából.
- Perzisztens feldolgozási sor: a `PENDING` (sorban álló) szkennelések megmaradnak és automatikusan elindulnak konténer-újraindulás vagy Watchtower-frissítés után.

### Javítva
- Induláskori automatikus árva ODM konténer takarítás (`scanner.managed=1` és ODM image alapján), hogy újraindítás után ne maradjon párhuzamosan futó régi ODM konténer a háttérben.

## [1.1.0]

### Hozzáadva
- Élő ODM fáziskövetés (`progress_stage`) és fázis-mérföldkövek naplózása a backend Docker logba (Grafana/Loki kompatibilis, alacsony zajú kimenet).
- Élő, 5 másodpercenként frissülő feldolgozási napló (`GET /jobs/{id}/log?lines=80`) és lenyitható **Napló** nézet a felületen aktív és hibás szkennelésekhez is.
- Adaptív videó képkocka-mintavétel `ffprobe` alapon (`VIDEO_MAX_FRAMES`, alapértelmezésben `120`; `VIDEO_FPS`, alapértelmezésben `2.0`), hogy a hosszabb videók is gyorsan és alacsonyabb RAM-igénnyel fussanak le.
- Major SemVer Docker tag (`:1`) kiadása a CI/CD pipeline-ban a Watchtower-barát automatikus frissítéshez.

## [1.0.1]

### Javítva
- Konténer-ID felderítés javítása `/proc/self/mountinfo` és `/proc/self/cgroup` alapján, így Watchtower automatikus újraindítás / frissítés után (amikor a régi `hostname` megmarad) sem hibázik el a `docker inspect`.
- Explicit `HOST_DATA_DIR` környezeti változó elsőbbséget élvez az automatikus mount-felderítéssel szemben, és érthetőbb hibaüzenetet ad, ha a `docker inspect` mégis sikertelen.

## [1.0.0]

### Hozzáadva
- Teljes OpenDroneMap (ODM) 3D rekonstrukciós pipeline fotókból (JPEG) és videókból (MP4, MOV, AVI) több kameraállás együttes feltöltésével.
- Textúrázott, Y-up koordinátarendszerű GLB 3D modell generálás és interaktív böngészős megjelenítő (`@google/model-viewer`).
- Felülnézeti ortofotó (teljes felbontású GeoTIFF + PNG előnézet) generálás, GPS-koordináták kiolvasása és nagyítható nézet.
- Feldolgozási napló letöltése hibás futásokhoz, valamint kész GLB és TIFF fájlok letöltése.
- Docker Compose alapú telepítés Nginx reverse proxyval és automatikus GHCR CI/CD image-kiadással (`v*.*.*` tagekre).
