# Drone 3D Scanner

Drónfotókból és videókból teljes, textúrázott 3D modell és felülnézeti ortofotó készíthető. Egy szkenneléshez több kameraállás felvételeit is fel lehet tölteni. A böngészőben forgatható és nagyítható a 3D modell, a felülnézet külön megnyitható. A textúrákat tartalmazó GLB és a teljes felbontású TIFF letölthető.

## Indítás

Docker Engine és Docker Compose szükséges. A repó gyökerében futtasd:

```bash
docker compose up --build -d
```

A felület a [http://localhost](http://localhost) címen nyílik meg. A szerver az első szkenneléskor letölti a rögzített OpenDroneMap-képet, ami egy ideig eltarthat. A szkennelések és a kimenetek a `backend/data` könyvtárba kerülnek. Ha a 80-as vagy a 8000-es port foglalt, az indítás előtt állítsd be a `SCANNER_PORT` vagy `SCANNER_API_PORT` változót.

## Felvétel

- **Udvar.** A lefelé néző kamerával készíts egymást átfedő sávokat, majd külön ferde sorozatot a fa és az épületek körül. Ha a lomb alatti talaj is fontos, fotózd meg oldalról vagy a lomb alól, ahol rálátsz. Az ortofotón a lombkorona takarja a talajt, a láthatóvá tett részeket a forgatható 3D modellen lehet ellenőrizni.
- **Tető.** Menj körbe több szögből. Készíts felső képeket is, és ügyelj rá, hogy a tetősíkok, az eresz és az épület sarkai több felvételen közösen látszódjanak.
- **Részletesség.** Használd az eredeti, éles JPEG-eket. A szomszédos felvételek nagyjából 75–80%-a fedje egymást. Egy szkenneléshez lehetőleg azonos kamerát és zoomállást használj. Videónál az FFmpeg rövid klipeknél legfeljebb másodpercenként két képkockát vesz ki, hosszabb videóknál pedig automatikusan nagyjából `VIDEO_MAX_FRAMES` (alapértelmezésben `120`) egyenletesen elosztott képkockára ritkít az eredeti képméreten.
- **Helymeghatározás.** A JPEG-ek GPS-adatai megmaradnak. Videóképkockákból helyi felülnézet készülhet, amelynek nincs hiteles földrajzi pozíciója vagy méretaránya.

## Feldolgozás

A várakozó szkennelések egymás után futnak. Alapértelmezésben az ODM sűrű, `high` minőségű pontfelhőt és legfeljebb 300 000 csúcsból álló hálót céloz. A felülnézetet a 3D hálóból rendereli, GPS-es felvételeknél 2 cm/pixel célfelbontással, ha a forrás ezt támogatja. Ha GPS nélkül túl kicsi kép adódik a rekonstrukció helyi méretarányából, a felülnézet hosszabbik oldalán nagyjából 2048 pixelt céloz. Az előnézeti PNG hosszabbik oldala legfeljebb 4096 pixel. A letölthető TIFF a renderelt felülnézet teljes felbontását őrzi meg.

Ha egy nagy szkennelés elfogyasztja a rendelkezésre álló memóriát, új indítás előtt állítható az `ODM_POINT_CLOUD_QUALITY` (például `medium`) és az `ODM_MAX_CONCURRENCY` (alapérték `2`). A hibás ODM-futás naplója letölthető a szkennelés sorából. A sikeres szkennelés ideiglenes fájljai törlődnek. Sikertelen szkennelésnél az eredeti feltöltés és az ideiglenes fájlok a könyvtárból való törlésig megmaradnak.

A régi OBJ-fájlok továbbra is letölthetők. Az új GLB-t és a böngészős felülnézetet a felvételek újbóli feldolgozása állítja elő.

## Fejlesztés

A backendhez Python 3.11, Docker-hozzáférés, FFmpeg és a GDAL parancssori eszközei szükségesek.

```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=. pytest
uvicorn main:app
```

A frontendhez Node.js 22 szükséges. A Vite a `/api` kéréseket automatikusan a helyi 8000-es portra továbbítja.

```bash
cd frontend
npm ci
npm test
npm run dev
```
