# Nuevo Inicio

> Especificación de funcionalidad. Sustituye la pantalla **Inicio** de [pantallas](screens.md) (punto 2).
> Diseño de referencia: lienzo «PhotoTag · Nuevo Inicio» (versiones móvil y escritorio), https://claude.ai/code/artifact/d90396db-57a4-426e-9813-4e6848e3801c. Los colores, la tipografía y los componentes son los de la aplicación (`static/css/app.css`); el lienzo usa marcadores en lugar de fotos.

## Objetivo

Primero **un recuerdo**; después, **qué puedo hacer yo hoy**. Más fotos, menos listas, y una sola acción principal, concreta y visual.

## Estructura

De arriba abajo en móvil; en escritorio, dos columnas (ver «Escritorio»). Servicio: `catalog/services/home.py`; plantillas en `templates/catalog/home/`.

### 1. Saludo y «Recuerdo del día»

- Saludo según la hora: «Buenos días / Buenas tardes / Buenas noches, <nombre>».
- **Tarjeta grande a todo el ancho** con una foto (móvil: hasta 460 px de alto; escritorio: 440 px), esquinas de 24–28 px: etiqueta «Recuerdo del día» arriba; abajo, sobre un degradado oscuro, «Hace 47 años · 1979» (o «Años 70»), el **título del evento** (o la ubicación) en grande, y las **caras** de quien sale (hasta 3 avatares y «Sonia, Carmen y 2 más»); en escritorio, además, «Ver recuerdo».
- **La foto se encuadra en las caras**: `object-position` con el punto focal de sus caras (`catalog/services/focal.py`, regla general en [diseño de escritorio](desktop-layout.md)), calculado en la descripción cacheada del recuerdo (`memory.focal`; la clave de caché incluye `image_version` y `veto_version`). Una foto **vertical** en escritorio (≥ 840 px) se ve **entera** (`contain`, 60 % derecho de la tarjeta) sobre una copia desenfocada de sí misma, con el texto a la izquierda (`memory-card portrait`); en móvil, `cover` con el punto focal.
- **Al tocarla se entra en el recuerdo**, que es el evento de la foto (el que da el título):
  - **Con evento** (con descripción, «Cumpleaños de Yolanda»): abre la **página del evento** (`?d=…&from=memory&photo=<pk>`). La foto del recuerdo va **la primera en la portada** (el resto, como siempre) y la flecha de volver lleva a **Inicio** en lugar de a «Eventos». Las fotos de la rejilla del evento (también al entrar desde «Eventos») se abren con `?g=event=<tipo>&d=<descripción>`: anterior/siguiente recorren **solo las fotos de ese evento**, en el orden de su página, y en la última no hay siguiente.
  - **Sin evento**: abre la foto (en el modo vista inmersivo si está completa) recorriendo **solo las fotos de ese mismo día** (`?g=same_day=<pk>`: misma fecha exacta). Si la fecha no es exacta o no hay más fotos ese día, se abre **sin flechas ni deslizamiento** (`?g=only=<pk>`).
  - `d`, `same_day` y `only` son solo de navegación: la galería no los ofrece ni los muestra como filtro, y al volver de la foto a la galería se quitan.
- **Elección** (`memory_for`): candidatas catalogadas, con fecha aceptada y al menos una cara con persona aceptada; sin personas vetadas por el usuario ([vetar personas](vetoes.md)); no mostradas como recuerdo al usuario en los últimos 60 días. Preferencia: misma **fecha (día y mes)** en años anteriores (solo fechas exactas); si no hay, mismo **mes**; si no, cualquiera. Peso: caras identificadas, nitidez y tener alguna [historia](voice-stories.md), y **el triple si la foto tiene evento** (con descripción), para que lo normal sea un recuerdo en el que entrar. Semilla usuario + fecha; se registra en `HomeMemory` (usuario, foto, fecha; una por día), así que no cambia al recargar.
- Sin candidatas: la foto catalogada más reciente con «Vuestro primer recuerdo»; sin fotos catalogadas, un mensaje de bienvenida con «Empezar a catalogar».
- **Antes y ahora**: si hay uno nuevo de los últimos 7 días que el usuario no ha tenido como recuerdo, ocupa el recuerdo ese día (foto antigua, etiqueta «Antes y ahora», enlace al comparador).

