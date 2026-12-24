# PhotoTag — Especificación técnica

> Documento de especificación para implementación por un agente de IA.
> Idioma de la interfaz: español (principal) e inglés (ver [diseño responsive](ui.md)). Idioma del código, identificadores, commits y comentarios: inglés.
> Este documento define **qué** construir. La forma de trabajar (comandos, convenciones y commits) está en `AGENTS.md`.
> Repositorio: `phototag` (GitHub, privado).

La especificación está dividida por capacidad: este índice recoge lo común a todo el proyecto y cada fichero describe una funcionalidad. Para una tarea basta con leer este índice y los ficheros que toque; las referencias entre ficheros son enlaces.

## Índice

| Fichero | App | Contenido |
|---|---|---|
| [scanner.md](scanner.md) | `scanner` | Entrada y subidas, recorte de escaneos, orientación, duplicados, detección de caras, casos dudosos, `process_scans`, sugerencias de identidad (SFace), editor de recorte y perspectiva, huella de escena y rasgos de la copia |
| [accounts.md](accounts.md) | `accounts` | Autenticación, contraseña genérica, roles, superadmin y gestión de usuarios |
| [ui.md](ui.md) | — | Diseño responsive, Material 3, navegación, zoom, temas, idiomas, PWA, mensajes y confirmaciones |
| [desktop-layout.md](desktop-layout.md) | — | Diseño de escritorio por fases: menú lateral, barra superior con buscador, tres tamaños de diálogo y la disposición de cada pantalla desde 1200 px |
| [data-model.md](data-model.md) | `catalog` | Entidades y campos, tipos de propuesta y personas provisionales |
| [voting.md](voting.md) | `catalog` | Reglas de votación, tipos de evento estándar, revisión del administrador de eventos y lugares, ubicaciones nuevas y foto catalogada |
| [screens.md](screens.md) | `catalog` | Pantallas: Inicio, Galería (filtros, carga por bloques, búsqueda laxa, nombres, subir, etiquetar en lote, compartir, escanear, girar), vista de foto («Ver» por defecto con el aviso de incompleta, y «Editar» con su barra de herramientas), Personas, Mi perfil y Administración |
| [administration.md](administration.md) | `catalog`, `accounts` | Cola de revisión, borrado de fotos y escaneos, auditoría |
| [admin-home-redesign.md](admin-home-redesign.md) | `catalog`, `exporter` | Portada de Administración por áreas: «Requiere atención» con un chip por aviso, bloques con icono y color (Revisión, Catálogo, Imagen e IA, Vídeos y música, Compartir, Sistema) y «Archivo y copias» en su propia pantalla |
| [notifications.md](notifications.md) | `notifications` | Avisos Web Push: tipos, resumen agrupado, horas de silencio, escaneos terminados |
| [gamification.md](gamification.md) | `gamification` | Puntos, niveles, logros, retos, cinturón y ranking |
| [quiz.md](quiz.md) | `gamification` | Quiz familiar: tipos, contrarreloj, flujo, puntos y logros |
| [quiz-eyes.md](quiz-eyes.md) | `gamification`, `scanner` | Minijuegos de ojos: «¿De quién son estos ojos?» y «De pequeño a mayor», con franjas de ojos recortadas cada noche con la malla |
| [people.md](people.md) | `catalog` | «Soy yo», honorífico y apodos (con emojis), mascotas |
| [delete-persons.md](delete-persons.md) | `catalog` | Eliminar personas (solo administradores): impacto y bloqueos, papelera de 30 días con «Recuperar», caras descartadas que no se vuelven a sugerir y «Limpiar personas» con eliminación en lote |
| [vetoes.md](vetoes.md) | `catalog`, `accounts` | Vetar personas: cada usuario deja de ver a quien elige (árbol, listas, quiz, vídeos) y sus caras se le difuminan |
| [family-tree.md](family-tree.md) | `catalog` | Relaciones, reciprocidad, votación, validaciones, deducciones, ficha y pantalla del árbol |
| [map.md](map.md) | `catalog` | Situar ubicaciones (Nominatim) y pantalla Mapa (Leaflet) |
| [questions.md](questions.md) | `catalog` | Preguntas sobre las fotos, respuestas, bandeja y avisos |
| [photo-suggestions.md](photo-suggestions.md) | `catalog` | Sugerencias de evento, fecha y ubicación por fotos parecidas, también en lote |
| [event-matching.md](event-matching.md) | `scanner`, `catalog` | Fotos del mismo evento por el entorno: huellas DINOv2 de escena, fondo sin personas y ropa, «mismo sitio» con ORB, evaluación `event_match_eval` con su puerta, y «Puede que también sean de este evento» en la página del evento |
| [events.md](events.md) | `catalog` | Pantalla «Eventos»: todos los eventos y tipos de evento, con búsqueda, desde Galería; renombrar un evento; eventos de personas (cumpleaños, bodas…) |
| [event-detail-redesign.md](event-detail-redesign.md) | `catalog`, `videos` | Detalle de evento: portada con las mejores fotos, chips de tipo y personas, una sola barra de acciones con «Crear vídeo» y «Administrar ▾» (desplegable en escritorio, hoja inferior en móvil), vídeos en fila deslizable y marca «B/N» |
| [multiple-events.md](multiple-events.md) | `catalog` | Varios eventos por foto: `PhotoEvent`, propuestas para añadir, cambiar o quitar un evento, reglas, migración, panel, galería con varios tipos y lote |
| [display.md](display.md) | `catalog` | Qué versión de una foto se ve (color, restaurada, original): el servicio único, los campos de `Photo`, las dos rutas de imagen, la preferencia del usuario, el selector y quién lee la original a propósito |
| [colorize.md](colorize.md) | `scanner`, `catalog` | Detección del modo de color (color, sepia, monocromo tintado, blanco y negro), calibración y coloreado de fotos monocromas con un modelo local |
| [colorize-engines.md](colorize-engines.md) | `scanner`, `catalog` | Más estilos de coloreado (Guiado con pistas, Fotos antiguas, Equilibrado, alta calidad), retoques, medición en el NAS, motores pesados, modelos de la Release y comparar estilos |
| [restore.md](restore.md) | `scanner`, `catalog` | Restaurar fotos con procesado clásico: polvo, arañazos, color desvaído y contraste; vista previa, selector «Original · Restaurada · Color», galería y lote |
| [restore-ai.md](restore-ai.md) | `scanner`, `catalog`, `deploy` | Restaurar con IA (LaMa, Real-ESRGAN, CodeFormer) en la CPU del NAS, de noche por defecto: modelos en una carpeta del NAS descargados al desplegar, medición por paso, cola nocturna, «Restaurar ahora» y resumen de la mañana |
| [rounded-corners.md](rounded-corners.md) | `scanner`, `catalog` | Esquinas redondeadas: detectar el fondo de la tapa dentro del recorte, rellenarlo con LaMa en vez de recortar hacia dentro (o recortar lo justo), «Ver sin rellenar» y recuperar los bordes de las fotos ya recortadas |
| [ai-editing-gemini.md](ai-editing-gemini.md) | `scanner`, `catalog`, `deploy` | Restaurar y colorear con IA de Google (Gemini), de pago y opcional: proveedor intercambiable, encuadre y alineación, la imagen de Google tal cual y el coloreado en la misma conversación, presupuesto mensual con reservas, lote nocturno a mitad de precio, «ahora», pausas, avisos, pruebas y Administración → «IA de pago» |
| [external-versions.md](external-versions.md) | `catalog`, `scanner` | Descargar eligiendo la versión, «Editar en una IA externa» (foto e instrucciones al portapapeles para Gemini, ChatGPT u otro chat) y subir versiones hechas fuera: encaje y alineación con el original, «solo el color», vista previa y guardar |
| [eye-color.md](eye-color.md) | `scanner`, `catalog` | Color de ojos fiel en las versiones coloreadas: referencia por persona medida en sus fotos en color (o elegida a mano), corrección local del iris tras colorear con cualquier motor, herramienta «Ojos» en la foto y módulo de Administración con lotes, revisión y deshacer |
| [family-sites.md](family-sites.md) | `catalog`, `exporter` | Webs para la familia: web estática con las fotos y el árbol del círculo de una o varias personas semilla, revisión antes de generar (gente de fuera, nombres, exclusiones), ids opacos, sin metadatos ni texto libre, y ZIP para descargar |
| [then-and-now.md](then-and-now.md) | `catalog` | Antes y ahora: foto de hoy desde el mismo sitio (cámara con la antigua superpuesta o subida), alineación automática o a mano, comparador, compartir, mapa y galería |
| [life-dates.md](life-dates.md) | `catalog`, `videos`, `notifications` | Fechas de nacimiento y fallecimiento votadas, datación de fotos por quién sale (y edad aparente opcional), fechas incoherentes, cumpleaños (avisos, Inicio y vídeo), edades en vídeos y quiz |
| [voice-stories.md](voice-stories.md) | `catalog` | Historias contadas: grabar (o escribir) la historia de una foto, procesado con ffmpeg, reproductor, ficha de persona, galería, avisos y puntos |
| [visits.md](visits.md) | `catalog` | Visitas: entrevistas con el móvil, sin conexión, foto por foto; subida, un corte de voz por foto, transcripción local, nombres enmascarados antes de la IA de texto y revisión que acaba en propuestas |
| [music-tags.md](music-tags.md) | `videos` | Música etiquetada para los vídeos: etiquetas como playlists de Navidrome, importador de Jamendo, carpetas de etiqueta, selector con chips y Administración → Música |
| [videos.md](videos.md) | `videos` | Vídeos de recuerdos: selección, estilos, generación, música de Navidrome e interfaz (numeración propia) |
| [security.md](security.md) | — | Exposición pública con Tailscale Funnel, redes, login y secretos |
| [anecdotes.md](anecdotes.md) | `catalog`, `gamification` | Anécdotas: escritas para una o varias personas, nombres ocultos, página y ficha sin destripar el juego, tipo de quiz «Anécdotas», puntos, avisos de error y privacidad |
| [anecdote-voice-and-question.md](anecdote-voice-and-question.md) | `catalog`, `gamification`, `deploy` | Dictar las anécdotas con un modelo local (servicio `stt`, Parakeet con sherpa-onnx) y una pregunta del juego por anécdota, propuesta por la IA de Google con los nombres ocultos y editable por el autor |
| [anecdote-videos.md](anecdote-videos.md) | `catalog`, `videos`, `gamification`, `deploy` | Anécdotas narradas: cada anécdota nueva se cuenta en voz alta, se transcribe con tiempos y se reconocen sus personas; vídeo en forma de adivinanza (caras difuminadas, nombres con pitido, cuenta atrás y solución), uno por anécdota, y la pestaña Galería → Anécdotas |
| [home.md](home.md) | `catalog` | Nuevo Inicio: recuerdo del día, cumpleaños, «Tu siguiente paso» con caras sin nombre que se repiten, «Entre todos», «Jugar», vídeos, historias y décadas; próximos cumpleaños en Personas |
| [rich-notifications.md](rich-notifications.md) | `notifications` | Avisos enriquecidos: emoji, icono e imagen por tipo, botones, URLs de imagen firmadas, aviso de vídeos nuevos y preferencia de imágenes |
| [mobile-scan.md](mobile-scan.md) | `scanner` | Escanear con el móvil: 5 tomas guiadas (o la cámara del sistema), subida en segundo plano con cola, fusión en el `worker` que endereza y quita los brillos, páginas de álbum con fondo estimado, avisos y puntos |
| [celebrations.md](celebrations.md) | `gamification` | Celebraciones a pantalla completa al subir de nivel o conseguir un logro: foto en el centro, anillo del cinturón, confeti, secuencia, cuándo se muestran (y cuándo esperan) y preferencia |
| [admin-stats.md](admin-stats.md) | `catalog` | Origen de cada foto (escaneada, con el móvil o subida a mano) sin datos nuevos, filtros «Origen» y «Subidas por» de la galería, y Administración → «Origen y colaboración»: fotos por vía, subidas por usuario y colaboración por usuario con su acierto, por periodo y en caché |
| [feature-usage.md](feature-usage.md) | `catalog` | Uso de funcionalidades: catálogo `phototag/features.json`, registro por vista y por evento del navegador, panel en Administración → Sistema con candidatas a retirar, y la pregunta «¿Has probado…?» en Inicio |
| [whats-new.md](whats-new.md) | — | Novedades: fichero de entradas en el repositorio, ventana al entrar tras un despliegue (colaboradores), página «Novedades» y un aviso push por versión |
| [remote-backup.md](remote-backup.md) | `exporter` | Copia externa de la base de datos con rclone (Google Drive): subida, retención de las dos últimas, avisos, pantalla «Archivo y copias» y comandos |
| [drive-storage.md](drive-storage.md) | `exporter`, `deploy` | Archivo en Google Drive cifrado con un montaje de rclone y caché en el SSD, salvaguardas sin montaje, copia nocturna en los discos, comprobaciones, restauración, migración y pantalla «Archivo y copias» |
| [deploy.md](deploy.md) | — | Volúmenes, variables de entorno y requisitos del stack (la guía paso a paso está en [docs/deployment.md](../deployment.md)) |
| [quality.md](quality.md) | — | Tests obligatorios y criterios de aceptación |

