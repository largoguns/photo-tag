# Despliegue

## Volúmenes

| Ruta en contenedor | Uso | Montado en |
|---|---|---|
| `/data/scans` | Escaneos (`inbox`, `processed`, `deleted`) e `incoming` (lo que la web recibe para el worker: audios de las [historias contadas](voice-stories.md) y fotos de [antes y ahora](then-and-now.md)) | worker (rw); web solo `inbox` e `incoming` (rw) |
| `/data/photos` | Recortes, miniaturas y vistas previas de los escaneos (`previews`) | web (ro), worker (rw) |
| `/data/export` | Las [webs para la familia](family-sites.md), en `webs/` | worker (rw); web (ro, para descargar el ZIP de las webs) |
| `/data/backups` | Copias de la BD | worker (rw) |
| `/data/music` | Música de PhotoTag compartida con Navidrome ([música etiquetada](music-tags.md)): `Jamendo/` (importada) y `Etiquetas/<etiqueta>/` | worker (rw); Navidrome la escanea |
| `/data/models` | Modelos grandes (`deoldify`, `ddcolor_large`, los de [restaurar con IA](restore-ai.md) y el de [dictar anécdotas](anecdote-voice-and-question.md)), descargados por el servicio `models` en cada despliegue | models (rw); worker, web y stt (ro: la web solo comprueba qué modelos hay para ofrecer motores y pasos) |
| `/data/cache` | Imágenes derivadas que se pueden regenerar: avatares de cara (`faces/`) y fotos con caras vetadas difuminadas (`vetoed/`). Se puede borrar entera; no entra en las copias de seguridad | web y worker (rw) |
| `pgdata` | Datos de PostgreSQL | db |

Las rutas reales en el host se definen con variables (`HOST_SCANS_DIR`, `HOST_PHOTOS_DIR`, `HOST_EXPORT_DIR`, `HOST_BACKUPS_DIR`, `HOST_MUSIC_DIR`, `HOST_CACHE_DIR`, `HOST_MODELS_DIR`, `HOST_LOCAL_DIR` y, con el [archivo en Drive](drive-storage.md), `HOST_ARCHIVE_MOUNT`, `HOST_STORAGE_CACHE_DIR` y `HOST_LOCAL_COPY_DIR`). Las miniaturas y las vistas previas de los escaneos viven en `HOST_LOCAL_DIR` (por defecto el volumen Docker `phototag-local`). `HOST_MODELS_DIR` es obligatoria: se crea en el NAS **antes de desplegar**, con el mismo propietario que las demás (`PUID`/`PGID`). Sin `HOST_MUSIC_DIR`, la música va a un volumen Docker que Navidrome no ve. Sin `HOST_CACHE_DIR`, la caché de imágenes va al volumen Docker `phototag-cache`.

## Variables de entorno

