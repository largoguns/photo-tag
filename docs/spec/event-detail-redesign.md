# Rediseño del detalle de evento

> Especificación de funcionalidad. Cambia la pantalla de un evento (`/events/<tipo>/?d=…`, `templates/catalog/event_detail.html`) de [Eventos](events.md): una **portada** con las mejores fotos, **una sola barra de acciones** con «Crear vídeo» y, para los administradores, **«Administrar ▾»**, y las tarjetas de vídeo compartidas con la ficha de persona y el detalle de tipo de evento ([vídeos](videos.md)). Prototipo aceptado en el lienzo «PhotoTag · Detalle de evento», con los tableros de móvil (390 px) y de escritorio (1440 px). Cumple los requisitos de responsive de [ui.md](ui.md).

**Afecta a:**

- `templates/catalog/event_detail.html`, con las piezas reutilizables `templates/catalog/_detail_hero.html` y `templates/catalog/_detail_actions.html`;
- `templates/videos/_video_cards.html`;
- `catalog/event_views.py` y `catalog/services/covers.py`;
- `static/css/app.css` y `static/js/app.js`.

## Problema

La pantalla se ha ido llenando de botones sin un patrón:

- «Cambiar nombre» va colgado de la línea de datos.
- «Crear vídeo» está en la cabecera de la sección Vídeos.
- «Colorear N monocromas» y «Restaurar N fotos» van en la cabecera de Fotos y, en móvil, se parten en dos líneas.
- Una sección Vídeos vacía ocupa media pantalla con un texto explicativo.

## El patrón nuevo

De arriba abajo:

1. **Portada**: un mosaico con las mejores fotos del evento.
2. **Encabezado**: título, años y número de fotos.
3. **Chips de datos**: el tipo de evento y las personas.
4. **Una única barra de acciones**: la acción principal, más **«Administrar ▾»** para los administradores.
5. **Vídeos**, solo si hay alguno.
6. **Fotos**.

Los componentes nuevos se hacen **reutilizables** (`_detail_*.html` y clases `detail-*`), para que después la ficha de persona y el detalle de tipo de evento sigan el mismo patrón. Ese cambio queda **fuera de este documento**, salvo lo que comparten por `_video_cards.html` (apartado 5).

---

## 1. Portada (`templates/catalog/_detail_hero.html`)

### Fotos de la portada

`catalog/services/covers.py`, función `cover_photos(photos, limit=4)`:

- Puntúa con `videos.services.photos.score`: nitidez, caras identificadas y resolución.
- Quita duplicados con `without_duplicates`.
- Elige con `pick_varied` para que no salgan cuatro fotos casi iguales.
- Cada foto se muestra con **la misma imagen que su tarjeta en la galería**: la versión que se muestra por defecto (coloreada o restaurada, si existe) y su miniatura grande o vista previa. Siempre servida con sesión, como cualquier imagen.
- Se calcula en la vista. Si el cálculo resulta lento con eventos grandes, se guarda en caché (por evento y por la fecha de la última foto modificada) durante 10 minutos.

### Disposición del mosaico

Clase `detail-cover`, con `data-count` de 0 a 4:

| Fotos | Móvil | Escritorio (≥ 840 px) |
|---|---|---|
| 4 | Como 3: la primera a la izquierda en dos filas y dos más a la derecha | La primera a la izquierda (2fr) en dos filas; a la derecha, dos arriba y una abajo ocupando las dos columnas |
| 3 | La primera a la izquierda en dos filas y dos más a la derecha | Igual que en móvil, con 2fr y 1fr |
| 2 | Dos mitades | Dos mitades |
| 1 | Una sola foto | Una sola foto |
| 0 | Sin mosaico: un bloque tonal (`--md-surface-container-high`) con el icono del tipo de evento en grande | Igual |

- Separación de 3 px en móvil y 4 px en escritorio, con `object-fit: cover`.
- Alto de 232 px en móvil y 300 px en escritorio.
- Esquinas de 24 px en móvil y 28 px en escritorio.
- Las imágenes son decorativas: llevan `alt=""` porque las mismas fotos están en la rejilla. El mosaico no es un enlace.

### Título y datos

