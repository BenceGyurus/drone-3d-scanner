# Changelog

A projekt a [Semantic Versioning](https://semver.org/) szabályait követi (`MAJOR.MINOR.PATCH`).

## [1.0.0]

### Hozzáadva
- Teljes OpenDroneMap (ODM) 3D rekonstrukciós pipeline fotókból (JPEG) és videókból (MP4, MOV, AVI) több kameraállás együttes feltöltésével.
- Textúrázott, Y-up koordinátarendszerű GLB 3D modell generálás és interaktív böngészős megjelenítő (`@google/model-viewer`).
- Felülnézeti ortofotó (teljes felbontású GeoTIFF + PNG előnézet) generálás, GPS-koordináták kiolvasása és nagyítható nézet.
- Feldolgozási napló letöltése hibás futásokhoz, valamint kész GLB és TIFF fájlok letöltése.
- Docker Compose alapú telepítés Nginx reverse proxyval és automatikus GHCR CI/CD image-kiadással (`v*.*.*` tagekre).
