# Origen de las fotos y «Origen y colaboración»

**Amplía:** [escaneo y subidas](scanner.md), [escanear con el móvil](mobile-scan.md), [galería](screens.md) y [Administración](admin-home-redesign.md).
**Código:** `catalog/services/photo_origin.py` (el origen y los filtros), `catalog/services/gallery.py` (`origin_filter`), `catalog/services/admin_stats.py` y `catalog/stats_views.py` (la página).

## 1. Origen de una foto

Cada escaneo guarda cómo entró en **`Scan.origin`** (`scan | mobile | single`, con índice) y el porqué en `Scan.origin_reason`. Se fija **al procesarlo** (`pipeline._process`, con `photo_origin.detect`) a partir de su fichero original, antes de volver a codificarlo, con estas reglas en orden (fix-photo-origin-detection.md):

1. `Scan.source = "mobile"` o la subida es `mobile_single` / `mobile_page` → **`mobile`** (`"mobile"`);
2. un escaneo de la **carpeta del escáner** (sin `Upload`) → **`scan`** (`"scanner"`);
3. una subida web cuyo original tiene **EXIF de cámara** (`Make` o `Model`: cámara, móvil, dron; o `DateTimeOriginal`) → **`single`**, la subiera con el tipo que fuera (`"exif:DJI FC3582"`, o `"exif:date"` si solo tiene la fecha);
4. una subida web con `kind = single` → **`single`** (`"kind:single"`);
   - **4b.** una subida web `kind = scan` sin EXIF de cámara, con el **lado largo por debajo de 2000 px** y una proporción que **no es la exacta de un A4** (1,414 ± 0,03) → **`single`** (`"size:1200x1600"`): un archivo digital recomprimido (WhatsApp, un navegador…). Un A4 escaneado a 150 ppp (1240 × 1754) es pequeño pero exactamente A4, y sigue siendo `scan`;
5. lo demás (subida `kind = scan` sin EXIF de cámara: un escaneo hecho fuera) → **`scan`** (`"kind:scan"`).

| Origen | Texto (es / en) |
|---|---|
| `scan` | «Escaneadas» / «Scanned» |
| `mobile` | «Con el móvil» / «With the phone» |
| `single` | «Subidas a mano» / «Uploaded by hand» |