| Variable | Servicio | Ejemplo / defecto |
|---|---|---|
| `DJANGO_SECRET_KEY` | web, worker | — (obligatoria) |
| `DJANGO_ALLOWED_HOSTS` | web | `phototag.tu-tailnet.ts.net` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | web | `https://phototag.tu-tailnet.ts.net` |
| `DATABASE_URL` | web, worker | `postgres://phototag:***@db:5432/phototag` |
| `POSTGRES_PASSWORD` | db | — (obligatoria) |
| `SUPERADMIN_USERNAME` | web | `admin` |
| `SUPERADMIN_PASSWORD` | web | — (obligatoria en el primer arranque) |
| `DEFAULT_USER_PASSWORD` | web | — (obligatoria) |
| `UPLOAD_MAX_MB` | web | `50` |
| `STORY_MAX_SECONDS` / `STORY_MAX_UPLOAD_MB` | web, worker | `600` / `30` |
| `LIFE_DATES_AGE_MODEL` / `VIDEO_BIRTHDAY_ENABLED` / `BIRTHDAY_UPCOMING_DAYS` ([fechas de vida](life-dates.md)) | web, worker | `true` / `true` / `7` |
| `THEN_NOW_MIN_INLIERS` / `THEN_NOW_MAX_UPLOAD_MB` ([antes y ahora](then-and-now.md)) | worker / web | `25` / `25` |
| `ORIENTATION_MIN_SCORE` / `ORIENTATION_MARGIN` | worker | `0.8` / `1.5` |
| `DUPLICATE_MAX_DISTANCE` | worker | `6` |
| `ROTATION_POLL_SECONDS` | worker | `5` |
| `SHARE_MAX_PHOTOS` | web | `20` |
| `SCANNER_URL` | web, worker | `http://192.168.1.50/eSCL` (vacía = sin escaneo) |
| `SCAN_TIMEOUT_SECONDS` | worker | `300` |
| `TS_AUTHKEY` | tailscale | — (solo en el primer arranque) |
| `TS_HOSTNAME` | tailscale | `phototag` |
| `POLL_INTERVAL_SECONDS` | worker | `60` |
| `MIN_PHOTO_AREA_RATIO` | worker | `0.03` |
| `CORNERS_MAX_AREA` / `CORNERS_MAX_REGION` | worker | `0.04` / `0.025` (con más fondo de la tapa dentro del recorte no se rellenan las esquinas y el escaneo va a revisión; [esquinas redondeadas](rounded-corners.md)) |
| `FACE_SCORE_THRESHOLD` | worker | `0.7` |
| `FACE_MATCH_THRESHOLD` | web | `0.363` |
| `FACES_CLEANUP_THRESHOLD` | web | `12` |
| `SCENE_MATCH_THRESHOLD` / `SCENE_MATCH_STRONG` | web | `0.5` / `0.75` ([sugerencias por parecido](photo-suggestions.md)) |
| `BATCH_MAX_PHOTOS` | web | `200` (etiquetado en lote) |
| `EMBEDDING_POLL_SECONDS` | worker | `60` |
| `COLOR_GRAYSCALE_MAX_CHROMA` / `COLOR_MONO_MAX_HUE_SPREAD` | web, worker | `6` / `15` ([modo de color](colorize.md)) |
| `COLOR_SEPIA_HUE_MIN` / `COLOR_SEPIA_HUE_MAX` | web, worker | `30` / `95` |
| `COLORIZE_ENGINE` | web, worker | `zhang2016` ([coloreado](colorize.md)) |
| `COLORIZE_JOB_TIMEOUT_SECONDS` | worker | `180` |
| `COLORIZE_ENGINES` | web, worker | `zhang2016,ddcolor,zhang2017,deoldify,blend` ([más motores de coloreado](colorize-engines.md)) |
| `COLORIZE_MAX_SECONDS` / `COLORIZE_MAX_MEMORY_MB` | web, worker | `180` / `3000` (límites medidos para ofrecer un motor) |
| `COLORIZE_THREADS` / `COLORIZE_DEOLDIFY_RENDER_FACTOR` / `COLORIZE_BLEND_WEIGHT` | worker | `3` / `35` / `0.5` |
| `RESTORE_MAX_CHROMA_GAIN` / `RESTORE_DUST_MAX_AREA` | worker | `1.3` / `0.0002` ([restaurar fotos](restore.md)) |
| `RESTORE_AI_ENABLED` / `RESTORE_AI_FACE_ENGINE` | web, worker | `true` / `codeformer` ([restaurar con IA](restore-ai.md)) |
| `RESTORE_AI_FACE_MIN_PX` / `RESTORE_AI_FACE_MAX` / `RESTORE_AI_MAX_SECONDS` | web, worker | `24` / `20` / `1200` |
| `RESTORE_AI_HOURS` / `RESTORE_AI_NIGHTLY_MAX` | web, worker | `1-7` / `60` (franja y máximo por noche de la cola nocturna) |
| `EYE_MIN_IRIS_PX` / `EYE_SAMPLE_MIN_IRIS_PX` | worker | `3` / `6` ([color de ojos](eye-color.md), que solo se corrige a mano) |
| `EYE_FIX_POLL_SECONDS` / `EYE_FIX_BATCH_CHUNK` | worker | `5` / `20` (herramienta «Ojos» y lotes) |
| `EYE_CROPS_PER_NIGHT` | worker | `500` (franjas de ojos recortadas cada noche, [minijuegos de ojos](quiz-eyes.md)) |
| `EXTERNAL_VERSION_MAX_UPLOAD_MB` / `EXTERNAL_VERSION_MAX_PIXELS` / `EXTERNAL_VERSION_ALIGN_MIN` | web, worker | `25` / `40000000` / `0.6` ([versiones hechas fuera](external-versions.md)) |
| `GEMINI_API_KEY` | worker | (vacía) — clave de la [IA de Google](ai-editing-gemini.md), **secreta**; vacía, el motor no existe |
| `GEMINI_MODEL` / `GEMINI_MODEL_PRO` | worker | `gemini-3.1-flash-image` / `gemini-3-pro-image` (vacía: sin calidad «Máxima») |
| `GEMINI_MONTHLY_BUDGET_USD` | worker | `5` (presupuesto mensual de la aplicación) |
| `GEMINI_RESTORE_SIZE` / `GEMINI_COLORIZE_SIZE` | worker | `2K` / `1K` |
| `GEMINI_BATCH_HOUR` / `GEMINI_BATCH_POLL_MINUTES` / `GEMINI_BATCH_TIMEOUT_HOURS` | worker | `1` / `15` / `36` (lote nocturno) |
| `GEMINI_ALIGN_MIN` / `GEMINI_PRICES` | worker | `0.6` / (vacía: JSON para sustituir los precios) |
| `GEMINI_TEXT_MODEL` | worker | `gemini-3.1-flash-lite` (pregunta del juego de las [anécdotas](anecdote-voice-and-question.md)) |
| `TEXT_AI_ENGINE` | worker | `gemini` (`openai`: servidor compatible con OpenAI como OmniRoute; `off`: sin preguntas automáticas) |
| `TEXT_AI_BASE_URL` / `TEXT_AI_MODEL` | worker | (vacías) — con `openai`: URL acabada en `/v1` y modelo o combo (`phototag`) |
| `TEXT_AI_API_KEY` | worker | (vacía) — clave del servidor de texto, **secreta** |
| `TEXT_AI_REASONING_EFFORT` / `TEXT_AI_TIMEOUT` / `TEXT_AI_DAILY_MAX` | worker | `low` / `30` / `200` (peticiones al día con `openai`) |
| `TEXT_AI_POLL_SECONDS` | worker | `5` (cada cuánto atiende las peticiones de «Sugerir con IA» de los tipos de evento) |
| `HOST_MODELS_DIR` / `REMOTE_MODELS_DIR` | models, worker, web | (obligatoria) / `/data/models` |
| `STT_URL` / `STT_MAX_SECONDS` | web, worker | `http://stt:8000` / `240` ([dictar anécdotas](anecdote-voice-and-question.md) y [narrarlas](anecdote-videos.md); vacía: sin «Dictar» y la narración se transcribe más tarde) |
| `ANECDOTE_NARRATION_MIN_SECONDS` / `ANECDOTE_NARRATION_MAX_SECONDS` | web, worker | `10` / `240` ([anécdotas narradas](anecdote-videos.md)) |
| `ANECDOTE_VIDEO_PAUSE_SECONDS` / `VIDEO_ANECDOTE_AUTO_PER_NIGHT` | worker | `5` / `3` (pausa de la cuenta atrás y vídeos de anécdotas por noche) |
| `VIDEO_AUTO_MAX_PER_NIGHT` / `VIDEO_AUTO_COOLDOWN_DAYS` / `VIDEO_AUTO_MIN_NEW_PHOTOS` / `VIDEO_AUTO_MIN_NEW_RATIO` ([vídeos](videos.md), 9) | worker | `1` / `30` / `5` / `0.2` (un vídeo automático por noche, por turnos; días de espera por fuente y cambios mínimos para rehacerlo). Si en Portainer estaba `VIDEO_AUTO_MAX_PER_NIGHT=3`, bórrala o ponla a `1` |
| `VIDEO_ANECDOTE_MUSIC_TAGS` | worker | `Anécdota` (etiquetas de respaldo de la música de los vídeos de anécdotas, cuando su tono no tiene canciones; un valor ya configurado se respeta) |
| `ANECDOTE_MOODS` | web y worker | `Divertido,Emotivo,Nostálgico,Tierno,Aventura` (los tonos de las anécdotas; cada uno es una etiqueta de música que elige la canción de su vídeo) |
| `ANECDOTE_GAME` | web, worker | `false` (anécdotas en modo historia: títulos y vídeos sin tapar nada; `true` recupera el juego, ver [anécdotas](anecdotes.md)) |
| `ANECDOTE_NAME_COVER` | worker | `tone` (cómo se tapan los nombres en la voz de los vídeos de anécdotas: `tone`, un tono suave, o `mute`, solo silencio) |
| `STT_MEM_LIMIT` / `STT_THREADS` | stt | `1500m` / `2` |
| `WORKER_MEM_LIMIT` | worker (`mem_limit`) | `4g` (si algo se dispara, Docker detiene el `worker` y no el NAS) |
| `TZ` | todos | `Europe/Madrid` |
| `PUID` / `PGID` | web, worker | `1000` / `100` (propietario de las carpetas del NAS) |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | web, worker | — (vacías = sin notificaciones; ver [notificaciones push](notifications.md)) |
| `VAPID_SUBJECT` | web, worker | `mailto:admin@midominio.com` |
| `NOTIFY_POLL_MINUTES` / `NOTIFY_MIN_INTERVAL_MINUTES` / `NOTIFY_QUIET_HOURS` | worker | `10` / `60` / `22-9` |
| `NOTIFY_CHALLENGE_DAYS` | worker | `3` (días mínimos entre retos para subir de nivel) |
| `USAGE_TRACKING` / `USAGE_ASK` | web, worker | `true` / `true` (registrar el uso y hacer preguntas, [uso de funcionalidades](feature-usage.md)) |
| `USAGE_ASK_AFTER_DAYS` / `USAGE_ASK_INTERVAL_DAYS` / `USAGE_DETAIL_DAYS` | web, worker | `21` / `7` / `180` |
| `JAMENDO_CLIENT_ID` | web, worker | Client ID de la API de Jamendo (**secreto**; vacío = sin importador, [música etiquetada](music-tags.md)) |
| `MUSIC_IMPORT_MAX_BYTES` / `MUSIC_IMPORT_LICENSES` | web, worker | `5368709120` / `cc0,by,by-sa,by-nc,by-nc-sa` (nunca ND) |
| `MUSIC_IMPORT_DELAY_SECONDS` / `NAVIDROME_SCAN_WAIT_HOURS` | worker | `2` / `24` |
| `VIDEO_PERSON_MUSIC_TAGS` | web, worker | `Emotivo` (etiquetas de la música de los vídeos de persona) |
| `PHOTO_MAX_EVENTS` | web, worker | `3` (eventos aceptados como máximo por foto, [varios eventos por foto](multiple-events.md)) |
| `BACKUP_REMOTE_ENABLED` | worker | `false` (activa la subida de la [copia externa](remote-backup.md); desactivada = solo copias locales) |
| `BACKUP_REMOTE` | worker | (vacía) · `gdrive:PhotoTag/backups` (destino de rclone de la copia externa) |
| `BACKUP_REMOTE_KEEP` / `BACKUP_REMOTE_TIMEOUT_SECONDS` | worker | `2` / `600` |
| `STORAGE_ENABLED`, `COMPOSE_PROFILES`, `HOST_ARCHIVE_MOUNT`, `HOST_STORAGE_CACHE_DIR`, `STORAGE_CACHE_MAX_SIZE`, `STORAGE_RC_USER`/`STORAGE_RC_PASS`, `HOST_LOCAL_DIR`, `HOST_LOCAL_COPY_DIR`, `LOCAL_COPY_*`, `STORAGE_CHECK_WEEKDAY`, `DISK_WARN_PERCENT`, `RCLONE_CONFIG_GCRYPT_*` | ver [archivo en Drive](drive-storage.md) | `false`, vacía, `/mnt/phototag-archive`, volumen, `25G`… |
| `RCLONE_CONFIG_GDRIVE_TYPE` / `RCLONE_CONFIG_GDRIVE_SCOPE` | worker | `drive` / `drive.file` |
| `RCLONE_CONFIG_GDRIVE_TOKEN` | worker | Token de Google en JSON, una línea (**secreto**: solo en Portainer) |
| `NOTIFY_IMAGE_TTL_HOURS` | web, worker | `72` (validez de las URLs firmadas de las imágenes de los avisos, [avisos enriquecidos](rich-notifications.md)) |
| `QUIZ_ANECDOTES_MIN` | web, worker | `10` (anécdotas jugables necesarias para el tipo de quiz «Anécdotas», [anécdotas](anecdotes.md)) |
| `QUIZ_EYES_SEEN_DAYS` | web | `60` (días antes de que una franja de ojos vista en un juego vuelva a salir, [minijuegos de ojos](quiz-eyes.md)) |
| `IMAGE_CACHE_MAX_MB` | web, worker | `1024` (tamaño máximo de `/data/cache`; el worker borra lo menos usado al pasarse) |
| `SW_IMAGE_CACHE_ENTRIES` | web | `1500` (imágenes que la app instalada guarda en el dispositivo) |