- **Móvil (< 840 px)**:
  - el `<h1>` y la línea «1984–2002 · 17 fotos» van **encima de la portada**, abajo a la izquierda, sobre un degradado oscuro: de transparente arriba a `rgb(17 19 24 / .92)` abajo;
  - el `<h1>` va a 26 px, en peso 500 y color blanco, y la línea, a 14 px;
  - el botón de volver es redondo, de 40 px y fondo `rgb(17 19 24 / .6)`, arriba a la izquierda de la portada, con `aria-label` «Volver a Eventos».
- **Escritorio (≥ 840 px)**:
  - encima de la portada va el enlace de texto «← Eventos», en el color primario;
  - el `<h1>` va **debajo** de la portada, a 36 px;
  - la línea «1984–2002 · 17 fotos» se mueve a la fila de chips, en gris (`--muted`), después de los chips.
- Es **un solo `<h1>` en el HTML**: el cambio de sitio se hace con CSS (posición absoluta en móvil, flujo normal en escritorio), nunca duplicando el título.
- **Desaparece `_page_title.html` en esta pantalla.** El resto de pantallas lo siguen usando.

## 2. Chips de datos

`<ul class="chips detail-facts">`, en este orden:

1. **Tipo de evento**: un chip con borde, el icono `event` en color primario y el nombre del tipo, que enlaza a `event_type_detail`.
2. **Personas del evento** (los protagonistas actuales): un chip relleno (`--md-surface-container-high`) con **la cara de la persona** en un círculo de 28 px, la misma miniatura de cara que se usa en la ficha, y su nombre (`shown_name`). Enlaza a `person_detail`. Sin cara disponible, la inicial sobre `--md-primary-container`.
3. En escritorio, el texto en gris «1984–2002 · 17 fotos», como `<span>`, no como chip.

## 3. Barra de acciones (`templates/catalog/_detail_actions.html`)

Una fila con `gap: 8px`, debajo de los chips en móvil y a la derecha del título en escritorio. Allí la fila del título y la de acciones van en un `flex-wrap` con `align-items: flex-end`, de modo que, si no caben, las acciones bajan.

- **Acción principal: «Crear vídeo»**, visible para todos.
  - Botón relleno con el color primario (`button filled`): fondo `--md-primary` y texto `--md-on-primary`, con el icono `movie`. Enlaza a `new_event_video`, como ahora.
  - Alto de 48 px.
  - En móvil ocupa la mitad del ancho si hay «Administrar», y todo el ancho si no lo hay.
- **«Administrar ▾»**, solo para administradores (`is_catalog_admin`).
  - Botón con borde (`button outlined`), con el icono `tune` en color terciario y una flecha hacia abajo. 48 px de alto; en móvil, la otra mitad del ancho.
  - Se hace con `<details class="admin-menu">` y un `<summary>` con aspecto de botón, igual que `.user-menu`, para que funcione sin JavaScript. `aria-haspopup="menu"`.
  - **Contenido**: un `.menu` con un `.menu-item` por acción **disponible**, en este orden:

    | Acción | Cuándo aparece | Línea de ayuda | Icono y colores (fondo / icono) | Qué abre |
    |---|---|---|---|---|
    | **Cambiar nombre** | Hay `rename_types` | «Tipo, nombre y de quién es» | `edit`, en primario (`#173a7a` / `#adc6ff`) | La hoja `sheet-rename` |
    | **Colorear N monocroma(s)** | Hay `colorize_batch.batch_count` | «Las fotos en blanco y negro o sepia» | `palette`, en terciario (`#3e2a73` / `#d0bcff`) | La hoja `sheet-colorize-batch` |
    | **Restaurar N foto(s)** | Hay `restore_batch.batch_count` o `ai_count` | «Arañazos, motas y colores apagados» | `wand_stars`, en ámbar (`#4a2c10` / `#ffb77c`) | La hoja `sheet-restore-batch` |

    - Cada fila tiene 60 px de alto mínimo, un icono de 36 px en un cuadrado redondeado de 10 px con su color, y el título con la línea de ayuda debajo en gris. Los colores se guardan como variables (`--accent-primary-container`…) en vez de valores fijos en las reglas.
    - Los ítems son `<button type="button" class="menu-item" data-open-sheet="…">`.
    - Al pulsar uno, `app.js` **cierra el `<details>`** (quita `open`) antes de abrir la hoja. También se cierra con Escape y al pulsar fuera, con el mismo código que ya cierra `.user-menu`, generalizado a `details.menu-host`.
    - Si un administrador no tuviera ninguna acción disponible, el botón no se muestra. En la práctica, «Cambiar nombre» siempre está.
  - **En escritorio** (≥ 600 px), el menú es un desplegable de 340 px de ancho, alineado a la derecha del botón y 8 px por debajo.
  - **En móvil** (< 600 px), el mismo `.menu` se muestra como **hoja inferior**:
    - `position: fixed`, pegada abajo y a lo ancho, con esquinas superiores de 28 px y el asa;
    - título «Administrar el evento» y un botón de cerrar (que quita `open`);
    - un fondo oscuro (`::before` del `<details>` abierto, a pantalla completa, `rgb(0 0 0 / .55)`) que lo cierra al pulsarlo;
    - las filas suben a 68 px.
    
    Es un estilo nuevo, `.menu.menu-sheet-sm`, reutilizable.
