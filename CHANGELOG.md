# Changelog

A projekt a [Semantic Versioning](https://semver.org/) szabályait követi (`MAJOR.MINOR.PATCH`).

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