### 2. Cumpleaños (solo si hay)

- Solo cuando hoy cumple años alguien ([fechas de vida](life-dates.md)), con las mismas reglas de vetos, fallecidos y mascotas que el aviso. Va **antes** del recuerdo.
- Una tarjeta por persona: su cara con un **anillo de color**, «Hoy cumple 85 la abuela Carmen» (o «Hoy Carmen habría cumplido 90») y un botón redondo de reproducir que abre su vídeo de cumpleaños; si no hay vídeo, «Ver sus fotos». Con varios, una fila desplazable.
- «Próximos cumpleaños» está en **Personas**, pestaña «Próximos cumpleaños» (`/persons/?filter=birthdays`, próximos 30 días, «mañana» / «dentro de N días»).

### 3. «Tu siguiente paso»

Una sola tarjeta con **la acción que más ayuda ahora**, siempre con una imagen concreta:

| Prioridad | Cuándo | Contenido | Acciones |
|---|---|---|---|
| 1 | Hay preguntas para el usuario ([preguntas](questions.md)) | La foto de la pregunta y su texto | «Responder» · «Otra» |
| 2 | Hay una cara sin nombre que se repite | La foto con **esa cara marcada** (recuadro y resto oscurecido): «¿Sabes quién es? Esta cara parece salir en 14 fotos más» | «Sé quién es» (abre la foto con esa cara seleccionada, `?face=`) · «Otra foto» |
| 3 | Hay fotos sin catalogar | La siguiente foto sin catalogar con lo que le falta («Le falta el evento y la fecha») | «Catalogarla» · «Otra foto» |
| 4 | Todo catalogado | «¡Todo catalogado!» | «Jugar» |

