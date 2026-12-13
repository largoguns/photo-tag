# Diseño de escritorio

**Prototipo aceptado:** Design «PhotoTag · Escritorio» (https://claude.ai/artifact/UNqCkqjevyW3QDHNgpkQaQ). Tiene 9 tableros a 1440×960: Inicio, Galería, Foto, Ficha de persona, Árbol, Quiz, Revisión de escaneos, Herramienta en panel lateral y Diálogo ancho por pasos.
**Ya diseñados antes, sin cambios:** inicio de Administración (`admin-home-redesign.md`) y detalle de evento (`event-detail-redesign.md`). Solo se adaptan al marco nuevo (menú lateral y barra superior).

## Principios

1. **El móvil no cambia.** Todo lo de este documento va detrás de reglas por ancho. Por debajo de **840 px**, la app se ve y funciona exactamente como hoy.
2. **Una plantilla, dos disposiciones.** No se duplican plantillas ni vistas: el mismo HTML se coloca distinto según el ancho, con CSS (grid y `@media`, o `@container` donde ya se use). Solo se añaden elementos nuevos cuando el escritorio necesita algo que el móvil no tiene, como el buscador o las pestañas del panel de la foto, y quedan ocultos en móvil.
3. **Aprovechar el ancho para tener a la vista a la vez** lo que en móvil va en hojas que se abren: filtros, paneles e información.
4. **Las fotos recortadas para llenar una caja usan el punto focal de sus caras.** Donde una foto entera se muestra con `object-fit: cover` en una caja de otra forma (recuerdo, portada de eventos, tarjetas de eventos y temas, décadas, «Tu siguiente paso», tarjetas de foto), `object-position` es el punto focal (`catalog/services/focal.py`, filtro `{{ photo|focal:user }}` o `focal.annotate` para listas): el centro de la caja de las caras visibles (sin falsos positivos, ignoradas ni vetadas; las identificadas primero), subido un cuarto de su alto; si esa caja ocupa más del 60 % del ancho o el alto, la cara más grande; sin caras, `50% 40%`; limitado a 5–95 %. Las tiras de fotos (`justified`) no recortan y no lo usan. Una portada de una sola foto vertical en una caja ancha (≥ 840 px) se muestra entera sobre una copia desenfocada.

## Anchos

| Ancho | Nombre | Qué hay |
|---|---|---|
| < 840 px | móvil | Como hoy: barra de navegación abajo, hojas inferiores y menú del avatar |
| 840–1199 px | intermedio | Raíl de iconos, como hoy. **Diálogos nuevos** (apartado 1.3). Las pantallas siguen como hoy, salvo los diálogos |
| ≥ 1200 px | escritorio | **Todo** lo de este documento |

Se definen una vez en `app.css` como comentario de referencia, y se usan siempre las mismas cifras (`840px` y `1200px`). Las reglas de escritorio van agrupadas en un bloque al final de `app.css`, con un comentario por pantalla, para que sea fácil revisarlas.

## Cómo se entrega

En **4 fases, cada una un PR**, en este orden. Cada fase se puede desplegar sola sin romper nada.

1. **Fase 1 · Marco**: menú lateral, barra superior con buscador y los tres tamaños de diálogo.
2. **Fase 2 · Galería y foto.**
3. **Fase 3 · Inicio, ficha de persona y árbol.**
4. **Fase 4 · Quiz y revisión de escaneos.**

**Todas las fases** comparten las comprobaciones de **«Comprobaciones de cada fase»**, al final.

---

## Fase 1 · Marco

### 1.1 Menú lateral (≥ 1200 px)

- El `nav.nav-bar` de `base.html` pasa a ser un **menú lateral fijo de 248 px**, con nombres (`--drawer-w: 248px`). Entre 840 y 1199 px sigue siendo el raíl de iconos de 88 px, y por debajo, la barra inferior.
- **Contenido**, de arriba abajo:
  1. el logotipo y «PhotoTag», que enlaza a Inicio;
  2. **Inicio, Galería, Personas, Árbol y Mapa**, los mismos enlaces de hoy;
  3. un separador con el título **«Para ti»**: **Juegos** (`quiz_home`), **Preguntas** (`questions`, con su contador en un distintivo) y **Novedades** (`whats_new`, con un punto si hay sin ver);
  4. un separador con el título **«Administración»**, solo para administradores: **Escanear** (si `nav_scanner`) y **Administración** (con el número de avisos de «Requiere atención», si hay);
  5. **abajo del todo, la tarjeta del usuario**: avatar con su anillo de nivel, nombre y «Nivel 12 · Marrón ★». Abre el **mismo menú del avatar** de hoy, que conserva lo demás (cuenta, idioma, salir…).
- Elemento activo: fondo `--md-secondary-container` y texto `--md-on-secondary-container`, con forma de píldora de 44 px de alto. Los demás, en `--md-on-surface-variant`, con un fondo suave al pasar el ratón. Se marca la sección de cada pantalla, también en las que cuelgan de ella: Galería en sus pestañas Fotos, Eventos y Anécdotas, en la foto y en el recorte; Escanear en la cola de revisión; Administración en sus pantallas.
- Los enlaces de «Para ti» y «Administración» **se añaden al `<nav>`** con una clase `nav-extra`, oculta por debajo de 1200 px. En móvil e intermedio siguen en el menú del avatar, como hoy.
- `body.has-nav` cambia el `padding-left` a `var(--drawer-w)` a partir de 1200 px.
- **Todas las pantallas con el mismo menú**: también la foto y la revisión de escaneos muestran el menú lateral de 248 px; ninguna lo pliega al raíl de iconos, que se veía como el menú antiguo. El bloque `{% block nav_compact %}` de `base.html` sigue existiendo, pero ninguna pantalla lo usa.

### 1.2 Barra superior y buscador (≥ 1200 px)

- La `top-app-bar` deja el logotipo (que pasa al menú) y muestra el **título de la pantalla**. Hoy está en `_page_title.html`: se pinta una sola vez, y en escritorio se mueve a la barra con CSS (posición en el grid de la cabecera, sin duplicar el `<h1>`). Las pantallas que no lo usan quedan con la barra vacía a la izquierda.
- A la derecha:
  - el **buscador global**, un campo redondeado de 420 px con el texto «Buscar personas, eventos o lugares» y la pista `Ctrl K`;
  - **«Subir fotos»**, botón relleno, si el usuario puede subir. Lleva al mismo destino que el botón flotante de hoy, que en escritorio se oculta.
- **Buscador**:
  - Ruta nueva `GET /search/?q=…` (con sesión) que devuelve con HTMX un desplegable con hasta 5 resultados de cada tipo:
    - **personas**: nombre visible y apodos, sin tildes ni mayúsculas, con su cara;
    - **eventos**: tipo y descripción, con el número de fotos;
    - **lugares**: nombre.
  - Respeta los vetos de quien busca.
  - Se pide a partir de 2 letras, con 250 ms de espera desde la última tecla.
  - `Ctrl K` (o `⌘K`) lleva el foco al campo. Con las flechas se recorren los resultados y con Intro se abre el elegido.
  - Por cada tipo hay un enlace «Ver todo en la galería», que abre la galería con ese filtro.
  - **En móvil no aparece** en esta fase. Si después se quiere, irá en la barra superior como icono.

### 1.3 Tres tamaños de diálogo (≥ 840 px)

Hoy todas las hojas (`.sheet`) se convierten en una caja centrada de **24rem**. Se sustituye por tres variantes, que se eligen con una clase en el `<dialog>`. **En móvil todas siguen siendo hojas inferiores, como hoy.**

| Clase | Uso | ≥ 840 px |
|---|---|---|
| `sheet` + `sheet-side` | **Herramientas que trabajan sobre lo que hay detrás** (foto, persona…), para seguir viéndolo | Panel **a la derecha**, de 440 px y a toda la altura, con la cabecera arriba, el contenido que se desplaza y una barra de acciones fija abajo. **Sin fondo oscuro** (`::backdrop` transparente), para que lo de detrás se vea igual. Se cierra con Escape o con la X. |
| `sheet` + `sheet-wide` | **Procesos largos o por pasos** | Diálogo centrado de **920 × 620 px** como máximo (`min(920px, 100vw - 4rem)` y `min(620px, 100dvh - 4rem)`). Si tiene pasos, van **en una columna a la izquierda** (250 px). El contenido va en dos columnas cuando tiene dos grupos. Fondo oscuro. |
| `sheet` sin modificador, y `modal` | **Elecciones cortas y confirmaciones** | Como hoy, pero de **28rem**, en lugar de 24 |

- Para `sheet-side`, aunque el `<dialog>` se abra con `showModal()`, lo de detrás no se oscurece. Si una herramienta necesita interactuar con lo de detrás (por ejemplo, arrastrar en la foto), se abre con `show()` (no modal) y se coloca igual. `app.js` gestiona el foco y Escape en los dos casos.
- **Asignación de cada diálogo existente**. El agente revisa los 24 `<dialog>` y deja la lista en la documentación.

  | Variante | Diálogos |
  |---|---|
  | `sheet-side` | Restaurar (`_restore_sheet`), Colorear (`_colorize_sheet`), Modo de color (`_color_mode_sheet`), Ojos (`eyes/_sheet`), Historia de voz (`_story_sheet`), Música del vídeo (`videos/_music_sheet`), Evento (`_event_sheet`) y Persona (`_person_sheet`, `_person_sheets`) |
  | `sheet-wide` | Nueva anécdota (`anecdotes/_sheet`), con sus tres pasos en la columna izquierda como en el prototipo; Novedades (`_whats_new_dialog`); Filtros de la galería solo entre 840 y 1199 px (en escritorio pasan a ser un panel fijo, en la fase 2) |
  | Sin cambios | Confirmación (`confirm-dialog`), celebraciones (ya son a pantalla completa) y el reproductor de vídeo (ya va a pantalla completa) |
  | Menú junto a su botón desde 840 px, hoja inferior en móvil | «¿Qué versión…?» de la foto (`_photo_version_sheet`) y «Mejorar ▾» (`_photo_improve_menu`) |
  
  **Ningún `<dialog>` va dentro de un panel de pestaña (`role="tabpanel"`) ni de un `<details>`**: oculto con su pestaña o panel, no se puede abrir. Cada diálogo se incluye una sola vez, fuera (en la foto, `_photo_dialogs.html`), y un botón cuyo diálogo no está en la página no hace nada (aviso en la consola). Un test lo comprueba en la foto.

  **Si un diálogo no encaja claramente**, el agente decide con esta regla: si el usuario necesita ver lo de detrás, `sheet-side`; si tiene más de un paso o más de 6 campos, `sheet-wide`; si no, el normal.
- **Nueva anécdota** con `sheet-wide`, como en el tablero «Diálogo ancho por pasos»:
  - a la izquierda, el título, los tres pasos (hecho con ✓, actual resaltado y siguiente con borde) y, abajo, un resumen de la grabación;
  - a la derecha, el paso actual. En «¿Quiénes son?», **Protagonistas** y **También salen** van en dos columnas, con las dudas debajo de la segunda;
  - abajo, «Atrás» y «Siguiente».

---

## Fase 2 · Galería y foto

### 2.1 Galería (≥ 1200 px)

Tablero «Galería».

- **Cabecera**: el título, las pestañas **Fotos | Eventos | Anécdotas** (el mismo `_gallery_tabs.html`, en la barra superior), el buscador y «Subir fotos».
- **Filtros como panel fijo a la izquierda** (272 px), **siempre visible**:
  - es el mismo contenido de `_filter_sheet.html`, pintado una vez y colocado por CSS: en escritorio, como columna del grid; en móvil e intermedio, dentro de la hoja de siempre. Si la estructura actual no lo permite, se extrae a `_filters.html` y lo incluyen los dos sitios;
  - orden: **Personas** (chips con cara y un campo «Añadir persona»), **Década** (rejilla de 4 columnas con botones), **Evento** (casillas con su número de fotos), **Más** (Con historias, Antes y ahora, Coloreadas, Sin catalogar y el resto de filtros de hoy), y «Limpiar» en la cabecera;
  - **los cambios se aplican al momento** (HTMX), sin botón «Aplicar»;
  - **la barra de chips** de filtros activos de hoy (`.filter-bar`) se oculta en escritorio, porque el panel ya lo muestra todo.
- **Contenido**:
  - una línea con el resumen («238 fotos · Yolanda y Mamá · años 80 y 90»), un **control de tamaño de miniatura** (5 pasos, guardado en `localStorage` con `try/catch`) y «Seleccionar»;
  - las fotos **en filas que respetan la proporción**: cada miniatura con `flex-grow` igual a su ancho relativo y altura fija según el tamaño elegido (120–240 px);
  - la regla de años de la derecha (`.year-rail`), como hoy.
- **Eventos** y **Anécdotas**: el panel izquierdo muestra solo los filtros que tienen sentido en cada pestaña (por ejemplo, ni década ni color en Anécdotas), y las tarjetas se reparten en 4 columnas.

### 2.2 Foto (≥ 1200 px)

Tablero «Foto». Menú lateral completo, como el resto.

- **Zona central**, con fondo `#0c0d10` (más oscuro que la superficie), dividida en:
  - **arriba**: la cabecera «← Galería», el selector «Ver | Editar», «Foto 37 de 238», el estado y quién sale; debajo, **la barra de herramientas por grupos** (Catalogar · Encuadre · Mejorar ▾ · Salida, y Borrar a la derecha), la misma que en móvil va sobre la foto ([pantallas](screens.md), «Edición»);
  - **en el centro**: la foto, lo más grande posible sin recortar. Las flechas de anterior y siguiente, a los lados y siempre visibles;
  - **abajo, una tira de 11 miniaturas** de las fotos cercanas en el mismo orden de navegación (`neighbours`, ampliado para devolver 5 antes y 5 después). La actual va más grande y con borde, y al pulsar otra se va a ella **sin salir de la edición**; empieza con la nota «Sigues editando al cambiar de foto».
- **Avisos como iconos de la barra** (en «Editar»): los avisos de la foto ya no son franjas a lo ancho sobre ella, sino botones de solo icono en un grupo propio de la barra de herramientas (justo después de «Mejorar ▾» en el móvil), con su texto corto como nombre y tooltip. Cada uno abre un panel (popover bajo el icono desde 840 px, hoja inferior en el móvil; parcial `catalog/_photo_chip.html`, el mismo popover que «Mejorar ▾»), que va fuera de la barra porque esta queda `inert` mientras se aplica un trabajo. Primero los ámbar (fondo ámbar: piden algo) y luego los neutros.

  | Icono | Tono | Panel |
  |---|---|---|
  | `rounded_corner` «Esquinas …» (administradores) | ámbar o neutro, según el estado | ver [esquinas redondeadas](rounded-corners.md), 4 |
  | `crop` «Cubre la foto N» (administradores) | ámbar | el texto completo, «Ir a la foto N» y «Cerrar el aviso» |
  | `content_copy` «Posible duplicado» | ámbar | el texto con el enlace a la foto original |

  El mensaje del trabajo en curso («Aplicando el recorte…», con la foto bloqueada) y los mensajes flash siguen como estaban.
- **Panel derecho de 420 px con pestañas**, en lugar de la columna larga de paneles desplegables (`.photo-panels`):

  | Pestaña | Contenido |
  |---|---|
  | **Información** | Caras y personas (`face-panel`), evento (`event-panel`), fecha (`date-panel`) y lugar (`location-panel`), con evento, fecha y lugar en un **resumen arriba** (como en el prototipo) que se despliega para editar. Las sugerencias de la IA, como tarjeta destacada |
  | **Versiones** | Original, restaurada, coloreada y externas, con sus acciones (descargar está en la barra) |
  | **Historias** | `stories-panel` y antes y ahora (`now-panel`) |
  | **Actividad** | Escaneo (`scan-panel`) y lo que se ha votado o cambiado en la foto |

  - Las pestañas son un `role="tablist"` con los paneles **ya en el HTML**: los mismos `<details>` de hoy, agrupados en cuatro `<section role="tabpanel">`.
  - En escritorio, cada `<details>` se muestra abierto y sin resumen desplegable, salvo los que ya tienen sentido plegados. En móvil, las pestañas se ocultan y todo queda como la columna de hoy.
  - La pestaña activa se recuerda por sesión de navegador (`sessionStorage`), para no volver a Información en cada foto.
- **Herramientas** (Restaurar, Colorear, Ojos, Historia): se abren como `sheet-side` (fase 1) y **sustituyen al panel de pestañas mientras están abiertas**, con la foto siempre visible. En Restaurar y Colorear, la zona central muestra **original y vista previa lado a lado** mientras se elige, como en el tablero «Herramienta en panel lateral».

---

## Fase 3 · Inicio, ficha de persona y árbol

### 3.1 Inicio (≥ 1200 px)

Tablero «Inicio».

- Rejilla de **dos columnas**: contenido y columna lateral de 360 px. Hoy existe a partir de cierto ancho (`.home-layout` con 340 px); se ajusta a este reparto.
- **Columna principal**:
  - el saludo;
  - **el recuerdo del día en grande**: 420 px de alto, con el texto abajo a la izquierda sobre un degradado lateral y «Ver recuerdo» como botón claro;
  - **vídeos nuevos en 4 columnas**, con «Ver todos»;
  - después, el resto de secciones de hoy (historias, juntos, décadas…), en su orden.
- **Columna lateral**: cumpleaños de la semana, **Juega** (con las partidas con puntos que quedan hoy y chips de los juegos, con el juego nuevo destacado) y **Siguiente paso**. Son tarjetas con borde, de 24 px de radio.

### 3.2 Ficha de persona (≥ 1200 px)

Tablero «Ficha de persona».

Rediseñada después en [la ficha de persona](people.md#la-ficha-de-persona) (prototipo «PhotoTag · Ficha de persona»), que manda:

- **Cabecera**: el retrato de 148 px; el nombre a 40 px; una línea con el parentesco contigo, el sexo, la fecha de nacimiento y la edad; chips de apodos y de datos (fotos, eventos, rango de años) y, **bajo los chips**, «Crear vídeo» (principal), «Ver árbol» (tonal) y «Editar datos» (con borde). Sin menú ⋮: las acciones de administrador están en «Más opciones», al final de la página.
- **Dos columnas**: contenido y una lateral de 340 px.
  - **Contenido**: pestañas **Fotos · Vídeos · Anécdotas · Línea de tiempo** (las que tengan contenido). Las fotos, agrupadas por década, en 6 columnas cuadradas.
  - **Lateral**: **Familia** (hasta 6 parientes con cara, nombre y parentesco, «Ver las N» y «Añadir relación»), **Sale a menudo con** (chips con el número de fotos juntos) y **Color de ojos** (si existe la referencia, con la muestra y «Calculado con N fotos»).
- Las secciones que hoy están en la ficha van a la pestaña o a la tarjeta lateral que corresponda. Ninguna desaparece.

### 3.3 Árbol (≥ 1200 px)

Tablero «Árbol».

- **Cabecera**: el título, «Ir a una persona» (busca y centra el árbol en ella), «Centrar en mí» y el zoom (−, porcentaje, +).
- **El lienzo ocupa todo el ancho** menos un **panel derecho de 340 px** con la persona seleccionada:
  - cara grande, nombre y parentesco;
  - 6 fotos suyas;
  - «Abrir su ficha», «Añadir pariente» (si el usuario puede editar) y «Ver solo su rama».
- Al pulsar un nodo, **se selecciona y se rellena el panel**, sin salir del árbol. Doble clic abre la ficha.
- Sin selección, el panel muestra a la persona del usuario, o un texto de ayuda si no tiene.
- En móvil, la selección sigue abriendo lo de hoy.

---

## Fase 4 · Quiz y revisión de escaneos

### 4.1 Quiz (≥ 1200 px)

Tablero «Quiz».

- **Partida**: la cabecera muestra «← Juegos», el nombre del juego, «Pregunta 4 de 10» y los puntos. Debajo, una barra de progreso de 4 px.
- **Dos columnas**: la **imagen de la pregunta** a la izquierda (lo más grande posible: la franja de ojos a todo el ancho, una foto con alto máximo de 70 % de la ventana) y **las opciones** a la derecha (400 px), como botones de 72 px de alto con el número de tecla.
- **Teclado**: las teclas **1 a 4** eligen opción, e **Intro** pasa a la siguiente después de responder. Se atiende solo en la pantalla de juego, con un manejador en el contenedor del quiz, no global, y sin interferir con campos de texto. Debajo de las opciones: «Puedes responder con las teclas 1 a 4».
- En los juegos de emparejar (emojis y «De pequeño a mayor»), la imagen o las franjas van a la izquierda y la lista para emparejar a la derecha. Además del clic, también vale **arrastrar**.
- **Página de juegos**: tarjetas en 3 columnas, con el icono, el nombre, la pista y las partidas con puntos que quedan.

### 4.2 Revisión de escaneos (≥ 1200 px, administradores)

Tablero «Revisión de escaneos». Menú lateral completo, como el resto.

- **Tres columnas**:
  1. **Izquierda (300 px)**: «← Administración», el título «Cola de revisión», el resumen («3 escaneos · 11 recortes») y la **lista de escaneos pendientes**, cada uno con una miniatura del escaneo, la hora y los recortes con sus avisos. El actual va resaltado.
  2. **Centro**: el escaneo grande con los **recortes numerados**, con borde azul si están bien y ámbar si tienen aviso. Encima, la fecha, el aviso principal y «Añadir recorte». **El editor de recorte se abre aquí mismo**, no en otra página.
  3. **Derecha (360 px)**: la **lista de recortes**, cada uno con su miniatura, el número, la nota («4 esquinas rellenadas», «Se toca con la 3») y sus acciones (girar, ajustar el recorte y descartar). Abajo, fijos, **«Aceptar los N»** y **«Siguiente»**.
- Al aceptar, pasa solo al siguiente escaneo de la lista.
- **Teclado**: **A** acepta todos, **→** pasa al siguiente y **1–9** seleccionan un recorte. Con un manejador en el contenedor, como en el quiz.

---

## Comprobaciones de cada fase

- **El móvil no cambia**:
  - capturas de **antes y después** a **390 px** de todas las pantallas que toca la fase, en el PR;
  - cualquier diferencia que no sea intencionada es un error.
  
  Si el proyecto tiene pruebas visuales con Playwright, se añaden esas capturas como referencia.
- **Intermedio (1024 px)**: las pantallas siguen como hoy, con raíl y con los diálogos nuevos de la fase 1. Captura en el PR.
- **Escritorio (1440 × 900 y 1920 × 1080)**: capturas comparando con el tablero del prototipo. A 1920 el contenido no se estira sin límite. Ancho máximo del contenido principal:
  - 1600 px en general;
  - sin límite en galería y árbol, que ganan con el ancho;
  - la foto, lo que permita su proporción.
- **Accesibilidad**:
  - el menú lateral es un `<nav>` con `aria-current`;
  - las pestañas, `role="tablist"` con flechas izquierda y derecha;
  - los paneles laterales devuelven el foco al botón que los abrió;
  - el buscador es un `combobox` con su lista;
  - todo se puede usar con teclado;
  - los atajos (`Ctrl K`, 1–4, A, →) nunca actúan mientras se escribe en un campo.
- **Sin cambios de permisos ni de datos**: es solo disposición, salvo la ruta del buscador (fase 1) y los vecinos ampliados de la foto (fase 2), que respetan vetos y permisos como lo de hoy.
- **Rendimiento**: el panel de filtros y las pestañas de la foto no añaden consultas por cada foto. La tira de miniaturas usa las miniaturas pequeñas que ya existen.

## Documentación

- `ui.md` (o donde se describan el marco y los componentes): los anchos, el menú lateral, la barra superior, el buscador y los tres tamaños de diálogo, con la tabla de qué diálogo usa cada variante.
- `screens.md`: la disposición de escritorio de cada pantalla.
- `quiz.md`: los atajos de teclado.
- La documentación de la cola de revisión: las tres columnas y los atajos.

Textos nuevos de la interfaz («Para ti», «Buscar personas, eventos o lugares», «Ver todo en la galería», «Puedes responder con las teclas 1 a 4», «Ir a una persona», «Centrar en mí», «Ver solo su rama», «Sale a menudo con»…) en español, con su traducción al inglés en el `.po`.

## Implementación

### Fase 1 · Marco

- **CSS**: todo va en el bloque «Desktop layout» al final de `static/css/app.css`, con los anchos de referencia en su comentario. Por defecto se ocultan `.nav-brand`, `.nav-extra`, `.top-search`, `.top-upload` y `.user-card-text`; las reglas de ≥ 1200 px se aplican con `body:not(.nav-compact)`, de modo que una pantalla con `{% block nav_compact %} nav-compact{% endblock %}` conserva el raíl de 88 px y el menú del avatar arriba a la derecha.
- **Menú lateral**: el mismo `<nav class="nav-bar">` de `base.html`, con `a.nav-brand` delante y los enlaces `nav-extra` detrás de Mapa. Los títulos «Para ti» y «Administración» son `p.nav-section`. El contador de Preguntas es `nav_questions` (ya estaba en el contexto) y el punto de Novedades, `whats_new_dot`.
- **Avisos de Administración**: el número de «Requiere atención» cuesta calcularlo, así que no va en el procesador de contexto: el enlace pide `GET /nav/admin-alerts/` (`nav_admin_alerts`, solo administradores) con HTMX al cargar y **solo si la ventana mide 1200 px o más**. Se guarda 5 minutos en la caché de Django.
- **Tarjeta del usuario**: es el mismo `<details class="user-menu">` de la barra superior, fijado abajo del menú lateral; el `summary` muestra además el nombre y «Nivel N · Cinturón ★» (`nav_level_label`). El menú se abre hacia arriba. Como la barra superior forma su propio contexto de apilamiento, en escritorio empieza a la derecha del menú lateral (`left: var(--drawer-w)`) y queda por encima de él.
- **Título en la barra**: `main .page-title` (de `_page_title.html`) se fija en la barra con `position: fixed`, entre el menú y el buscador, con puntos suspensivos si no cabe. Las pantallas sin `_page_title.html` (Inicio, Personas, Administración…) dejan la barra vacía a la izquierda y su `<h1>` donde estaba.
- **«Subir fotos»** lo ve todo el mundo (cualquier usuario con sesión puede subir). Los botones flotantes de subir de Inicio y Galería llevan `fab-upload` y se ocultan desde 1200 px.
- **Buscador** (`catalog/services/global_search.py`, vista `catalog/search_views.py`, plantilla `_global_search_results.html`):
  - personas con `person_details.search_persons` (nombre, tratamiento y apodos, sin tildes ni mayúsculas), sin las provisionales ni las vetadas por quien busca, con su cara de avatar; un apodo coincidente sale como pista;
  - eventos con `events.screen(q)` (tipo y descripción), con «Tipo · N fotos»;
  - lugares activos y no provisionales, por nombre o localidad;
  - menos de 2 letras (sin contar espacios ni tildes) no devuelve nada;
  - «Ver todo en la galería» abre la galería con el filtro **del primer resultado** de ese tipo (la galería no tiene filtro de texto libre).
- **Teclado**: el campo es un `combobox` (`aria-expanded`, `aria-activedescendant`); las flechas recorren las opciones, Intro abre la elegida (o la primera) y registra `search.pick`, Escape cierra la lista y luego quita el foco. `Ctrl K` / `⌘K` (se muestra `⌘K` en Mac) lleva el foco al campo salvo que se esté escribiendo en otro campo.
- **Diálogos**:
  - `sheet-side` es `position: fixed` a la derecha, 440 px y a toda la altura; el propio diálogo se desplaza, con la cabecera fija arriba y `.sheet-actions` (o las `.actions` finales de su formulario) fijas abajo. Dentro, los diseños anchos de Restaurar, Colorear (modo guiado) y Ojos vuelven a una columna.
  - `app.js` recuerda el control que abrió cada panel lateral y le devuelve el foco al cerrarse (Escape, la X o enviar); Escape también cierra los abiertos con `show()`.
  - `sheet-wide` en «Contar una anécdota»: el título y los tres pasos (`.tell-progress`, en vertical, con ✓ en los hechos, el actual resaltado y los siguientes con borde) en una columna de 250 px; «Atrás» y «Siguiente» fijos abajo; en «¿Quiénes son?», Protagonistas en la primera columna y «También salen» y las dudas en la segunda. **No hay resumen de la grabación** en la columna izquierda: el paso 1 ya muestra la grabación y repetirla pedía JS nuevo.
- **Asignación de los diálogos**:

  | Variante | Diálogos |
  |---|---|
  | `sheet-side` | Restaurar (`_restore_sheet`), Colorear (`_colorize_sheet`), Modo de color (`_color_mode_sheet`), Ojos (`eyes/_sheet`), Historia de voz (`_story_sheet`), Música del vídeo (`videos/_music_sheet`), los eventos de la foto (`event-sheet-*` en `_photo_workspace`) y los de la persona (`_person_sheets`: «Editar datos» y familia) |
  | `sheet-wide` | Nueva anécdota (`anecdotes/_sheet`), Novedades (`_whats_new_dialog`) y los filtros de la galería (`_filter_sheet` con `wide=True`, y `_person_sheet` y `_event_sheet`, que son los filtros de persona y evento), con las opciones en varias columnas |
  | Normal (28rem) | Confirmación, «Más» de la foto, los filtros del árbol, de la auditoría y de la actividad de propuestas (`_filter_sheet` sin `wide`), cambiar foto principal, eliminar persona y el resto de hojas cortas |
  | Sin cambios | Celebraciones, reproductor de vídeo, visor de la foto, dibujar cara (`draw-dialog`) y selección en lote (`batch-sheet`, ya era un panel lateral) |

  `_person_sheet` y `_event_sheet` figuraban como `sheet-side` en la tabla de 1.3, pero son los filtros de persona y evento de la galería, no herramientas: van con el resto de filtros.
- **Arreglo de paso**: en la ficha de persona, «Contar una anécdota» y «Eliminar persona» heredaban `hx-select="#main"` y `hx-swap="outerHTML"` del contenedor de la página y borraban el cuerpo del diálogo; ahora llevan `hx-select="unset"`, y el diálogo de anécdota corta la herencia para su formulario.
- **Inicio de Administración en el marco nuevo**: con el menú lateral las columnas son más estrechas, así que los chips de cada fila («3 versiones con ojos por corregir»…) van debajo del texto de la opción, uno por línea y partiendo el texto si no cabe, en todos los anchos.

### Fase 2 · Galería y foto

- **Galería**:
  - el panel es `templates/catalog/_gallery_filters.html`, incluido una vez dentro de `#gallery-body` y oculto por debajo de 1200 px, donde siguen la barra de chips y sus hojas. No reutiliza `_filter_sheet.html` porque su forma es otra (rejilla de décadas, casillas con número, desplegables), pero usa los mismos datos de la vista;
  - **Personas**: chips de las elegidas (con su cara; la × la quita) y «Añadir persona», que filtra a medida que se escribe (hasta 8, por nombre, tratamiento y apodos) y añade la persona con un enlace (`qs_with`); Intro elige la primera;
  - **Década**: rejilla de 4 columnas con enlaces; la elegida se vuelve a pulsar para quitarla;
  - **Evento**: casillas de los tipos con fotos, con su número (una sola consulta agrupada); **Más**: «Con historias», «Antes y ahora» y «Pendientes de mi voto» como chips, y Estado, Modo de color (Coloreadas, Restauradas…) y Ubicación como desplegables. Las casillas y los desplegables están en un formulario que se envía solo al cambiar (`data-autosubmit`, con HTMX por el `hx-boost` de la galería); los desplegables en «Todos» no van en la dirección;
  - la línea de resumen («28 fotos · José Martín · Cumpleaños · 2000s») sustituye al contador; el **tamaño** es un deslizador de 5 pasos (120, 150, 180, 210 y 240 px de alto de fila) que comparte la altura guardada con el pellizco del móvil (`phototag:gallery-row-h`). Las filas ya respetaban la proporción de cada foto;
  - las pestañas Fotos | Eventos | Anécdotas se fijan en la barra superior en las tres pantallas. **Eventos** pasa a 4 columnas y con 1600 px de ancho como máximo; **Anécdotas** ya tenía 4 columnas. Sus filtros (buscar eventos y los chips de tipo; «Todas / Sin ver / Mías / De…») son pocos y siguen arriba, en línea: **no hay panel izquierdo** en esas dos pestañas.
- **Foto** (`_photo_workspace.html`, la de catalogación; la vista inmersiva de las fotos completas no cambia):
  - con el menú lateral completo; la zona de la foto es fija al desplazar, con fondo `#0c0d10`. Si la zona de la foto mide menos de 820 px, «Compartir» y «Descargar» se quedan solo con su icono, y si la barra de herramientas aún no cabe, pasa a una segunda fila: nunca invade el panel;
  - arriba, «← Galería» (con los filtros), «Foto N de M · personas» y las herramientas: Dibujar cara, Contar su historia, Restaurar y Colorear (administradores), Descargar y «Más versiones y acciones». Esos botones están repetidos en la barra del panel, que en escritorio los oculta (`desk-dup`); los de girar, recortar, borrar y compartir siguen allí. Los dos «Dibujar cara» se marcan a la vez;
  - la **tira** sale del mismo recorrido que anterior/siguiente (`gallery.strip`, que también da «N de M»; anterior/siguiente se toman de ella, así que el recorrido se hace una vez por página): hasta 5 fotos antes y 5 después con la miniatura de 400 px. Si la foto ya no pasa los filtros, se dice «Foto 22» en lugar de «N de M»;
  - las flechas de anterior/siguiente se ven siempre;
  - **pestañas**: Información (caras, evento, fecha y lugar, como `<details>` igual que hoy), Versiones (una segunda copia del selector Original · Restaurada · Color y «Descargar y otras acciones»), Historias (historias y antes y ahora) y Actividad (preguntas abiertas y, para administradores, el escaneo de origen). En móvil la lista de pestañas y «Versiones» se ocultan y el resto se ve en el orden de hoy. La pestaña se guarda en `sessionStorage` (`phototag:photo-tab`); las flechas izquierda y derecha cambian de pestaña (y no de foto).
  - **No implementado** de 2.2: el resumen de evento, fecha y lugar arriba de Información (siguen sus `<details>`), la tarjeta destacada de sugerencias, el registro de lo votado o cambiado en Actividad y la vista de original y vista previa lado a lado en Restaurar y Colorear. Las herramientas se abren como panel lateral de 440 px sobre las pestañas.

### Fase 3 · Inicio, ficha de persona y árbol

- **Inicio** (`home.html`): las secciones van en dos contenedores, `home-main` (recuerdo, pregunta de uso, vídeos, historias, «Entre todos» y décadas) y `home-side` (cumpleaños, Juega y Siguiente paso), cada una en un `.home-slot` con su orden de hoy (`--o`). Por debajo de 1100 px los dos contenedores son `display: contents` y `order` devuelve el orden del móvil. A partir de 1200 px: 1600 px de ancho como máximo, lateral de 360 px, recuerdo de 420 px con el texto abajo a la izquierda sobre un degradado lateral y «Ver recuerdo» blanco, vídeos en 4 columnas y las tarjetas laterales con borde y 24 px de radio. Los cumpleaños son **los de hoy**, como hasta ahora (no los de la semana).
- **Ficha de persona** (`person_detail.html`):
  - cabecera: retrato de 148 px, nombre a 40 px, «Es tu tío» (el rol inverso de la relación de tu persona con la suya, `kinship.inverse_role`), sexo, fechas y edad, chips de apodos, fotos, eventos y años de sus fotos, y bajo ellos `person-actions`: «Crear vídeo», «Ver árbol» y «Editar datos» (`sheet-person-data`). Sin menú ⋮: vetar, fusionar y eliminar están en `person-more`, al final;
  - pestañas Fotos · Vídeos · Anécdotas · Línea de tiempo (y «Familia», solo por debajo de 1200 px). Cada sección lleva `data-person-tab` y la página es una rejilla cuya última fila (`1fr`) absorbe la altura de la columna lateral. Fotos: «Puede que aparezca en» y la vista previa (las 10 más recientes, en 6 columnas cuadradas con encabezados por década); Línea de tiempo: eventos e historias. La pestaña se recuerda en `sessionStorage` por persona;
  - columna lateral de 340 px: **Familia** (hasta 6: padres, hermanos, parejas e hijos, explícitos o deducidos, con cara y rol; «Ver las N» y «Añadir relación» abren `sheet-family`), **Sale a menudo con** (las 8 personas con más fotos en común, sin vetadas, con el número; el chip abre la galería con las dos) y **Color de ojos** (administradores). Por debajo de 1200 px la columna no se ve.
- **Árbol** (`tree.html`, `_tree_panel.html`):
  - cabecera con el título, «Ir a una persona» (la hoja de persona central de siempre, que recarga el árbol centrado en ella), «Centrar en mí» (si el usuario tiene persona y no es la central) y el zoom (−, porcentaje, +, centrar). Los botones flotantes del lienzo se ocultan;
  - panel derecho de 340 px: al principio, la persona del usuario («Tú») o un texto de ayuda. Un clic en un nodo lo marca y carga el panel (`tree_person_panel`: cara, nombre, el parentesco que ya muestra el nodo, años, 6 fotos, «Abrir su ficha», «Añadir pariente», que abre su hoja de familia, y «Ver solo su rama», que centra el árbol en ella); doble clic abre la ficha. Por debajo de 1200 px el clic abre la hoja de siempre.

### Fase 4 · Quiz y revisión de escaneos

- **Quiz** (`quiz_play.html`):
  - la cabecera es la barra superior («←» vuelve a Juegos y el nombre del juego); debajo, «Pregunta N de M», los **aciertos** de la partida (los puntos se suman al terminar) y la barra de 4 px;
  - dos columnas cuando la pregunta tiene imagen (foto, caras, franjas de ojos, emojis o anécdota): la imagen hasta el 70 % del alto de la ventana y las opciones a la derecha en 400 px, de 72 px de alto y con su número;
  - teclado: el contenedor `data-quiz-keys` recibe el foco al cargar (solo si nadie lo tiene) y atiende **1–9** (botón u opción marcable) e **Intro** (Siguiente o Comprobar), fuera de campos de texto y desplegables. Debajo de las opciones, «Puedes responder con las teclas 1 a 4»;
  - en Emojis el arrastre **no está implementado**: se sigue eligiendo con los desplegables (el de «De pequeño a mayor» ya existía);
  - la página de juegos pasa a 3 columnas con el botón abajo.
- **Revisión de escaneos** (`review_queue.html`):
  - izquierda (300 px): «N escaneos · M recortes» y la lista con la vista previa del escaneo, la hora, los recortes y los avisos (motivos de revisión, esquinas rellenadas y duplicados); `?scan=` elige el actual (por defecto el primero);
  - centro: la cabecera del escaneo (nombre, «Añadir foto», Reprocesar, Borrar), fecha y avisos, y la vista previa con los recortes numerados en su posición y ángulo (`crop_rect`), azules o ámbar si tienen aviso; el número selecciona el recorte;
  - derecha (360 px): los recortes con número, miniatura, nota, girar, «Ajustar el recorte» y Descartar/Borrar; abajo, fijos, «Aceptar los N» (lo mismo que «Marcar como correcto») y «Siguiente». Al aceptar, la cola vuelve a abrirse con el primero que queda;
  - teclado en el contenedor: **A** acepta, **→** pasa al siguiente y **1–9** seleccionan un recorte;
  - **El editor de recorte no se abre en la misma página**: «Ajustar el recorte» abre el editor de siempre con `?next=` y al guardar vuelve a la cola en el mismo escaneo. Tampoco se calcula «Se toca con la 3».