## Contexto y objetivo

Se dispone de cientos de escaneos A4 de fotografías familiares en papel. Cada escaneo contiene entre 3 y 4 fotografías colocadas sobre el cristal del escáner.

PhotoTag es **una única aplicación** (all-in-one) que:

1. Separa automáticamente cada escaneo en fotografías individuales y detecta las caras de cada una.
2. Ofrece una web multiusuario donde varios familiares identifican **quién sale** en cada foto y **de qué evento es** (cumpleaños, boda, comunión, Navidad…), mediante un sistema de **propuestas y votaciones**.

## Arquitectura general

Un único proyecto Django y una única imagen Docker. La aplicación se organiza en apps internas de Django:

| App Django | Responsabilidad |
|---|---|
| `scanner` | Recorte de escaneos y detección de caras |
| `catalog` | Fotos, caras, personas, eventos, propuestas y votaciones |
| `accounts` | Gestión de usuarios, roles y autenticación |
| `exporter` | Copias de seguridad de la base de datos, archivo en Google Drive y copia nocturna en los discos |

```
 /data/scans/inbox ──► [worker: scanner] ──► /data/photos + BD
                                                   │
 Internet ─► Tailscale Funnel ─► [tailscale] ─► [web] ◄┴► [db: PostgreSQL]
                                                   │
                              [worker: exporter] ──► copias de la BD y archivo en Drive
```

