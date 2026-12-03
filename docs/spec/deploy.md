# Despliegue

## Volúmenes

| Ruta en contenedor | Uso | Montado en |
|---|---|---|
| `/data/scans` | Escaneos (`inbox`, `processed`, `deleted`) | worker (rw); web solo `inbox` (rw, para las subidas) |
| `/data/photos` | Recortes, miniaturas y vistas previas de los escaneos (`previews`) | web (ro), worker (rw) |
| `/data/export` | Salida para Immich | worker (rw); Immich lo monta como biblioteca externa (ro) |
| `/data/backups` | Copias de la BD | worker (rw) |
| `/data/music` | Música de PhotoTag compartida con Navidrome ([música etiquetada](music-tags.md)): `Jamendo/` (importada) y `Etiquetas/<etiqueta>/` | worker (rw); Navidrome la escanea |
| `pgdata` | Datos de PostgreSQL | db |

Las rutas reales en el host se definen con variables (`HOST_SCANS_DIR`, `HOST_PHOTOS_DIR`, `HOST_EXPORT_DIR`, `HOST_BACKUPS_DIR`, `HOST_MUSIC_DIR`). Sin `HOST_MUSIC_DIR`, la música va a un volumen Docker que Navidrome no ve.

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
| `FACE_SCORE_THRESHOLD` | worker | `0.7` |
| `FACE_MATCH_THRESHOLD` | web | `0.363` |
| `SCENE_MATCH_THRESHOLD` / `SCENE_MATCH_STRONG` | web | `0.5` / `0.75` ([sugerencias por parecido](photo-suggestions.md)) |
| `BATCH_MAX_PHOTOS` | web | `200` (etiquetado en lote) |
| `EMBEDDING_POLL_SECONDS` | worker | `60` |
| `COLOR_GRAYSCALE_MAX_CHROMA` / `COLOR_MONO_MAX_HUE_SPREAD` | web, worker | `6` / `15` ([modo de color](colorize.md)) |
| `COLOR_SEPIA_HUE_MIN` / `COLOR_SEPIA_HUE_MAX` | web, worker | `30` / `95` |
| `COLORIZE_ENGINE` | web, worker | `zhang2016` ([coloreado](colorize.md)) |
| `COLORIZE_JOB_TIMEOUT_SECONDS` | worker | `180` |
| `TZ` | todos | `Europe/Madrid` |
| `PUID` / `PGID` | web, worker | `1000` / `100` (propietario de las carpetas del NAS) |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | web, worker | — (vacías = sin notificaciones; ver [notificaciones push](notifications.md)) |
| `VAPID_SUBJECT` | web, worker | `mailto:admin@midominio.com` |
| `NOTIFY_POLL_MINUTES` / `NOTIFY_MIN_INTERVAL_MINUTES` / `NOTIFY_QUIET_HOURS` | worker | `10` / `60` / `22-9` |
| `NOTIFY_CHALLENGE_DAYS` | worker | `3` (días mínimos entre retos para subir de nivel) |
| `JAMENDO_CLIENT_ID` | web, worker | Client ID de la API de Jamendo (**secreto**; vacío = sin importador, [música etiquetada](music-tags.md)) |
| `MUSIC_IMPORT_MAX_BYTES` / `MUSIC_IMPORT_LICENSES` | web, worker | `5368709120` / `cc0,by,by-sa,by-nc,by-nc-sa` (nunca ND) |
| `MUSIC_IMPORT_DELAY_SECONDS` / `NAVIDROME_SCAN_WAIT_HOURS` | worker | `2` / `24` |
| `VIDEO_PERSON_MUSIC_TAGS` | web, worker | `Emotivo` (etiquetas de la música de los vídeos de persona) |
| `PHOTO_MAX_EVENTS` | web, worker | `3` (eventos aceptados como máximo por foto, [varios eventos por foto](multiple-events.md)) |
| `BACKUP_REMOTE_ENABLED` | worker | `false` (activa la subida de la [copia externa](remote-backup.md); desactivada = solo copias locales) |
| `BACKUP_REMOTE` | worker | (vacía) · `gdrive:PhotoTag/backups` (destino de rclone de la copia externa) |
| `BACKUP_REMOTE_KEEP` / `BACKUP_REMOTE_TIMEOUT_SECONDS` | worker | `2` / `600` |
| `RCLONE_CONFIG_GDRIVE_TYPE` / `RCLONE_CONFIG_GDRIVE_SCOPE` | worker | `drive` / `drive.file` |
| `RCLONE_CONFIG_GDRIVE_TOKEN` | worker | Token de Google en JSON, una línea (**secreto**: solo en Portainer) |

## Requisitos del stack

- `docker-compose.yml` compatible con Portainer como stack desde repositorio Git: `web` construye la imagen en cada despliegue (`pull_policy: build`) y `worker` la reutiliza. Guía completa en `docs/deployment.md`.
- Dockerfile multi-stage; usuario no root; incluye `exiftool` y los modelos YuNet, SFace y MobileNetV2.
- `healthcheck` en `db` y `web`; `web` y `worker` dependen de `db` sano.
- `web` ejecuta migraciones, `collectstatic` y la creación del superadmin al arrancar.
- Copia de seguridad: `pg_dump` diario a `/data/backups` con retención de 14 días, programado en `worker`, y [copia externa](remote-backup.md) con rclone de las dos últimas (paquete `rclone` en la imagen).