- El EXIF se lee con Pillow (`getexif()`, IFD `0x8769` para `DateTimeOriginal`), solo en JPEG, MPO y TIFF, donde va en la cabecera: en un PNG Pillow descomprime la imagen entera para buscarlo, y las cámaras no guardan PNG. `photo_origin_backfill` escribe una línea de progreso cada 50 escaneos. **Solo se guardan `origin` y `origin_reason`**: ni GPS ni ningún otro campo del EXIF. Un original que no se puede leer **no** cuenta como «sin EXIF»: se anota en el log (`origin_exif_unreadable`) y el escaneo se queda como estaba.
- **Corrección a mano:** en el panel «Escaneo de origen» de la foto (administradores, en «Editar»), «Origen: [Escaneada · Con el móvil · Subida a mano] Cambiar» (`admin_scan_origin`, POST). Guarda el origen con `origin_reason = "manual"` y queda en la auditoría (`scan.origin`). **Ni el backfill ni reprocesar** sobrescriben un origen manual; reprocesar recalcula los demás.
- **Escaneos anteriores:** las migraciones `0074` y `0075` aplican a todos las reglas 1, 2, 4, 4b y 5 con el tamaño guardado (`Scan.width`, `Scan.height`), **sin leer ningún original**: en el NAS están en el archivo de Drive y leerlos desde `web` al arrancar retrasaba minutos su healthcheck, y el `worker` se quedaba sin arrancar. La regla 3 (EXIF de cámara) la aplica `python manage.py photo_origin_backfill [--dry-run]` en el `worker` (primero con `--dry-run`), que informa de cuántos cambian, cuántos pasan de `scan` a `single`, los 10 modelos de cámara más frecuentes y los originales que no se pudieron leer.
- **Quién la subió:** `Scan.uploaded_by`; vacío es «Carpeta del escáner».
- Las **fotos añadidas a mano** a un escaneo (`PhotoAddition`) son fotos de ese escaneo: toman su origen.
- **Rendimiento:** `photo_origin.with_origin(queryset)` es un `annotate(origin=F("scan__origin"))`, sin ninguna consulta por foto; `photo_origin.origin(photo)` lee `photo.scan.origin`.
- Ayuda del filtro «Origen» de la galería: «Escaneadas: fotos en papel escaneadas. Con el móvil: fotos en papel fotografiadas con el móvil desde la app. Subidas a mano: archivos digitales (cámara, móvil, dron…) o fotos sueltas.»
- Iconos y colores: `document_scanner` `--origin-scan` (#adc6ff), `mobile` `--origin-mobile` (#ffb77c), `upload` `--origin-single` (#d0bcff); en el tema claro, tonos más oscuros de los mismos para que se lean sobre fondo claro.

### Filtros de la galería

Ver [galería](screens.md) («Origen y «Subidas por»»): `?origin=` (repetible) y `?uploader=<id>|scanner`, en `gallery_queryset`, con contadores por origen calculados con el resto de filtros, chips quitables y la marca de origen en las miniaturas mientras hay un filtro de origen.

## 3. Administración → «Origen y colaboración»

`admin/stats/` (`admin_stats`), solo administradores. Enlazada desde la portada de Administración, en el bloque «Sistema», junto a «Uso de funcionalidades»: «Cuántas fotos entran por cada vía y quién colabora».

**Periodo:** «30 días · Este año · Todo» (`?period=30d|year|all`, por defecto `all`).
- Se aplica a las **subidas** (`Scan.processed_at`) y a la **colaboración** (fechas de votos, propuestas, historias, anécdotas, respuestas y puntos).
- Los totales actuales («Fotos en total», catalogadas) no dependen del periodo.

### 3.1 Origen de las fotos

- Tarjetas: «Fotos en total» con «+N esta semana» y una por origen (fotos del periodo, porcentaje y subtítulo: «de N escaneos», «sueltas y páginas de álbum», «archivos digitales y fotos sueltas»); el número lleva a la galería con ese origen.
- Barra repartida con `role="img"` y un `aria-label` con los porcentajes («Reparto: 81 % escaneadas, …»).
- Las fotos descartadas no cuentan, como en la galería (`Photo.objects.visible()`).

### 3.2 Subidas por usuario

| Columna | Origen |
|---|---|
| Usuario (avatar y nombre) | `Scan.uploaded_by` |
| Escaneadas, Móvil, A mano | fotos de cada origen subidas por ese usuario en el periodo |
| Total | la suma |
| Última | el `processed_at` más reciente, relativo («hoy», «ayer», «hace 3 d», «hace 2 sem», «hace 1 mes») |

Fila «Carpeta del escáner» para los escaneos sin usuario, `tfoot` con los totales y orden por total descendente. **Cada número enlaza** a la galería con `origin` y `uploader`.

### 3.3 Colaboración (resumen)

- **«Catalogadas»:** % y «N de M», con la regla de Inicio (fotos visibles en estado catalogada);
- **«Propuestas abiertas»;**
- **«Activos este mes»:** usuarios activos con alguna actividad (voto, propuesta, historia, anécdota o respuesta) en el mes en curso, de los usuarios activos.

### 3.4 Colaboración por usuario

| Columna | Definición |
|---|---|
| Caras identificadas | propuestas de identidad del usuario **aceptadas**, creadas en el periodo |
| Propuestas | propuestas creadas, de cualquier tipo |
| Votos | votos emitidos |
| Acierto | % de sus votos en propuestas **cerradas** que coincidieron con la decisión (a favor y aceptada, o en contra y rechazada). Por debajo del 80 %, en ámbar; con menos de 10 votos cerrados, «—». **No es** el acierto de `progress()`, que mide propuestas |
| Historias | `PhotoStory` del usuario |
| Anécdotas | anécdotas publicadas |
| Preguntas respondidas | `Answer` |
| Puntos | la suma de `ScoreEvent` del periodo |
| Última actividad | la fecha más reciente de todo lo anterior |

- **Orden en el servidor**: tocar una cabecera ordena (`?sort=points&dir=desc`), con `aria-sort` en la cabecera; por defecto, puntos descendente. Tocar la columna actual invierte el orden.
- El **nombre** enlaza a su página de [uso de funcionalidades](feature-usage.md) (`usage_user`).
- Solo usuarios activos; los que no tienen nada en el periodo van al final, atenuados.
- Nota al pie: «Acierto = votos que coincidieron con la decisión final.», con la definición.

### 3.5 Móvil (< 840 px)

Las mismas consultas, dos formas en la plantilla y una visible con CSS:
- Origen: «Fotos en total» a lo ancho, las tres tarjetas compactas y la barra.
- «Subidas por usuario»: una tarjeta por usuario con su barra repartida pequeña y la línea de detalle.
- «Colaboración por usuario»: una tarjeta por usuario con puntos, caras, votos, acierto e historias, y una línea con la fecha, las propuestas y las anécdotas; un selector pequeño ordena por puntos, votos o caras.

### 3.6 Rendimiento

- Todo con agregados (`Count`, `Sum`, `Max` con `filter=Q(...)`), una consulta por bloque o tipo de actividad, nunca una por usuario.
- **Caché** de 5 minutos por periodo en la caché del proceso (solo cifras: los textos se ponen al mostrar, en el idioma de quien mira). «Actualizado hace N min · Recalcular»: recalcular pide confirmación («puede tardar unos segundos») y vuelve a contar.