- **Cara que se repite**: entre las caras sin persona ni propuesta de identidad abierta (y no **descartadas**, [eliminar personas](delete-persons.md#caras-descartadas)), las que tienen más caras sin nombre parecidas (vectores SFace, similitud coseno ≥ `FACE_MATCH_THRESHOLD`, contando fotos distintas). Lo calcula el `worker` cada noche y cuando hay huellas de caras nuevas (tras un escaneo), y guarda las 30 primeras en `UnnamedFaceGroup`; Inicio solo lee esa tabla. El texto dice «parece salir», porque es una estimación.
- «Otra foto» / «Otra» pasa a la siguiente candidata sin recargar la página (HTMX, `home_next_step`) y no vuelve a ofrecer la descartada ese día (se recuerda en la sesión).
- Debajo, **una línea** con las propuestas que esperan el voto del usuario: «3 propuestas esperan tu voto · Votar» (galería con «Pendientes de mi voto»). Si no hay, no aparece.
- Debajo de «Tu siguiente paso», como mucho una vez a la semana, la tarjeta pequeña **«¿Has probado …?»** por una funcionalidad que el colaborador nunca ha usado ([uso de funcionalidades](feature-usage.md#preguntas-a-quien-no-la-usa)).

### 4. «Entre todos»

- **Anillo de progreso** (`role="img"`, «68 % de las fotos catalogadas») y «1.240 de 1.820 fotos catalogadas».
- Las caras descartadas cuentan como resueltas: una foto no queda sin catalogar por la cara de un desconocido.
- «Esta semana habéis identificado 142 caras» (propuestas de identidad aceptadas en 7 días); con 0, «Esta semana: todavía nada. ¿Empiezas tú?».
- El hito actual, si lo hay.
- Para colaboradores ([gamificación](gamification.md)): «Tú: Nivel 4 · Detective · 320 pts» y «Ranking».

### 5. «Jugar»

Cuadrícula de 2 columnas con una tarjeta de color por juego (tokens `--game-quiz`, `--game-anecdotes`, `--game-hidden`, `--game-questions`, claro y oscuro):

| Tarjeta | Gancho |
|---|---|
| Quiz familiar | «3 partidas con puntos hoy» / «Ya has jugado tus 3 de hoy» (o lo que falta para activarlo) |
| Anécdotas | «3 nuevas por adivinar» / «Faltan 6 para empezar» |
| ¿Quién se esconde? | «Contrarreloj» (solo si está activo) |
| Preguntas | «2 son para ti» / «Ninguna pendiente» (siempre) |

### 6. «Vídeos nuevos»

Carrusel horizontal (móvil) o cuadrícula de 3 (escritorio) con los vídeos de los últimos 14 días. «Todos» abre la pantalla de vídeos. Si no hay, no aparece.

### 7. «Historias recientes»

Las 3 últimas [historias](voice-stories.md) (2 en escritorio), con su reproductor. «Todas» abre la galería con «Con historias».

### 8. «Explorar por décadas»

Una tarjeta por década con fotos catalogadas y fechadas: portada al azar cada día, «Años 70» y el número de fotos; abre la galería con esa década.

### Lo que sale de Inicio

La lista completa «Pendientes de mi voto» (queda la línea), la tarjeta «Tu nivel» (queda la línea de «Entre todos»), los banners de quiz y preguntas (pasan a «Jugar»), «Próximos cumpleaños» (a Personas) y la sección «Antes y ahora» (puede ocupar el recuerdo). Se mantiene el botón flotante «Subir».

## Escritorio

- Columna principal: saludo, cumpleaños, recuerdo, «Tu siguiente paso», vídeos e historias. Columna lateral de 340 px: «Entre todos», «Jugar» y décadas. Ancho máximo 1280 px.
- Por debajo de 1100 px de ventana, una sola columna en el orden de móvil.

## Rendimiento

- Nada pesado al cargar: el recuerdo se elige una vez al día por usuario (y su descripción se cachea), la cara que se repite la calcula el `worker`, y «Entre todos», «Jugar», el progreso del colaborador y las décadas se cachean 10 minutos.
- Como mucho 20 consultas en una visita, contando la sesión, el menú y los avatares (`tests/catalog/test_home.py`).
- El recuerdo con `fetchpriority="high"` y `srcset` de 400, 800 y 1600 px; el resto, con carga diferida.

## Accesibilidad y textos

Cada sección con su encabezado; el recuerdo con un `h1` y un texto alternativo («Foto del recuerdo del día: Feria de Sevilla, Hace 47 años · 1979, con Sonia, Carmen…»); el anillo con `role="img"`; objetivos de al menos 44 px; los carruseles se recorren con teclado y no generan scroll horizontal de la página. Todos los textos traducidos al inglés.

## Tests

`tests/catalog/test_memory_navigation.py`: a dónde lleva el recuerdo (página del evento con su foto primero y vuelta a Inicio; navegación solo por el evento, por el día o sin flechas; filtros de navegación fuera de la galería; preferencia por las fotos con evento). `tests/catalog/test_home.py`: recuerdo (mismo día y mes, después el mes; nunca sin catalogar ni con vetados; no se repite en 60 días; estable al recargar; instalación nueva); cumpleaños (solo ese día, antes del recuerdo, vídeo o «Ver sus fotos»); «Tu siguiente paso» (prioridades, «Otra foto», caras con propuesta abierta fuera, ranking del `worker`); línea de votos; «Entre todos» (caras de la semana, nivel solo colaboradores); «Jugar»; décadas; secciones vacías ocultas; número máximo de consultas; «Próximos cumpleaños» en Personas. Revisión visual con el flujo `home` de `scripts/agents/ui_check.mjs` en 390 y 1440 px, claro y oscuro.

## Criterios de aceptación

1. Al entrar, lo primero que se ve es una foto grande de la familia de hace años, distinta cada día y estable durante el día.
2. Debajo hay una sola acción principal, con una foto concreta («¿Sabes quién es?»), que se resuelve en un toque.
3. Los juegos, los vídeos, las historias y las décadas invitan a seguir explorando, con datos reales.
4. El día de un cumpleaños, es lo primero que se ve.
5. En escritorio se aprovecha el ancho con dos columnas; en móvil todo es cómodo con el pulgar.
6. Inicio carga rápido: nada pesado se calcula al abrirlo.