- **Desaparecen**:
  - el botón «Cambiar nombre» de la línea de datos;
  - el botón «Crear vídeo» de la cabecera de Vídeos;
  - los botones «Colorear…» y «Restaurar…» de la cabecera de Fotos.
  
  **Las hojas (`<dialog>`) de cambiar nombre, colorear y restaurar no cambian**: solo cambia desde dónde se abren.

## 4. Vídeos

- La sección **solo aparece si el evento tiene vídeos**. Sin vídeos no hay sección, ni título, ni el texto «Crea un pase de fotos…», que se elimina (la acción ya está arriba).
- Título `<h2>` «Vídeos», con el número en gris: «Vídeos · 2».
- Tarjetas con `_video_cards.html` (apartado 5).

## 5. `_video_cards.html`, compartido

Lo usan también la ficha de persona y el detalle de tipo de evento, así que el cambio se ve en las tres pantallas.

- **Móvil (< 840 px)**: una **fila con desplazamiento horizontal** (`overflow-x: auto`, `scroll-snap-type: x mandatory`, sin barra visible). Tarjetas de 240 px de ancho, con 16 px de margen a los lados de la fila para que la primera quede alineada con el contenido.
- **Escritorio**: rejilla de **4 columnas** con `gap: 16px`.
- **Tarjeta**:
  - miniatura en **16:9** con esquinas de 16 px;
  - un botón de reproducir en el centro: círculo de 48 px en móvil y 52 px en escritorio, con fondo `rgb(17 19 24 / .7)` y un triángulo blanco;
  - la **duración** abajo a la derecha («1:48»), en una etiqueta oscura;
  - debajo, el título (15 px, en peso 500) y una línea gris con el tipo y la fecha: «Pase de fotos · hace 2 días» o «Automático · noviembre».
  - Se mantiene lo que ya muestren hoy las tarjetas (estado «Generando… N %», menú, etc.), solo con la nueva disposición.

## 6. Fotos

- Título `<h2>` «Fotos · 17», sin botones a la derecha.
- Rejilla `.photo-grid`: 2 columnas en móvil, 3 a partir de 600 px y **5** a partir de 1200 px (de ancho del contenedor). Separación de 8 px en móvil y 10 px en escritorio. La regla nueva va en `.detail-photos .photo-grid`, para no tocar las otras pantallas.
- Fotos ordenadas de más reciente a más antigua y agrupadas por año (`catalog/services/event_order.py`); el año puede deducirse del escaneo (≈):
  - una foto sin fecha hereda el año de su escaneo si las demás fotos fechadas de ese escaneo son todas del mismo año; lleva «≈» junto a la etiqueta de estado, con `title` «Año deducido de las otras fotos del mismo escaneo»;
  - grupos de año de más reciente a más antiguo; las fotos solo con década van en «Años 80» tras los años de esa década; las fotos sin fecha, al final en «Sin fecha»;
  - dentro de cada grupo, primero las fechas exactas (más reciente primero) y luego el resto en orden de álbum (`scan.processed_at`, `scan_id`, `index`);
  - con más de un grupo, un subtítulo por grupo («1996 · 2 fotos»); con uno solo, sin subtítulos;
  - las flechas y la tira de la vista de foto siguen el mismo orden (`gallery._event_order`). Los vídeos conservan su orden cronológico (`in_order`).
- Marca **«B/N»**, **solo para administradores**: abajo a la izquierda de las fotos con `color_mode` monocromo (`grayscale`, `sepia` o `tinted`) que **no tienen versión coloreada**. Es la misma etiqueta oscura que la duración de los vídeos. Coincide con lo que contaría «Colorear N monocromas». Para el resto de usuarios, la tarjeta queda como hoy.