Servicios del stack (Docker Compose, desplegado con Portainer en el NAS):

| Servicio | Imagen | Función |
|---|---|---|
| `web` | `phototag` (propia) | Servidor web (Gunicorn) |
| `worker` | `phototag` (misma imagen) | Tareas en segundo plano: procesado de escaneos, miniaturas, copias de seguridad y webs para la familia |
| `db` | `postgres:16-alpine` | Base de datos |
| `tailscale` | `tailscale/tailscale` | Expone `web` a internet por HTTPS con Tailscale Funnel |

`web` y `worker` usan la misma imagen con distinto comando de arranque.

### Stack

- Python 3.12, Django 5.x, HTMX, PostgreSQL 16.
- Gunicorn + WhiteNoise para estáticos.
- Pillow para miniaturas.
- Sin framework JS pesado. Solo JS mínimo propio para dibujar y seleccionar recuadros de cara.

### Tareas en segundo plano

Se ejecutan en el servicio `worker`. Basta con un planificador sencillo (por ejemplo, `django-q2` con PostgreSQL como broker, o APScheduler) para no añadir Redis al stack.

Entre ellas, el color y la vista previa que cada foto muestra mientras carga ([ui.md](ui.md), «Imágenes»): se calculan al cambiar la imagen y, para las que falten, con `python manage.py photo_placeholders [--missing] [--limit N]` (cada noche, `--missing --limit 500`).