## Requisitos del stack

- `docker-compose.yml` compatible con Portainer como stack desde repositorio Git: `web` construye la imagen en cada despliegue (`pull_policy: build`) y `worker` la reutiliza. Guía completa en `docs/deployment.md`.
- Dockerfile multi-stage; usuario no root; sin modelos. Ningún modelo va en el repositorio ni en la imagen (`models/remote.json`): los descarga el servicio de un solo uso **`models`** (misma imagen, red `egress`, `restart: "no"`, `HOST_MODELS_DIR` en lectura y escritura) en cada despliegue, solo lo que falta o no coincide con su sha256. El `worker` espera a que termine (`service_completed_successfully`). Si una descarga falla, el servicio termina bien igualmente y ese motor o paso queda no disponible (Administración lo muestra); para reintentarlo basta con **volver a desplegar** ([restaurar con IA](restore-ai.md), [más motores de coloreado](colorize-engines.md#modelos-grandes)).
- `worker` con límite de memoria (`mem_limit: ${WORKER_MEM_LIMIT:-4g}`).
- Servicio opcional **`stt`** (perfil `stt` en `COMPOSE_PROFILES`) para [dictar anécdotas](anecdote-voice-and-question.md): misma imagen (`pull_policy: never`), `python scripts/stt_server.py`, solo en la red `internal` (sin puertos publicados ni salida a internet), modelos de `HOST_MODELS_DIR` en solo lectura, `mem_limit: ${STT_MEM_LIMIT:-1500m}`, `healthcheck` sobre `/health` y dependiente de que termine `models`.
- `healthcheck` en `db` y `web`; `web` y `worker` dependen de `db` sano.
- `web` ejecuta migraciones, `collectstatic` y la creación del superadmin al arrancar.
- Copia de seguridad: `pg_dump` diario a `/data/backups` con retención de 14 días, programado en `worker`, y [copia externa](remote-backup.md) con rclone de las dos últimas (paquetes `rclone` y `rsync` en la imagen). Con el [archivo en Drive](drive-storage.md), servicio `storage` (imagen sobre `rclone/rclone`) y copia nocturna a los discos.