## 7. Contenedor

En escritorio, el contenido va en un contenedor de **1200 px de ancho máximo** centrado (`main.container`, si ya lo hace, o `.detail-page`), con 32 px de margen lateral. Separaciones verticales:

| Entre | Móvil | Escritorio |
|---|---|---|
| Portada y título | — | 24 px |
| Bloques (chips, acciones) | 14–16 px | 12–20 px |
| Secciones (Vídeos, Fotos) | 28 px | 40 px |

## 8. Vista (`catalog/event_views.py`)

- Añadir al contexto:
  - `cover_photos` (apartado 1);
  - `admin_actions`: la lista de acciones disponibles, cada una con su clave, título, ayuda, icono, colores e id de la hoja. Se construye en la vista para que la plantilla solo recorra la lista;
  - las caras de los protagonistas para los chips;
  - `mono_ids`: el conjunto de fotos «B/N», solo para administradores.
- No cambian los permisos ni las rutas.

## 9. Textos

Textos nuevos en español, con su traducción al inglés en el `.po`:

| Español | Inglés |
|---|---|
| Administrar | Manage |
| Administrar el evento | Manage the event |
| Tipo, nombre y de quién es | Type, name and whose it is |
| Las fotos en blanco y negro o sepia | The black-and-white or sepia photos |
| Arañazos, motas y colores apagados | Scratches, specks and faded colours |
| B/N | B&W |
| Volver a Eventos | (ya existe) |

Se elimina «Crea un pase de fotos con un movimiento suave que termina sobre las personas.» de esta pantalla. Si no se usa en otra, se quita también del `.po`.

## 10. Pruebas

- **Usuario normal**: ve la portada, los chips y «Crear vídeo» (a todo el ancho en móvil). **No** ve «Administrar», ni las marcas «B/N», ni ningún botón de lote.
- **Administrador**: ve «Administrar» con sus tres acciones cuando aplican:
  - sin fotos monocromas, no aparece «Colorear»;
  - sin nada que restaurar, no aparece «Restaurar»;
  - cada ítem lleva el `data-open-sheet` de su hoja, y las hojas siguen en la página.
- **Sin vídeos**: no hay sección Vídeos ni texto explicativo. **Con vídeos**: «Vídeos · N» y las tarjetas.
- **Portada**:
  - con 0, 1, 2, 3 y más de 4 fotos, se usa el `data-count` correcto y como mucho 4 imágenes;
  - no hay duplicados casi idénticos;
  - si existe versión coloreada, se usa esa imagen;
  - todas las URL son las protegidas por sesión.
- **Un solo `<h1>`** en la página.
- **`_video_cards.html`**: la ficha de persona y el detalle de tipo de evento siguen mostrando sus vídeos con la nueva tarjeta.
- **`app.js`**: abrir un ítem del menú cierra el `<details>` y abre su hoja; Escape y pulsar fuera cierran el menú.
- **Visual** a 390 px y a 1440 px, comparando con el prototipo:
  - administrador con vídeos y menú cerrado;
  - administrador con el menú abierto (hoja en móvil y desplegable en escritorio);
  - usuario normal sin vídeos;
  - evento sin fotos de portada.

## 11. Notas de implementación

- Los botones usan las clases existentes: «Crear vídeo» es `button primary` (relleno) y «Administrar ▾» es `button` (con borde).
- La fila deslizable de vídeos es el modificador `video-row` de `_video_cards.html` (`{% include … with layout="row" %}`), que usan el detalle de evento, la ficha de persona y el detalle de tipo de evento. La lista de Vídeos y el carrusel de Inicio siguen con su rejilla; la tarjeta nueva (botón de reproducir, una línea gris «tipo · hace …») se ve en todas.
- La portada usa la versión coloreada más reciente si existe, si no la restaurada y si no el original, como la vista de la foto, sin depender de las preferencias de la galería del usuario. No se guarda en caché: el cálculo trabaja sobre las fotos que la vista ya ha cargado.
- La marca «B/N» va abajo a la izquierda; en esas fotos, la etiqueta de estado pasa abajo a la derecha.
- El menú se cierra al pulsar fuera, en su fondo oscuro (el propio `<details>`), en su botón de cerrar (`data-close-menu`) o con Escape, con el mismo código que `.user-menu` (`details.menu-host`).