## Estructura del repositorio

```
phototag/
├── AGENTS.md            (forma de trabajar del agente: comandos, convenciones, commits)
├── CLAUDE.md            (importa AGENTS.md para Claude Code)
├── docs/
│   ├── spec/            (esta especificación: README.md es el índice y hay un fichero por capacidad)
│   └── deployment.md    (guía de despliegue)
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── .gitignore           (excluye .env, data/ e imágenes salvo las de tests)
├── README.md
├── pyproject.toml
├── manage.py
├── models/face_detection_yunet_2023mar.onnx
├── models/face_recognition_sface_2021dec.onnx
├── models/mobilenetv2-7.onnx
├── phototag/            (settings, urls, wsgi)
├── accounts/
├── catalog/
├── scanner/
├── exporter/
├── templates/
├── static/
└── tests/
```

## Fuera de alcance

Versión inicial:

- Login federado (OAuth, SSO).
- Asignación automática de identidades sin votación (las [sugerencias de identidad](scanner.md#sugerencias-de-identidad) siempre pasan por propuesta y votos).
- Comentarios o chat en las fotos.
- Notificaciones por email.

## Plan de implementación sugerido

1. Esqueleto del proyecto, Dockerfile, `docker-compose.yml`, `AGENTS.md` y tests.
2. App `scanner` completa con tests.
3. App `accounts`: superadmin, gestión de usuarios, login y cambio obligatorio de contraseña.
4. Modelos de `catalog` y galería en solo lectura, con la maquetación responsive base.
5. Vista de foto con propuestas y votaciones.
6. Administración (umbrales, revisión, fusión de personas).
7. App `exporter` (copias de seguridad) y README de despliegue en Portainer con Tailscale Funnel.
8. [Árbol genealógico y relaciones](family-tree.md), en subfases: modelos y servicios con tests; sección de la ficha y votación; árbol familiar; red de relaciones; integración con Inicio, avisos y gamificación.
