# Origen de las fotos y «Origen y colaboración»

**Amplía:** [escaneo y subidas](scanner.md), [escanear con el móvil](mobile-scan.md), [galería](screens.md) y [Administración](admin-home-redesign.md).
**Código:** `catalog/services/photo_origin.py` (el origen y los filtros), `catalog/services/gallery.py` (`origin_filter`), `catalog/services/admin_stats.py` y `catalog/stats_views.py` (la página).

## 1. Origen de una foto (sin datos nuevos)

La aplicación ya guarda cómo entró cada foto. `photo_origin.origin(photo)` y la anotación `photo_origin.with_origin(queryset)` devuelven uno de estos:

| Origen | Texto (es / en) | Regla |
|---|---|---|
| `scan` | «Escaneadas» / «Scanned» | el escaneo no tiene `Upload` (carpeta del escáner) o su subida es `kind = scan` |
| `mobile` | «Con el móvil» / «With the phone» | la subida es `mobile_single` o `mobile_page`, o `Scan.source = "mobile"` |
| `single` | «Subidas a mano» / «Uploaded by hand» | la subida es `kind = single` |

- **Quién la subió:** `Scan.uploaded_by`; vacío es «Carpeta del escáner».
- Las **fotos añadidas a mano** a un escaneo (`PhotoAddition`) son fotos de ese escaneo: toman su origen.
- **Rendimiento:** `Case/When` sobre `Scan.source` y el `kind` de la **primera** subida del escaneo (`Subquery` ordenada por `created_at`, `[:1]`), sin ninguna consulta por foto.
- Iconos y colores: `document_scanner` `--origin-scan` (#adc6ff), `mobile` `--origin-mobile` (#ffb77c), `upload` `--origin-single` (#d0bcff); en el tema claro, tonos más oscuros de los mismos para que se lean sobre fondo claro.

### Filtros de la galería

Ver [galería](screens.md) («Origen y «Subidas por»»): `?origin=` (repetible) y `?uploader=<id>|scanner`, en `gallery_queryset`, con contadores por origen calculados con el resto de filtros, chips quitables y la marca de origen en las miniaturas mientras hay un filtro de origen.

## 3. Administración → «Origen y colaboración»

`admin/stats/` (`admin_stats`), solo administradores. Enlazada desde la portada de Administración, en el bloque «Sistema», junto a «Uso de funcionalidades»: «Cuántas fotos entran por cada vía y quién colabora».

**Periodo:** «30 días · Este año · Todo» (`?period=30d|year|all`, por defecto `all`).
- Se aplica a las **subidas** (`Scan.processed_at`) y a la **colaboración** (fechas de votos, propuestas, historias, anécdotas, respuestas y puntos).
- Los totales actuales («Fotos en total», catalogadas) no dependen del periodo.

### 3.1 Origen de las fotos

- Tarjetas: «Fotos en total» con «+N esta semana» y una por origen (fotos del periodo, porcentaje y subtítulo: «de N escaneos», «sueltas y páginas de álbum», «ficheros de foto suelta»); el número lleva a la galería con ese origen.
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
