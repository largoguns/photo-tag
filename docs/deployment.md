# Guía de despliegue: OpenMediaVault + Portainer + Tailscale Funnel

Esta guía instala PhotoTag en un NAS con **OpenMediaVault (OMV) sobre un PC x86_64**, con **Portainer** construyendo la imagen directamente desde el repositorio de GitHub, y la publica en internet por **HTTPS (puerto 443)** con **Tailscale Funnel**. No hace falta dominio propio ni abrir ningún puerto en el router (funciona también detrás de CGNAT): la conexión sale desde el NAS hacia Tailscale, que da una dirección fija y gratuita del estilo `https://phototag.tu-tailnet.ts.net` con certificado válido.

```
Móvil / navegador ──HTTPS 443──► Tailscale Funnel ──conexión cifrada──► tailscale ──► web:8000
                                                                       (en tu NAS, red Docker interna)
```

Los familiares **no necesitan cuenta de Tailscale** ni instalar nada: abren la dirección en el navegador y entran con su usuario de PhotoTag. Solo tú necesitas la cuenta, para dar de alta el NAS.

Tiempo estimado: 45–60 minutos la primera vez.

---

## 0. Requisitos

- OMV 7 con **omv-extras** y **Docker** (plugin *compose* de omv-extras) funcionando.
- **Portainer CE** instalado y accesible en tu red local.
- Una **cuenta de Tailscale** (plan *Personal*, gratuito). Puedes entrar con Google, Microsoft, GitHub o Apple.
- El repositorio `phototag` en **GitHub** (privado).
- Acceso SSH al NAS (para crear carpetas y comprobar permisos).

La dirección pública será `https://<TS_HOSTNAME>.<tu-tailnet>.ts.net`; en esta guía, `phototag.tu-tailnet.ts.net` (el nombre de tu *tailnet* lo verás en el paso 3).

---

## 1. Preparar las carpetas en OMV

PhotoTag necesita cinco carpetas en el NAS:

| Carpeta | Contenido |
|---|---|
| `scans` | Escaneos (`inbox` donde los dejas, `processed` donde quedan los originales), `incoming`, donde la web deja lo que recibe para el `worker` (los audios de las historias, las tomas del móvil), y `mobile`, donde el `worker` guarda 30 días las tomas de [escanear con el móvil](spec/mobile-scan.md) |
| `photos` | Fotos recortadas y miniaturas |
| `export` | [Webs para la familia](spec/family-sites.md), en `export/webs/` |
| `backups` | Copias diarias de la base de datos |
| `videos` | Vídeos de recuerdos y sus miniaturas |

En esta guía las carpetas viven en un pool **mergerfs** de OMV (varios discos unidos), en `/srv/mergerfs/storage/data/phototag`. Si usas un solo disco, la ruta será del estilo `/srv/dev-disk-by-uuid-1234abcd-…/phototag`; sustitúyela en todos los pasos.

1. Elige dónde irá la carpeta `phototag`: dentro del pool mergerfs, o en OMV **Almacenamiento → Carpetas compartidas → Crear** sobre el disco que prefieras (copia su **ruta absoluta**).
2. Por SSH, crea las subcarpetas:

   ```bash
   mkdir -p /srv/mergerfs/storage/data/phototag/{scans/inbox,scans/incoming,scans/processed,photos,export,backups,videos,models}
   ```

3. Averigua qué usuario de OMV será el propietario (el que usarás para copiar escaneos por SMB). Lista los usuarios reales del NAS:

   ```bash
   getent passwd | awk -F: '$3 >= 1000 && $3 < 65534 {print $1, "uid="$3, "gid="$4}'
   ```

   Anota `uid` → será `PUID` y `gid` → será `PGID` (en OMV suele ser `100`, el grupo `users`). No uses `root`. Si no sale ninguno, crea uno en OMV: **Usuarios → Usuarios → Crear**.

4. Asigna las carpetas a ese usuario (sustituye `1000:100` por tus valores):

   ```bash
   chown -R 1000:100 /srv/mergerfs/storage/data/phototag
   chmod -R u+rwX,g+rwX /srv/mergerfs/storage/data/phototag
   ls -ln /srv/mergerfs/storage/data/phototag   # todas deben mostrar tu uid:gid
   ```

5. Con mergerfs, ten en cuenta:
   - La base de datos **no** va al pool: PostgreSQL usa el volumen Docker `pgdata`, en el disco donde Docker guarda sus datos. Así debe quedarse (Postgres sobre FUSE es más lento y menos fiable). Sus copias diarias sí van a `backups`.
   - El pool debe estar montado **antes** de que arranque Docker (OMV lo hace por defecto). Si tras un reinicio los contenedores ven las carpetas vacías, reinicia el stack.

6. Opcional: comparte `phototag/scans/inbox` por SMB (**Servicios → SMB/CIFS → Comparticiones**) para dejar los escaneos desde el PC o el propio escáner.

> **Si vienes de una versión con la exportación a Immich**: lo que se exportó entonces sigue en `export` (carpetas por año, `sin-fecha` y sus `.xmp`); PhotoTag ya no lo usa ni lo borra solo. Puedes borrarlo a mano: todo lo que hay en `export` **salvo `webs/`**. Quita también de Immich la biblioteca externa que apuntaba ahí.

---

## 2. Token de GitHub para que Portainer lea el repositorio

Como el repositorio es privado, Portainer necesita un token de solo lectura.

1. GitHub → tu avatar → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. Nombre: `portainer-phototag`. Caducidad: la que prefieras (apúntate renovarlo).
3. **Repository access → Only select repositories →** `phototag`.
4. **Permissions → Repository permissions → Contents: Read-only** (Metadata: Read-only se añade solo).
5. Genera el token y cópialo; no se vuelve a mostrar.

---

## 3. Tailscale Funnel

### 3.1 Preparar la cuenta

1. Crea la cuenta en [tailscale.com](https://tailscale.com) (plan *Personal*, gratuito).
2. Panel de administración → **DNS**:
   - Anota el **Tailnet name** (del estilo `tail1234.ts.net`, o elige uno más legible con *Rename tailnet*). La dirección de PhotoTag será `phototag.<tailnet-name>`.
   - Comprueba que **MagicDNS** está activado.
   - En **HTTPS Certificates**, pulsa **Enable HTTPS**.
3. **Access controls**: Funnel necesita el atributo `funnel` en la política. Si al activar Funnel (paso 5) la consola avisa de que no está permitido, sigue el enlace que muestra para añadirlo; o añádelo a mano al fichero de políticas:

   ```json
   "nodeAttrs": [
     { "target": ["autogroup:member"], "attr": ["funnel"] }
   ]
   ```

### 3.2 Clave de autenticación

1. **Settings → Keys → Generate auth key**.
2. Descripción `phototag-nas`. Deja **Reusable** y **Ephemeral** desactivados.
3. Genera y copia la clave (`tskey-auth-…`); no se vuelve a mostrar. Será `TS_AUTHKEY`.

La clave solo se usa en el primer arranque: después, la identidad del NAS queda guardada en el volumen `tailscale-state`.

---

## 4. Crear el stack en Portainer

1. Portainer → tu entorno local → **Stacks → Add stack**.
2. **Name**: `phototag` (en minúsculas).
3. **Build method**: **Repository**.
4. Rellena:

   | Campo | Valor |
   |---|---|
   | Repository URL | `https://github.com/<tu-usuario>/phototag` |
   | Repository reference | `refs/heads/main` |
   | Compose path | `docker-compose.yml` |
   | Authentication | activado → *Username*: tu usuario de GitHub, *Personal Access Token*: el del paso 2 |
   | Automatic updates | desactivado (actualizarás a mano, ver paso 8) |

5. **Environment variables → Advanced mode** y pega este bloque con tus valores:

   ```dotenv
   DJANGO_SECRET_KEY=
   DJANGO_ALLOWED_HOSTS=phototag.tu-tailnet.ts.net
   DJANGO_CSRF_TRUSTED_ORIGINS=https://phototag.tu-tailnet.ts.net
   POSTGRES_PASSWORD=
   SUPERADMIN_USERNAME=admin
   SUPERADMIN_PASSWORD=
   DEFAULT_USER_PASSWORD=
   TS_AUTHKEY=
   TS_HOSTNAME=phototag
   TZ=Europe/Madrid
   VAPID_PUBLIC_KEY=
   VAPID_PRIVATE_KEY=
   VAPID_SUBJECT=mailto:tu-email@ejemplo.com
   PUID=1000
   PGID=100
   HOST_SCANS_DIR=/srv/mergerfs/storage/data/phototag/scans
   HOST_PHOTOS_DIR=/srv/mergerfs/storage/data/phototag/photos
   HOST_EXPORT_DIR=/srv/mergerfs/storage/data/phototag/export
   HOST_BACKUPS_DIR=/srv/mergerfs/storage/data/phototag/backups
   HOST_VIDEOS_DIR=/srv/mergerfs/storage/data/phototag/videos
   HOST_MODELS_DIR=/srv/mergerfs/storage/data/phototag/models
   ```

   Para los secretos, genera valores aleatorios en el NAS por SSH:

   ```bash
   openssl rand -base64 48 | tr -d '\n=/+'; echo   # DJANGO_SECRET_KEY
   openssl rand -base64 24 | tr -d '\n=/+'; echo   # POSTGRES_PASSWORD
   ```

   | Variable | Qué poner |
   |---|---|
   | `DJANGO_SECRET_KEY` | Cadena aleatoria larga (comando de arriba). No la cambies después o se cerrarán todas las sesiones. |
   | `DJANGO_ALLOWED_HOSTS` | `<TS_HOSTNAME>.<tailnet-name>` (paso 3.1), **sin** `https://`. |
   | `DJANGO_CSRF_TRUSTED_ORIGINS` | La misma dirección **con** `https://`. |
   | `POSTGRES_PASSWORD` | Aleatoria. Solo se usa la primera vez que se crea la base de datos. |
   | `SUPERADMIN_PASSWORD` | Tu contraseña de administrador inicial (mín. 10 caracteres). Solo se usa en el primer arranque. |
   | `DEFAULT_USER_PASSWORD` | Contraseña genérica para los usuarios nuevos; tendrán que cambiarla al entrar. |
   | `TS_AUTHKEY` | La clave del paso 3.2. Tras el primer arranque puedes dejarla vacía. |
   | `TS_HOSTNAME` | Nombre del NAS en Tailscale y primera parte de la dirección (`phototag`). |
   | `PUID` / `PGID` | Los del paso 1.3. |
   | `VAPID_*` | Déjalas vacías en el primer despliegue; se configuran en el paso 6.6. |
   | `HOST_*_DIR` | Las rutas del paso 1. |

   Opcionales (tienen valor por defecto): `POLL_INTERVAL_SECONDS` (60), `MIN_PHOTO_AREA_RATIO` (0.03), `FACE_SCORE_THRESHOLD` (0.7), `FACE_MATCH_THRESHOLD` (0.363), `EMBEDDING_POLL_SECONDS` (60), `COLOR_GRAYSCALE_MAX_CHROMA` (6), `COLOR_MONO_MAX_HUE_SPREAD` (15), `COLOR_SEPIA_HUE_MIN` (30) y `COLOR_SEPIA_HUE_MAX` (95) para el modo de color, `COLORIZE_ENGINE` (`zhang2016`), `COLORIZE_JOB_TIMEOUT_SECONDS` (180), `COLORIZE_ENGINES`, `COLORIZE_MAX_SECONDS` (180), `COLORIZE_MAX_MEMORY_MB` (3000), `COLORIZE_THREADS` (3), `COLORIZE_DEOLDIFY_RENDER_FACTOR` (35), `COLORIZE_BLEND_WEIGHT` (0.5) y `WORKER_MEM_LIMIT` (`4g`) para el coloreado (sección 7f), `RESTORE_MAX_CHROMA_GAIN` (1.3) y `RESTORE_DUST_MAX_AREA` (0.0002) para la restauración, `SCENE_MATCH_THRESHOLD` (0.5), `SCENE_MATCH_STRONG` (0.75), `EVENT_CANDIDATE_YEAR_MARGIN` (0), `BATCH_MAX_PHOTOS` (200), `VIDEO_JOB_TIMEOUT_SECONDS` (900), `VIDEO_MAX_DURATION_SECONDS` (300), `VIDEO_MIN_FACE_PX` (80), `VIDEO_MAX_YAW_RATIO` (0.35), `VIDEO_MAX_FRAMES` (60), `VIDEO_FACE_EYE_DISTANCE` (0.18; más alto, caras más cerca), `VIDEO_EVENT_MIN_PHOTOS` (8), `VIDEO_DUPLICATE_HAMMING` (6), `VIDEO_THEME_MIN_YEARS` (3), `VIDEO_THEME_MIN_PER_CHAPTER` (1), `VIDEO_THEME_MAX_PER_CHAPTER` (5) y `VIDEO_THEME_MAX_CHAPTERS` (30) para los vídeos de recuerdos. Para la IA de Google, de pago y opcional, `GEMINI_API_KEY` y `GEMINI_MONTHLY_BUDGET_USD` (y las demás `GEMINI_*`; ver el apartado 7h). Si la base de datos tiene fotos de antes de la detección de duplicados, `python manage.py find_duplicates` en el `worker` calcula sus hashes (y marca las copias para revisión). Del mismo modo, `python manage.py classify_color` en el `worker` clasifica por modo de color (color, sepia, monocromo tintado o blanco y negro) las fotos de antes de esa funcionalidad, y `python manage.py restore_report informe.csv --save` analiza para la restauración (dominante, croma y motas) las fotos de antes de ella y marca las «Para restaurar».

6. **Deploy the stack**. La primera vez tarda varios minutos: Portainer clona el repositorio y construye la imagen (OpenCV y dependencias).

---

## 5. Comprobar que arranca

En Portainer → **Containers** deben aparecer:

| Contenedor | Estado esperado |
|---|---|
| `phototag-db-1` | running (healthy) |
| `phototag-web-1` | running (healthy) — tarda hasta 1 minuto |
| `phototag-worker-1` | running |
| `phototag-tailscale-1` | running |

- En los **logs** de `web` debe salir `event=superadmin_created username=admin` (solo la primera vez) y el arranque de Gunicorn.
- En el panel de Tailscale → **Machines** aparece `phototag` como *Connected*.

Ninguno de los contenedores publica puertos en el NAS; es lo correcto.

### 5.1 Activar Funnel (solo la primera vez)

1. Portainer → `phototag-tailscale-1` → **Console** → *Connect* (`/bin/sh`), o por SSH `docker exec -it phototag-tailscale-1 sh`, y ejecuta:

   ```bash
   tailscale funnel --bg http://web:8000
   tailscale funnel status
   ```

   `status` debe mostrar `https://phototag.<tailnet-name> (Funnel on)` → `proxy http://web:8000`. Si dice que Funnel no está permitido, completa el paso 3.1.3 y repite.
2. La configuración se guarda en el volumen `tailscale-state`: sobrevive a reinicios y redespliegues.
3. Panel de Tailscale → **Machines** → `phototag` → **⋯ → Disable key expiry**. Si no, el NAS se desconecta a los 180 días y la web deja de estar accesible.
4. La primera vez, el DNS público de la dirección puede tardar hasta 10 minutos en funcionar.

---

## 6. Primer uso

1. Abre `https://phototag.tu-tailnet.ts.net` desde fuera de casa (por ejemplo, con el móvil en datos). Debe aparecer el candado de HTTPS y la pantalla de login.
2. Entra con `admin` y `SUPERADMIN_PASSWORD`.
3. **Más → Usuarios → Nuevo usuario** para cada familiar. Entrarán con `DEFAULT_USER_PASSWORD` y tendrán que elegir la suya.
4. **Instalar la app en el móvil**:
   - **Android (Chrome, Edge, Samsung Internet)**: al abrir la web aparece un aviso «Instala PhotoTag» → **Instalar**. Si no aparece: menú **⋮ → Instalar aplicación**.
   - **Android (Firefox)**: el aviso explica la ruta: menú **⋮ → Instalar**.
   - **iPhone / iPad (Safari)**: el aviso indica **Compartir → Añadir a pantalla de inicio**. iOS no permite instalar con un botón; hay que hacerlo desde ese menú.
   - «Ahora no» oculta el aviso 30 días en ese dispositivo.
5. **Prueba de escaneo**: deja un escaneo en `phototag/scans/inbox` o súbelo desde la app con el botón **Subir**. En menos de dos minutos aparecerán sus fotos en la galería y el original pasará a `scans/processed`. El contenedor `web` monta `scans/inbox` en escritura para recibir las subidas; por eso esa carpeta también debe ser de `PUID:PGID` (paso 1.5). El tamaño máximo por fichero se cambia con `UPLOAD_MAX_MB` (50 por defecto).
6. **Activar las notificaciones push** (opcional):
   1. Portainer → `phototag-web-1` → **Console** → *Connect* (`/bin/sh`) y ejecuta:

      ```bash
      python manage.py generate_vapid_keys
      ```

      Copia las dos líneas que imprime (`VAPID_PUBLIC_KEY=…` y `VAPID_PRIVATE_KEY=…`).
   2. **Stacks → phototag → Environment variables**: pega esos valores y pon en `VAPID_SUBJECT` un email tuyo con el prefijo `mailto:`. **Update the stack**.
   3. Genera las claves **una sola vez**: si las cambias, todos los dispositivos tendrán que volver a activar los avisos.
   4. En cada móvil: **Mi perfil → Avisos → Activar avisos en este dispositivo**, acepta el permiso y pulsa **Enviar aviso de prueba**.
      - **Android**: funciona desde Chrome aunque no instales la app.
      - **iPhone/iPad** (iOS 16.4 o posterior): primero instala la app (paso 6.4), ábrela desde el icono y actívalos desde ahí.
   5. Cada usuario elige qué avisos quiere en la misma tarjeta. Se envía como mucho un resumen por hora y tipo, y nada entre las 22:00 y las 9:00 (`NOTIFY_QUIET_HOURS`).

---

## 7. Escanear desde PhotoTag (escáner de red)

Si tu impresora multifunción escanea por red con **eSCL/AirScan** (la HP DeskJet 2700 series lo hace), un administrador puede escanear desde **Administración → Escanear**: coloca las fotos en el cristal, pulsa **Escanear** y el NAS recibe la imagen y la procesa. Funciona desde el móvil junto a la impresora; tu PC no interviene.

1. **IP fija para la impresora**: en el router, reserva por DHCP la IP actual de la impresora (por ejemplo `192.168.18.46`) para que no cambie.
2. **Comprueba que responde**: abre en un navegador de tu red `http://192.168.18.46/eSCL/ScannerCapabilities`. Debe mostrar un XML con `DeskJet 2700`. La primera petición puede tardar o fallar si la impresora estaba en reposo: recarga. Si no responde nunca, activa **Webscan** en el panel web de la impresora (la misma IP en el navegador).
3. **Variable en Portainer**: `SCANNER_URL=http://192.168.18.46/eSCL` → **Update the stack**.
4. **Diagnóstico**: Portainer → `phototag-worker-1` → **Console** → `python manage.py scanner_check`. Debe listar `airscan:e0:PhotoTag` y sus resoluciones, y terminar con `Scanner reachable`.
5. Ya aparece **Escanear** en Administración y en el menú del avatar de los administradores.

Los escaneos se guardan en PNG sin pérdida (unos 25–45 MB por A4 a 600 ppp) en `scans/processed`, como cualquier escaneo.

## 7d. Vídeos automáticos

Cada noche (por defecto de 02:00 a 06:00) el `worker` genera, uno a uno, hasta 3 vídeos de las colecciones con más fotos nuevas: eventos con 8 fotos o más, temáticas con fotos de 3 años o más y personas con caras de 5 años o más. Los que se quedan desactualizados se regeneran en otra noche. Aparecen en **Inicio → Vídeos nuevos**.

- **Administración → Vídeos**: cola, historial, espacio y qué tipos de vídeo se generan solos.
- Ocupan como mucho `VIDEO_AUTO_MAX_BYTES` (2 GB): para hacer sitio se borra el menos visto. Los vídeos hechos a mano nunca se borran solos.
- Si el disco de `videos` baja del 10 % libre (`VIDEO_CLEANUP_FREE_RATIO`), se ponen en pausa y Administración lo avisa.
- Variables: `VIDEO_AUTO_ENABLED`, `VIDEO_AUTO_WINDOW`, `VIDEO_AUTO_MAX_PER_NIGHT`, `VIDEO_AUTO_PERSON_MIN_YEARS`, `VIDEO_AUTO_MAX_BYTES`, `VIDEO_CLEANUP_FREE_RATIO`.

## 7c. Música de Navidrome para los vídeos

Los vídeos de recuerdos pueden llevar música del **Navidrome** que ya tienes en el NAS (otro stack). PhotoTag solo lee: lista unas playlists y descarga la canción elegida a una carpeta temporal mientras genera el vídeo; nunca la guarda.

1. **Usuario para PhotoTag**: en Navidrome, **Usuarios → Nuevo**, por ejemplo `phototag`, **sin** permisos de administrador. Las descargas deben estar permitidas (`ND_ENABLEDOWNLOADS`, activo por defecto).
2. **Playlists** (como ese usuario o compartidas con él):
   - `PhotoTag`: la biblioteca general.
   - `PhotoTag – Navidad`, `PhotoTag - Cumpleaños`…: música para un tipo de evento (raya o guion, sin distinguir mayúsculas; vale el nombre del tipo en español o en inglés). Los vídeos automáticos de ese tipo la usan.
   - Opcional: una playlist de música Creative Commons (CC0, CC BY, CC BY-SA o CC BY-NC; nunca ND) para vídeos que vayas a compartir, con la licencia en la etiqueta de comentario de cada fichero. Su nombre va en `NAVIDROME_PLAYLIST_SHAREABLE`.
3. **Variables en Portainer**: `NAVIDROME_URL` (por ejemplo `http://<IP del NAS>:4533`; `web` y `worker` llegan a la IP del NAS por sus redes con salida), `NAVIDROME_USER`, `NAVIDROME_PASSWORD` y, si cambias el nombre, `NAVIDROME_PLAYLIST` → **Update the stack**.
4. **Diagnóstico**: Portainer → `phototag-worker-1` (y `phototag-web-1`) → **Console** → `python manage.py navidrome_check`. Debe decir `Navidrome reachable` y cuántas canciones tiene cada playlist de PhotoTag.

Si Navidrome no responde o faltan las variables, el formulario solo ofrece «Sin música» y los vídeos se generan sin ella.

## 7e. Música etiquetada: importador de Jamendo y carpetas de etiqueta

Para tener música adecuada (emotiva, alegre, festiva, Navidad, sevillanas, chill out) y legal para los vídeos, PhotoTag descarga canciones Creative Commons de **Jamendo**, las deja en una carpeta que lee Navidrome y las reparte en playlists de etiquetas («PhotoTag – Emotivo»…). Especificación: [music-tags.md](spec/music-tags.md). Todo es opcional: sin estos pasos, los vídeos siguen como antes.

**Carpeta de música compartida con Navidrome**

1. Crea en el NAS una carpeta para la música de PhotoTag, por ejemplo **dentro** de la carpeta de música que ya lee Navidrome: `…/musica/PhotoTag`, con el mismo propietario que las demás carpetas de PhotoTag (paso 1). Así Navidrome la escanea sin cambiar su configuración. (Si prefieres que no se mezcle con tu biblioteca, Navidrome con varias bibliotecas permite tenerla aparte y darle acceso solo al usuario de PhotoTag.)
2. En Portainer, `HOST_MUSIC_DIR=<esa ruta>`. El `worker` la monta en `/data/music` con permiso de escritura.
3. Navidrome debe tener el escaneo periódico o la vigilancia de carpetas activados (lo normal) para ver los ficheros nuevos. Si el usuario `phototag` es administrador de Navidrome, PhotoTag pide además un escaneo al terminar cada importación; si no, espera al escaneo periódico (hasta `NAVIDROME_SCAN_WAIT_HOURS`, 24 h).

**Client ID de Jamendo**

1. Entra en el portal de desarrolladores de Jamendo (https://devportal.jamendo.com), crea una cuenta y una aplicación (nombre «PhotoTag», uso personal y no comercial).
2. Copia su **Client ID** y ponlo en Portainer como `JAMENDO_CLIENT_ID` (lo usan `web` y `worker`; trátalo como un secreto) → **Update the stack**.
3. Comprueba en Portainer → `phototag-worker-1` → **Console**: `python manage.py jamendo_check`. Muestra cuántas canciones descargables hay por etiqueta; si alguna sale con 0, cambia sus etiquetas de Jamendo en Administración → Música.

**Uso**

- **Administración → Música → «Importar música»**: verás las candidatas por etiqueta (con escucha previa) y, al confirmar, el `worker` las descarga de una en una. «Buscar más» completa las etiquetas que no llegan a su objetivo.
- **Música de otras fuentes**: copia los ficheros en `Etiquetas/<etiqueta>/` dentro de esa carpeta (por ejemplo, `Etiquetas/Sevillanas/`). Cada noche se añaden a la playlist de esa etiqueta. La licencia es responsabilidad tuya; si la pones en el comentario del fichero, sale en los créditos del vídeo.
- Las playlists de etiquetas son del usuario `phototag` y públicas. Si quitas una canción de una de ellas en Navidrome, PhotoTag no la vuelve a añadir.
- Por consola: `python manage.py music_import --dry-run` (lista las candidatas) y `python manage.py music_link` (lo que se hace cada noche).

## 7f. Estilos de coloreado y memoria del `worker`

Los estilos de coloreado ([más motores de coloreado](spec/colorize-engines.md)) solo se ofrecen a los usuarios cuando se han medido en el NAS y no pasan de `COLORIZE_MAX_SECONDS` (180 s) ni de `COLORIZE_MAX_MEMORY_MB` (3000 MB):

- El `worker` mide los ligeros nada más arrancar y el resto de noche (a las 3:15). Para medir ya: Portainer → `phototag-worker-1` → **Console** → `python manage.py colorize_benchmark`. Los resultados se ven en Administración → Coloreado y restauración.
- Los modelos de todos los estilos (y los de caras y escenas) no están en el repositorio: viven en la carpeta `models` del NAS (`HOST_MODELS_DIR`) y los descarga el servicio `models` en cada despliegue (ver «Restaurar con IA», abajo). Si la descarga falla, el despliegue sigue y esos estilos no están disponibles. «Más vivo · alta calidad» además está desactivado: añádelo a `COLORIZE_ENGINES` para probarlo.
- El `worker` tiene un **límite de memoria** (`WORKER_MEM_LIMIT`, por defecto `4g`): si el coloreado (o cualquier otra cosa) se dispara, Docker detiene el `worker` y no el NAS entero; Portainer lo vuelve a arrancar. Con 8 GB en el NAS no conviene subirlo de 4 GB.
- `COLORIZE_THREADS` (3) deja libre uno de los cuatro hilos del i3 mientras se colorea.

## 7g. Restaurar con IA y la carpeta de modelos

Todos los modelos ONNX (detección y reconocimiento de caras, escenas, coloreado y [Restaurar con IA](spec/restore-ai.md): unos 1,8 GB) viven en una carpeta del NAS, `HOST_MODELS_DIR`, montada en `/data/models`. Ninguno está en el repositorio ni en la imagen:

- En cada despliegue arranca primero el servicio de un solo uso **`models`** (`phototag-models-1`): descarga solo lo que falta o no coincide con su sha256 y termina. El `worker` espera a que acabe; el primer despliegue tarda unos minutos más por la descarga. Su registro (Portainer → `phototag-models-1` → **Logs**) dice qué se descargó, qué ya estaba y qué ficheros sobran (no borra nada: bórralos tú si quieres).
- Si una descarga falla, el despliegue sigue y ese paso o estilo no está disponible (Administración → Coloreado y restauración lo muestra). Para reintentarlo, **vuelve a desplegar**.
- Cada paso se mide en el NAS la primera noche (entre la 1 y las 7, `RESTORE_AI_HOURS`) y solo se ofrece si no pasa de `RESTORE_AI_MAX_SECONDS` (1200 s) ni de `COLORIZE_MAX_MEMORY_MB`. Para medir ya: consola de `phototag-worker-1` → `python manage.py restore_benchmark` (el detalle tarda unos minutos). Mientras un paso no está medido no se ofrece (la hoja «Restaurar» lo dice: «Aún no disponible») y lo que se pida entonces se restaura sin él: espera a que termine la medición antes de restaurar.
- Solo los administradores lo piden. Las fotos marcadas se restauran de noche, como mucho `RESTORE_AI_NIGHTLY_MAX` (60) por noche, y por la mañana llega un aviso resumen; «Restaurar ahora» la hace en cuanto el `worker` termina lo que esté haciendo.
- La cara se reconstruye con CodeFormer (licencia no comercial S-Lab, válida para el uso familiar); `RESTORE_AI_FACE_ENGINE=gfpgan` usa GFPGAN (Apache-2.0).


## 7i. Dictar anécdotas (servicio `stt`)

[Dictar anécdotas](spec/anecdote-voice-and-question.md) pasa a texto lo que se graba en la hoja «Contar una anécdota» con un modelo que corre en el NAS (NVIDIA Parakeet, unos 670 MB en la carpeta de modelos). El audio no sale de casa ni se guarda. Es opcional:

1. El servicio `models` descarga el modelo en `HOST_MODELS_DIR` en cada despliegue, como los demás (lo publica la Release `models-v3`; ver `scripts/agents/publish_models.md`).
2. En Portainer, añade `stt` a `COMPOSE_PROFILES` (por ejemplo `COMPOSE_PROFILES=stt`, o `storage,stt` si ya usas el archivo en Drive) y vuelve a desplegar. Arranca `phototag-stt-1`; tarda unos segundos en cargar el modelo y queda sano (**healthy**).
3. En un minuto aparece el botón **«Dictar»** junto al texto de la anécdota. Si el servicio no está o no responde, el botón no aparece.
4. Mide cuánto tarda en el NAS con una grabación de 1 minuto: consola de `phototag-web-1` → `python manage.py stt_bench /ruta/a/grabacion.m4a` (copia antes el fichero dentro del contenedor, por ejemplo en `/data/scans/incoming`). El objetivo es menos de 15 s; si no se llega, prueba `STT_THREADS=4`.

Variables: `STT_MEM_LIMIT` (1500m), `STT_THREADS` (2) y `STT_MAX_SECONDS` (180, la grabación más larga).

La **pregunta del juego** de cada anécdota la propone la IA de texto: por defecto la de Google (apartado 7h) con `GEMINI_TEXT_MODEL` dentro del mismo presupuesto, o OmniRoute (apartado 7j). Para las anécdotas que ya existían: consola de `phototag-worker-1` → `python manage.py anecdote_questions --dry-run` (cuántas faltan) y después sin `--dry-run`.

## 7j. IA de texto con OmniRoute

Las preguntas del juego pueden salir de un servidor compatible con OpenAI de la red de casa, como OmniRoute, en lugar de la IA de Google. No gasta presupuesto; se limita con un máximo de peticiones al día.

1. En OmniRoute, crea una clave de API solo para PhotoTag y un combo llamado `phototag` con los modelos que quieras que respondan.
2. En Portainer → *Stacks* → `phototag` → *Environment variables*, añade:
   - `TEXT_AI_ENGINE` = `openai`
   - `TEXT_AI_BASE_URL` = `http://192.168.18.250:20128/v1`
   - `TEXT_AI_MODEL` = `phototag`
   - `TEXT_AI_API_KEY` = la clave del paso 1 (es secreta: solo aquí, nunca en el repositorio)
3. *Update the stack*. En **Administración → IA** la tarjeta «IA de texto (preguntas de anécdotas)» dice «Disponible». Pulsa **«Probar»**: en menos de un minuto aparece una pregunta de ejemplo.
4. Para rehacer con el motor nuevo las preguntas que propuso la IA (no las escritas a mano): consola de `phototag-worker-1` → `python manage.py anecdote_questions --redo-ai --dry-run` y después sin `--dry-run`.

**Privacidad.** Lo que se envía es el texto de la anécdota con **todos** los nombres de la familia sustituidos por etiquetas, y el número de protagonistas; nunca fotos, nombres ni la clave en los registros. Aun así, OmniRoute lo reenvía a los proveedores que tenga en el combo (Groq, OpenRouter…), que reciben ese texto enmascarado: elige proveedores de los que te fíes.

**Si falla.** «En pausa: OmniRoute ha rechazado la clave (HTTP 403)…»: revisa `TEXT_AI_API_KEY` y que la clave tenga permiso para el combo, y pulsa «Reanudar». «Configuración del motor»: el modelo o combo no existe en OmniRoute. Los cortes y los «demasiadas peticiones» se reintentan solos.

## 7k. Anécdotas narradas y su vídeo

Las anécdotas nuevas se cuentan en voz alta ([anécdotas narradas](spec/anecdote-videos.md)). Con el servicio `stt` (apartado 7i) la grabación se pasa a texto con los tiempos de cada palabra; sin él, se publica igual y el `worker` la transcribe cuando `stt` vuelva.

1. Nada obligatorio en Portainer: las variables tienen valores por defecto. Si quieres cambiarlas, en el stack: `ANECDOTE_NARRATION_MIN_SECONDS` (`10`), `ANECDOTE_NARRATION_MAX_SECONDS` y `STT_MAX_SECONDS` (`240`), `ANECDOTE_VIDEO_PAUSE_SECONDS` (`5`), `VIDEO_ANECDOTE_AUTO_PER_NIGHT` (`3`) y `VIDEO_ANECDOTE_MUSIC_TAGS` (`Anécdota,Divertido,Emotivo`). El `worker` necesita `STT_URL` (ya viene en el `docker-compose.yml`).
2. Al desplegar, la migración crea las etiquetas de música que falten («Anécdota», «Divertido») vacías: en Administración → Música, asígnales canciones (o mete canciones en las playlists «PhotoTag – Anécdota» y «PhotoTag – Divertido» de Navidrome). Sin canciones en ninguna, los vídeos usan la música automática de siempre.
3. Las anécdotas que ya existían no tienen narración: Administración → Anécdotas → «Sin narrar» las lista, y sus autores ven «Narrarla» en Galería → Anécdotas.
4. Los vídeos se hacen de noche, en la ventana de `VIDEO_AUTO_WINDOW`, como mucho 3 por noche, o a mano desde la página de cada anécdota. Ocupan poco y nunca se borran solos: su total sale en Vídeos → Administración → «Espacio» como «Anécdotas».

## 7h. IA de Google (Gemini): restaurar y colorear de pago

[Restaurar y colorear con IA de Google](spec/ai-editing-gemini.md) usa los modelos de imagen de Gemini («Nano Banana») con saldo **prepagado**. Es opcional: sin clave, PhotoTag funciona igual y no muestra nada de esto.

Se hace **una sola vez**, en un ordenador con navegador. Unos 15 minutos.

### Antes de empezar: cómo se controla el gasto

Hay tres barreras, y conviene ponerlas todas:

1. **Saldo prepagado sin recarga automática** (en Google). Es el tope real: si cargas 10 $, no se puede gastar más de 10 $, ni aunque la aplicación tuviera un fallo.
2. **Tope mensual del proyecto** (en Google AI Studio). Red de seguridad si algún día activas la recarga.
3. **Presupuesto de PhotoTag** (`GEMINI_MONTHLY_BUDGET_USD`). Es el que ves en Administración. La aplicación no envía nada que lo supere.

Como referencia: restaurar una foto de noche (por lotes) cuesta unos 0,035 $ y colorearla otro tanto (restaurar y colorear son dos peticiones, unos 0,07 $); hacerlo «ahora», el doble.

### 1. Entrar en Google AI Studio

1. Abre https://aistudio.google.com/ con tu cuenta de Google y acepta las condiciones si te las pide.
2. Si es la primera vez, AI Studio te crea un proyecto y una clave por defecto. **No los uses para PhotoTag**: crearemos un proyecto propio, para que su gasto y su tope estén separados de todo lo demás.

### 2. Crear el proyecto de PhotoTag

1. En AI Studio, ve a **Projects** (Proyectos) → **Create project** (Crear proyecto).
2. Nombre: `PhotoTag` → **Create**.

### 3. Activar la facturación con prepago

1. En **Projects**, en la fila de `PhotoTag`, pulsa **Set up billing** (Configurar facturación).
2. Crea una cuenta de facturación (o elige una que ya tengas), con tu tarjeta.
3. Plan **Prepay** (prepago): es el que se ofrece por defecto a los usuarios nuevos. Carga el saldo: el mínimo es **10 $** (o el equivalente en euros).
4. En la página **Billing** de AI Studio, en la tarjeta del saldo, abre **Manage auto-reload** y comprueba que la **recarga automática está desactivada**.
5. Mira en la página de facturación cuándo **caducan** los créditos no usados, para no cargar más de lo que vayas a gastar en ese plazo.
6. Vuelve a **Projects**: en la columna del nivel de facturación, `PhotoTag` debe aparecer en un nivel **de pago** (no «Free»). Solo así Google no usa las fotos para mejorar sus productos, y además los modelos de imagen no funcionan en el nivel gratuito.

### 4. Poner el tope mensual del proyecto

1. En AI Studio, selecciona el proyecto `PhotoTag` y abre la pestaña **Spend**.
2. **Monthly spend cap** → **Edit spend cap**.
3. Pon un importe igual o algo mayor que el presupuesto de PhotoTag (por ejemplo, 6 $ si `GEMINI_MONTHLY_BUDGET_USD=5`) y guarda.

El tope de Google no es instantáneo (tarda un poco en ver el gasto), por eso el presupuesto de PhotoTag va un poco por debajo.

### 5. Crear la clave de la API

1. En AI Studio, **API keys** → **Create API key**.
2. Elige el proyecto **`PhotoTag`** (no el de por defecto) → **Create**.
3. Copia la clave. **Trátala como una contraseña**: no la pegues en el repositorio (es público), ni en chats, ni en capturas.

### 6. Restringir la clave a Gemini

Así, si alguna vez se filtrara, no serviría para nada más.

1. Abre https://console.cloud.google.com/ y, en el selector de proyectos de arriba, elige **`PhotoTag`**.
2. **APIs y servicios → Credenciales**.
3. Pulsa la clave que acabas de crear.
4. En **Restricciones de API**, elige **Restringir clave** y marca solo **Generative Language API**.
5. **Restricciones de aplicaciones**: déjalo en **Ninguna** (la IP pública de casa puede cambiar).
6. **Guardar**. El cambio tarda unos minutos en aplicarse.

### 7. Ponerla en PhotoTag (Portainer)

1. Portainer → **Stacks** → `phototag` → **Editor** (o la sección de variables de entorno del stack).
2. Añade las variables:
   - `GEMINI_API_KEY` = la clave del paso 5.
   - `GEMINI_MONTHLY_BUDGET_USD` = `5` (o lo que quieras gastar como mucho al mes).
   - Opcional: `GEMINI_RESTORE_SIZE` (`1K`, como el chat de Gemini). Si ya tenías `GEMINI_RESTORE_SIZE=2K` en el stack, quítala o ponla a `1K`.
3. **Update the stack** (con «Re-pull image and redeploy» si despliegas desde Git).

La clave solo llega al contenedor `worker`; `web` no la ve.

### 8. Comprobar que funciona

1. En PhotoTag, **Administración → IA de pago** → **Comprobar conexión**. Debe decir «Disponible» y los modelos. Esta comprobación no gasta saldo.
2. **Prueba con tus fotos** antes de lanzar lotes grandes: consola de `phototag-worker-1` en Portainer →
   `python manage.py ai_edit_trial --photos 12,34,56`
   (los números son los de las fotos, los de su dirección `/photos/<número>/`). Cuesta unos céntimos. Mira los resultados en **Administración → IA de pago → Pruebas** y guarda los que te gusten como versión.
3. Después, marca fotos para restaurar o colorear «esta noche» y, por la mañana, llegará el resumen con lo gastado.

### Vigilar el gasto

- **En PhotoTag**: Administración → IA de pago (gastado, reservado y disponible del mes).
- **En Google** (el saldo real): AI Studio → **Billing** (saldo que queda) y **Dashboard → Usage** (uso por día y modelo).
- Si se acaba el saldo, PhotoTag pausa el motor y avisa. Para seguir, carga más saldo en **Billing** y pulsa **Reanudar** en Administración → IA de pago.

### Si la clave se filtra

1. AI Studio → **API keys** → borra esa clave.
2. Crea otra (paso 5), restríngela (paso 6) y cámbiala en Portainer (paso 7).

### Problemas frecuentes

| Aviso en PhotoTag | Qué pasa | Qué hacer |
|---|---|---|
| «La clave de Gemini no es válida» | Clave mal copiada, borrada o de otro proyecto | Revisa el paso 5 y la variable en Portainer; vuelve a desplegar |
| «Sin saldo o tope alcanzado» | Se acabó el prepago o se llegó al tope de **Spend** | Carga saldo o sube el tope en AI Studio; luego **Reanudar** |
| «Presupuesto de IA del mes agotado» | Se llegó a `GEMINI_MONTHLY_BUDGET_USD` | Esperar al mes siguiente o subir la variable |
| «Modelo no encontrado» | Google ha cambiado o retirado el modelo | Pon el nombre vigente en `GEMINI_MODEL` (lo indica la documentación de Gemini) |
| Una foto «rechazada por el proveedor» | El filtro de seguridad de Google no devolvió imagen | Nada que hacer con esa foto; prueba con otra calidad o déjala con la restauración local |

---

## 8. Actualizar PhotoTag

Cuando haya cambios en `main`:

1. Portainer → **Stacks → phototag → Pull and redeploy** (activa *Re-pull image* si aparece la opción) → **Update**.
2. Portainer descarga la nueva versión del repositorio y, gracias a `pull_policy: build` en el servicio `web`, **reconstruye la imagen** (las capas sin cambios salen de la caché). `web` aplica las migraciones al arrancar.
3. Comprueba que la imagen es nueva: Portainer → **Images** → `phototag:latest` → la fecha de creación debe ser la de ahora.

Si la fecha no cambia (algunas versiones de Portainer no reconstruyen al redesplegar), reconstruye por SSH y vuelve a desplegar:

```bash
docker build --target runtime -t phototag:latest \
  "https://<usuario>:<token>@github.com/<usuario>/phototag.git#main"
```

y después, en Portainer, **Stacks → phototag → Stop** y **Start** (o *Update the stack*).

**Al estrenar las historias contadas**, antes de actualizar crea la carpeta `scans/incoming` con el mismo propietario que las demás (si no existe, Docker la crea como `root` y la web no podrá guardar los audios):

```bash
mkdir -p /srv/mergerfs/storage/data/phototag/scans/incoming
chown 1000:100 /srv/mergerfs/storage/data/phototag/scans/incoming   # tu PUID:PGID
```

**Al estrenar los vídeos de recuerdos**, antes de actualizar crea la carpeta `videos` (paso 1, con el mismo propietario) y añade `HOST_VIDEOS_DIR` a las variables del stack; sin ella el despliegue se detiene con «HOST_VIDEOS_DIR is required».

**Al estrenar restaurar con IA** (la carpeta de modelos), antes de actualizar crea la carpeta `models` con el mismo propietario que las demás y añade `HOST_MODELS_DIR` a las variables del stack; sin ella el despliegue se detiene con «HOST_MODELS_DIR is required». El primer despliegue descarga unos 1,5 GB (ver el apartado 7g):

```bash
mkdir -p /srv/mergerfs/storage/data/phototag/models
chown 1000:100 /srv/mergerfs/storage/data/phototag/models   # tu PUID:PGID
```

**Al estrenar las webs para la familia y la IA de Google** no hay carpetas nuevas: las webs van dentro de `export` (en `export/webs/`, que el `worker` crea) y `web` monta ahora `export` en solo lectura para servir sus ZIP. La IA de Google es opcional: sin `GEMINI_API_KEY` no aparece (apartado 7h).

**Al estrenar escanear con el móvil** no hay que crear nada: las tomas llegan a `scans/incoming/mobile` (que la web crea dentro de `incoming`) y el `worker` las guarda en `scans/mobile` (lo crea él, con su usuario) durante `MOBILE_SCAN_KEEP_SHOTS_DAYS` días. Las variables opcionales son `MOBILE_SCAN_MAX_SIDE` (6000, lado mayor de la imagen unida), `MOBILE_SCAN_KEEP_SHOTS_DAYS` (30), `MOBILE_SCAN_MAX_MEMORY_MB` (1500, memoria de una tanda; si no cabe, la imagen sale más pequeña) y `MOBILE_SCAN_GLARE_V` / `MOBILE_SCAN_GLARE_S` (0.90 / 0.18, umbrales del brillo). La captura usa la cámara, que el navegador solo permite con HTTPS: funciona por la dirección de Funnel, no por la IP del NAS. Si una tanda falla («No encuentro los bordes de la foto») y sus tomas siguen guardadas, `python manage.py retry_mobile_scans` en el `worker` la vuelve a poner en cola (todas las fallidas, o las que se indiquen por número).

**Al estrenar la caché de imágenes** no hay que hacer nada: `web` y `worker` comparten el volumen Docker `phototag-cache` (`/data/cache`) con los avatares y las fotos difuminadas por vetos, que se regeneran solos si se borra. Si prefieres tenerlo en una carpeta del NAS, créala con el mismo propietario que las demás y pon su ruta en `HOST_CACHE_DIR`; su tamaño máximo es `IMAGE_CACHE_MAX_MB` (1024). No hace falta incluirla en las copias de seguridad. Para comprobar que ninguna foto se ha quedado sin miniaturas: `python manage.py check_thumbnails` en el `worker` (`--fix` las regenera; el `worker` también lo revisa cada noche y Administración avisa si falta alguna).

**Al estrenar la miniatura de 800 px** (la galería deja de descargar la de 1600), tras desplegar ejecuta una vez en la consola del `worker`:

```bash
python manage.py regenerate_thumbs --missing --size 800
```

La hace a partir de la miniatura de 1600 que ya está en el SSD, sin leer los originales de Drive (solo si falta la de 1600 lee el original), por tandas y mostrando el avance. Mientras termina, la galería sirve la de 400 en su lugar y encola la que falta sin llenar el registro de avisos.

Las variables de entorno se cambian en la misma pantalla del stack (**Environment variables**) y se aplican con **Update the stack**.

**Al estrenar la gamificación** (niveles y ranking), ejecuta una vez en la consola del contenedor `worker` el cálculo de puntos de lo que la familia ya ha hecho:

```bash
python manage.py rebuild_scores
```

Recalcula todo desde el historial y no envía avisos. Se puede repetir sin riesgo: siempre da el mismo resultado.

---

## 9. Copias de seguridad

- El `worker` hace un volcado diario de la base de datos a las 03:00 en `phototag/backups/` (`phototag-AAAAMMDD-HHMMSS.dump`) y conserva 14 días.
- Copia inmediata: Portainer → `phototag-worker-1` → **Console** → `python manage.py backup_db`, o el botón **«Hacer copia ahora»** de la pantalla «Archivo y copias» de Administración (superadmin).
- **Archivo en Google Drive** (opcional): las fotos y los escaneos, cifrados en una cuenta de Google dedicada, con caché en el SSD y copia nocturna en los discos. Guía en la sección 9.2.
- **Copia externa** (opcional, recomendada): tras cada volcado, el `worker` sube una copia a Google Drive con rclone y allí deja siempre las dos últimas. Si la subida falla, la copia local se hace igual, la anterior de Drive no se borra y los superadmin reciben un aviso. Está desactivada hasta que pongas `BACKUP_REMOTE_ENABLED=true`; mientras, solo se hacen las copias locales. Se configura una sola vez con la guía de la sección 9.1. Especificación: [remote-backup.md](spec/remote-backup.md).
- El volumen Docker `tailscale-state` guarda la identidad del NAS en Tailscale y la configuración de Funnel. Si se pierde, repite los pasos 3.2 y 5.1 (con una clave nueva).
- Incluye la carpeta compartida `phototag` en tu copia de seguridad de OMV (por ejemplo, con el plugin *rsnapshot* o *borgbackup* de omv-extras): `photos`, `scans/processed` y `backups` son lo importante.

Restaurar una copia (por SSH en el NAS):

```bash
docker exec -i phototag-db-1 pg_restore -U phototag -d phototag --clean --if-exists \
  < /srv/mergerfs/storage/data/phototag/backups/phototag-AAAAMMDD-HHMMSS.dump
```

### 9.1 Autorizar Google Drive para la copia externa

Se hace **una sola vez**, en un ordenador con navegador (el NAS no tiene).

0. **Crea tu propio cliente de Google** (el `client_id` compartido de rclone se retira en 2026 y dejaría de funcionar):
   1. https://console.cloud.google.com/ → selector de proyectos → **Proyecto nuevo**, por ejemplo `PhotoTag backup` → **Crear**, y selecciónalo.
   2. **APIs y servicios → Biblioteca** → busca **Google Drive API** → **Habilitar**.
   3. **Google Auth Platform** (o «Pantalla de consentimiento de OAuth») → **Comenzar**: nombre de la app `PhotoTag backup`, tu email de asistencia, público **Externo**, tu email de contacto, acepta y **Crear**.
   4. **Acceso a datos → Añadir o quitar permisos** → marca `.../auth/drive.file` (si no aparece, pégalo en «Añadir permisos manualmente»: `https://www.googleapis.com/auth/drive.file`) → **Actualizar** → **Guardar**.
   5. **Información de la marca**: Google no deja publicar sin **página principal** y **política de privacidad** en un dominio autorizado. Basta con un repositorio público `<usuario>.github.io` en GitHub con un `index.html` (qué es la app) y un `privacy.html` (solo accede a los ficheros que crea en Drive para guardar copias propias; no recoge ni comparte datos). Pon `https://<usuario>.github.io/` y `https://<usuario>.github.io/privacy.html`, añade el dominio autorizado `<usuario>.github.io` y **Guardar**. Sin logotipo: subir uno obliga a verificar la app.
   6. **Público → Publicar app** → confirma: debe quedar **«En producción»**. En modo «Prueba» el token caduca a los 7 días. Con solo `drive.file` no hace falta verificación de Google.
   7. **Clientes → Crear cliente** → tipo **Aplicación de escritorio**, nombre `rclone` → **Crear**. Copia el **ID de cliente** y el **Secreto del cliente** (trátalos como contraseñas).
1. **Descarga rclone en tu PC** (Windows): https://rclone.org/downloads/ → «Windows, Intel/AMD 64 bit». Descomprime el ZIP en una carpeta, por ejemplo `C:\rclone`.
2. **Abre PowerShell** en esa carpeta y ejecuta `.\rclone.exe config`.
3. Responde a las preguntas:
   - `n` (nuevo remoto) y como nombre, `gdrive`.
   - Tipo de almacenamiento: escribe `drive` (Google Drive).
   - `client_id` y `client_secret`: pega los del paso 0.
   - `scope`: elige **`drive.file`** («Access to files created by rclone only»). Así rclone no puede ver ni tocar el resto de tu Drive.
   - `service_account_file`: vacío. Configuración avanzada: `n`.
   - «Use web browser to automatically authenticate?»: `y`. Se abre el navegador: entra con tu cuenta de Google y pulsa **Permitir** (si avisa de que Google no ha verificado la app, es la tuya: **Configuración avanzada → Ir a PhotoTag backup**). Al terminar, el navegador dice «Success».
   - «Configure this as a Shared Drive?»: `n`. Confirma con `y` y sal con `q`.
4. **Copia el token**: ejecuta `.\rclone.exe config show gdrive` y copia el valor de la línea `token = {...}`: todo el JSON, desde `{` hasta `}`, en una sola línea.
5. **Pruébalo en el PC**: `.\rclone.exe mkdir gdrive:PhotoTag/backups` y comprueba en https://drive.google.com que aparece la carpeta `PhotoTag/backups`.
6. **En Portainer**, en las variables del stack, añade:
   ```
   BACKUP_REMOTE_ENABLED=true
   BACKUP_REMOTE=gdrive:PhotoTag/backups
   RCLONE_CONFIG_GDRIVE_TYPE=drive
   RCLONE_CONFIG_GDRIVE_SCOPE=drive.file
   RCLONE_CONFIG_GDRIVE_CLIENT_ID=<ID de cliente del paso 0>
   RCLONE_CONFIG_GDRIVE_CLIENT_SECRET=<secreto del cliente del paso 0>
   RCLONE_CONFIG_GDRIVE_TOKEN={"access_token":"…","token_type":"Bearer","refresh_token":"…","expiry":"…"}
   ```
   El token tal cual, sin comillas alrededor. El token solo se puede renovar con el mismo cliente con el que se creó: sin `CLIENT_ID` y `CLIENT_SECRET`, la copia fallaría en cuanto caducase (una hora). Si prefieres probar antes de activar la subida, deja `BACKUP_REMOTE_ENABLED=false` hasta que el paso 7 dé «Conexión correcta». Vuelve a desplegar el stack.
7. **Comprueba** en Portainer → `phototag-worker-1` → **Console**: `python manage.py backup_remote_check` (o el botón **«Comprobar conexión»** de Administración), y después `python manage.py backup_db` para hacer la primera copia. Debe aparecer en la carpeta de Drive y en la pantalla «Archivo y copias» de Administración.
8. **Borra la configuración del PC** si no vas a usar más rclone allí: `.\rclone.exe config delete gdrive`. El token da acceso a los ficheros que crea rclone en tu Drive: trátalo como una contraseña.

Notas:

- El token se renueva solo; no hay que repetir el proceso salvo que se revoque el acceso (https://myaccount.google.com/permissions → rclone → Quitar acceso) o se cambie la contraseña de la cuenta. Si eso pasa, la copia externa falla, llega el aviso y basta con repetir los pasos 2–6 (con el mismo cliente del paso 0).
- El proyecto de Google Cloud debe seguir **publicado** («En producción»): en modo «Prueba» Google caduca el token a los 7 días y la copia dejaría de funcionar. Si borras el cliente o el proyecto, hay que repetir los pasos 0–6.
- Otro destino (OneDrive, R2, B2…) solo requiere cambiar las variables: `BACKUP_REMOTE` y las `RCLONE_CONFIG_<NOMBRE>_*` de ese remoto.
- **Restaurar desde Drive**: descarga el `.dump` desde la carpeta `PhotoTag/backups` de Drive, cópialo a la carpeta `backups` del NAS y sigue el procedimiento de restauración de arriba.


### 9.2 Archivo en Google Drive (cifrado), caché en el SSD y copia nocturna en los discos

Con esto, las fotos, las versiones, las historias y los escaneos originales pasan a vivir en **Google Drive**, en una cuenta de Google dedicada y **cifrados** (Google solo ve nombres sin sentido). PhotoTag los ve como carpetas normales gracias al servicio `storage`, que monta Drive con rclone y guarda una **caché en el SSD** con todo el archivo: va igual de rápido que ahora y se sigue viendo sin internet. Cada noche a las 04:00 el `worker` copia el archivo **en claro** a los discos USB, que durante el día no se tocan. Especificación: [drive-storage.md](spec/drive-storage.md).

> **Las dos contraseñas del cifrado son lo más importante de esta guía.** Sin ellas, lo que hay en Drive no se puede leer nunca más. Guárdalas en tu gestor de contraseñas antes de subir nada. Si se pierden, la copia de los discos es la que salva el archivo.

Se hace por fases; cada una deja PhotoTag funcionando.

#### Fase 1. Desplegar la versión nueva con todo desactivado

1. Actualiza el stack como siempre (sección 8). Sin variables nuevas, todo sigue igual salvo que **las miniaturas y las vistas previas de los escaneos** pasan a `/data/local` (un volumen Docker, `phototag-local`). Si quieres que estén en una carpeta del SSD, créala con el mismo propietario que las demás y ponla en `HOST_LOCAL_DIR`, por ejemplo:
   ```bash
   sudo mkdir -p /var/lib/phototag/local && sudo chown 1000:100 /var/lib/phototag/local
   ```
2. Tras desplegar, en la consola del `worker`: `python manage.py regenerate_thumbs --missing`. Copia las miniaturas que ya había en `photos/thumbs` y `photos/previews` (rápido) y rehace las que falten. Mientras tanto la galería se ve bien: sirve otro tamaño y encola la miniatura.

#### Fase 2. Cuenta de Google, cliente y cifrado

1. **Crea una cuenta de Google nueva**, solo para PhotoTag (por ejemplo `phototag.familia@gmail.com`), con verificación en dos pasos. Sus 15 GB gratuitos son para el archivo.
2. **Cliente OAuth propio**: repite el paso 0 de la sección 9.1 **con la cuenta nueva** (proyecto, Drive API, pantalla de consentimiento publicada «En producción», permiso `drive.file`, cliente de escritorio). Anota el ID y el secreto.
3. **En tu PC**, `.\rclone.exe config` y crea dos remotos:
   - `gdrive`: como en el paso 3 de la sección 9.1, con el cliente nuevo y **entrando con la cuenta nueva** en el navegador. Si ya tenías un `gdrive` de la copia externa, bórralo antes (`.\rclone.exe config delete gdrive`) o usa otro PC.
   - `gcrypt`: `n` → nombre `gcrypt` → tipo `crypt` → `remote`: `gdrive:PhotoTag` → `filename_encryption`: `standard` → `directory_name_encryption`: `true` → contraseña: `g` (generar), 1024 bits, y `y` para usarla → segunda contraseña (*salt*): `g` y `y` también. **Copia las dos contraseñas en tu gestor de contraseñas ahora**, tal como las muestra (son las de verdad). Configuración avanzada: `n`, confirma con `y` y sal con `q`.
4. **Copia los valores**: `.\rclone.exe config show` muestra el token de `gdrive` y las dos contraseñas de `gcrypt` ya ofuscadas (`password = …`, `password2 = …`): esas ofuscadas son las que van a Portainer.
5. **Pruébalo en el PC**: `.\rclone.exe mkdir gcrypt:backups` y `.\rclone.exe lsd gdrive:PhotoTag`: en Drive debe aparecer una carpeta con un nombre cifrado (no `backups`).
6. **Carpeta del montaje** (por SSH en el NAS). Drive se monta en su subcarpeta `archive` y tiene que «propagarse» al NAS y desde ahí a `web` y `worker`, así que la carpeta tiene que estar en un montaje compartido:
   ```bash
   sudo mkdir -p /mnt/phototag-archive
   findmnt -o TARGET,PROPAGATION --target /mnt/phototag-archive
   ```
   La columna `PROPAGATION` debe decir `shared` (en OMV lo es por defecto, porque `/` lo es). **No** añadas un bind de la carpeta sobre sí misma en `/etc/fstab`: no hace falta y hace que Drive aparezca dos veces en `findmnt`. Si la tienes de un intento anterior, quítala (ver «Problemas frecuentes»).
   Y la carpeta de la caché en el SSD: `sudo mkdir -p /var/lib/phototag/storage-cache`.
7. **Variables en Portainer** (todavía sin activar el archivo):
   ```
   RCLONE_CONFIG_GDRIVE_TYPE=drive
   RCLONE_CONFIG_GDRIVE_SCOPE=drive.file
   RCLONE_CONFIG_GDRIVE_CLIENT_ID=<ID del cliente nuevo>
   RCLONE_CONFIG_GDRIVE_CLIENT_SECRET=<secreto del cliente nuevo>
   RCLONE_CONFIG_GDRIVE_TOKEN={"access_token":"…","refresh_token":"…",…}
   RCLONE_CONFIG_GCRYPT_TYPE=crypt
   RCLONE_CONFIG_GCRYPT_REMOTE=gdrive:PhotoTag
   RCLONE_CONFIG_GCRYPT_FILENAME_ENCRYPTION=standard
   RCLONE_CONFIG_GCRYPT_DIRECTORY_NAME_ENCRYPTION=true
   RCLONE_CONFIG_GCRYPT_PASSWORD=<password ofuscada>
   RCLONE_CONFIG_GCRYPT_PASSWORD2=<password2 ofuscada>
   BACKUP_REMOTE=gcrypt:backups
   STORAGE_RC_USER=phototag
   STORAGE_RC_PASS=<una contraseña larga inventada>
   ```
   El cambio de `BACKUP_REMOTE` lleva las copias de la base de datos a la cuenta nueva, cifradas. Vuelve a desplegar.

#### Fase 3. Comprobar

En la consola del `worker`: `python manage.py backup_remote_check` (o **«Comprobar conexión»** en la pantalla «Archivo y copias» de Administración). Debe decir «Conexión correcta…» para las copias y «Archivo en Drive correcto: gcrypt:archive (cuenta: … de 15,0 GB)».

#### Fase 4. Migrar

Con el stack funcionando (y `STORAGE_ENABLED` aún en `false`), en la consola del `worker`:

```bash
python manage.py storage_migrate
```

Sube las fotos (sin miniaturas) y los escaneos a `gcrypt:archive`, comprueba con `cryptcheck` que lo subido coincide con lo del NAS y solo entonces crea el marcador `.phototag-archive`. Con unos 10 GB tarda varias horas: el progreso sale en la consola y en el log del `worker`. Si se corta o encuentra diferencias, vuelve a lanzarlo: solo sube lo que falta.

Mientras dura, se puede seguir usando PhotoTag; lo que se suba después se lleva al repetir el comando justo antes de la fase 5.

#### Fase 5. Activar

1. Crea la carpeta **nueva** de la copia nocturna en los discos, con el propietario de las demás:
   ```bash
   sudo mkdir -p /srv/mergerfs/storage/data/phototag-copy && sudo chown 1000:100 /srv/mergerfs/storage/data/phototag-copy
   ```
2. Repite `python manage.py storage_migrate` (lleva lo último) y, en Portainer, añade:
   ```
   STORAGE_ENABLED=true
   COMPOSE_PROFILES=storage
   HOST_ARCHIVE_MOUNT=/mnt/phototag-archive
   HOST_STORAGE_CACHE_DIR=/var/lib/phototag/storage-cache
   HOST_LOCAL_COPY_DIR=/srv/mergerfs/storage/data/phototag-copy
   ```
   `COMPOSE_PROFILES=storage` es lo que arranca el servicio `storage`. Vuelve a desplegar.
3. Comprueba que aparece el contenedor `phototag-storage-1` y que llega a **healthy** (tarda hasta un minuto). `web` y `worker` esperan a que lo esté. En el NAS, por SSH, `findmnt /mnt/phototag-archive/archive` debe mostrar **una línea** `fuse.rclone`, y `docker exec phototag-worker-1 ls -a /data/drive/archive` debe listar `.phototag-archive`, `photos` y `scans`. Tras `docker restart phototag-storage-1` y un minuto, lo mismo (sin reiniciar `web` ni `worker`).
4. En la consola del `worker`:
   ```bash
   python manage.py check_files
   python manage.py local_copy
   ```
   `check_files` debe acabar con «… files checked: all fine.». La primera `local_copy` escribe todo el archivo en los discos; las siguientes, solo lo que cambie.
5. **Pasa al SSD lo que queda en los discos** (para que durante el día no se toquen): crea en `/var/lib/phototag` las carpetas `scans`, `backups`, `videos`, `export` y `models` con el propietario de las demás, copia su contenido (`sudo rsync -a /srv/mergerfs/storage/data/phototag/backups/ /var/lib/phototag/backups/`, y así con cada una; de `scans` basta con `inbox`, `incoming` y `mobile`), cambia `HOST_SCANS_DIR`, `HOST_BACKUPS_DIR`, `HOST_VIDEOS_DIR`, `HOST_EXPORT_DIR` y `HOST_MODELS_DIR` y vuelve a desplegar. `HOST_PHOTOS_DIR` sigue siendo obligatoria pero ya no se usa.
6. **Conserva las carpetas antiguas 30 días** (`photos`, `scans/processed`, `scans/deleted`) antes de borrarlas. Después, apunta `HOST_PHOTOS_DIR` a una carpeta vacía del SSD.
7. **Copias de la cuenta anterior**: la copia externa de la base de datos ya va a `gcrypt:backups`. Cuando allí haya dos copias correctas (dos noches), puedes borrar la carpeta `PhotoTag/backups` de la cuenta antigua.

#### Día a día

- La pantalla **«Archivo y copias»** de Administración (superadmin, bloque Sistema) muestra si el archivo está montado, lo que queda por subir, el espacio de la cuenta de Google y del SSD, la copia de la base de datos, la copia nocturna y las comprobaciones. Los problemas llegan como aviso a los superadmin, una vez por situación.
- Cada domingo a las 05:00 el `worker` compara Drive con la copia de los discos (`cryptcheck`), y el primer domingo de cada mes hace una prueba de restauración descargando 20 ficheros al azar y la última copia de la base de datos (también con **«Probar restauración»** o `python manage.py storage_restore_test`).
- **Cuenta casi llena**: al 80 % llega un aviso. Amplía el plan de Google One de esa cuenta (100 GB) antes del 95 %.
- **Sin internet**: las fotos se siguen viendo (están en la caché del SSD) y lo nuevo se sube solo al volver la conexión.
- Limpieza de Docker en el NAS (imágenes antiguas): tarea del sistema, `docker image prune` de vez en cuando.

#### Restaurar

| Qué falla | Qué hacer |
|---|---|
| El SSD (o el NAS entero) | Reinstala, crea las carpetas de la fase 2 (paso 6) y despliega el stack con las mismas variables: el montaje vuelve a ver Drive y la caché se rellena sola. La base de datos: descarga el último volcado con `python manage.py restore_archive --from drive --only backups` y restáuralo con `pg_restore` (sección 9). Después `python manage.py regenerate_thumbs --missing` y `python manage.py check_files`. |
| La cuenta de Google (perdida o bloqueada) o las contraseñas del cifrado | Cuenta nueva y cifrado nuevo (fase 2 entera, con contraseñas nuevas), despliega y en la consola del `worker`: `python manage.py restore_archive --from local` (sube a Drive la copia de los discos y crea el marcador). Prueba antes con `--dry-run`. |
| Los discos USB | Cámbialos, crea de nuevo la carpeta de `HOST_LOCAL_COPY_DIR` y lanza `python manage.py local_copy` (o espera a la noche). |
| Un fichero borrado o estropeado por error | De la **papelera de Drive** de la cuenta (30 días; los nombres están cifrados, así que mejor por fecha), o de `.trash/<fecha>/` dentro de la carpeta de la copia en los discos (30 días), en claro. |

`restore_archive` nunca borra ni sobrescribe: solo copia lo que falta (`--only photos,scans,backups,videos` para limitarlo) y al acabar comprueba los ficheros.

---

## 10. Problemas frecuentes

| Síntoma | Causa probable | Solución |
|---|---|---|
| El stack no se despliega: «variable is required» | Falta una variable obligatoria | Revisa el bloque del paso 4.5. |
| Error al clonar el repositorio | Token caducado o sin permiso *Contents: Read* | Genera otro token (paso 2) y actualiza la autenticación del stack. |
| `Bad Request (400)` en el navegador | La dirección no está en `DJANGO_ALLOWED_HOSTS` | Pon exactamente `phototag.tu-tailnet.ts.net`, sin `https://` ni barra final. |
| `403 Forbidden (CSRF)` al iniciar sesión | `DJANGO_CSRF_TRUSTED_ORIGINS` incorrecto | Debe ser `https://phototag.tu-tailnet.ts.net`. |
| La dirección no carga (no resuelve o no conecta) | Funnel no está activo, o el DNS aún no se ha propagado | `tailscale funnel status` en el contenedor `tailscale` (paso 5.1); espera 10 minutos la primera vez. |
| «Funnel not available» o «not allowed» | Falta el atributo `funnel` o los certificados HTTPS | Completa el paso 3.1 y repite el 5.1. |
| No aparece el contenedor `phototag-storage-1` | Falta `COMPOSE_PROFILES=storage` | Añádela en las variables del stack (sección 9.2, fase 5) y vuelve a desplegar. |
| `storage` no arranca: «not a shared or slave mount» | La carpeta del montaje no es compartida | Fase 2, paso 6 de la sección 9.2 (`findmnt … PROPAGATION` debe decir `shared`). |
| `storage` está *healthy* pero el `worker` no ve el archivo (`check_files` da casi todo como problema, `local_copy` dice que no está montado) | Drive está montado solo dentro de `storage` y no llega al NAS | Por SSH, `findmnt /mnt/phototag-archive/archive`: debe haber una línea `fuse.rclone`. Si no, la carpeta no está en un montaje compartido (fase 2, paso 6); corrígelo y reinicia `storage`. |
| `storage` se reinicia una y otra vez con «La carpeta del host no está montada en el contenedor» | El contenedor no recibe la carpeta del NAS | Comprueba `HOST_ARCHIVE_MOUNT` y que la carpeta existe en el NAS (fase 2, paso 6). |
| «Transport endpoint is not connected» en `/mnt/phototag-archive/archive` o en `/data/drive/archive` | `storage` se cortó sin desmontar Drive | Arranca `storage` (o espera a que se reinicie solo): desmonta el montaje muerto (lo dice en su log) y monta de nuevo; `web` y `worker` lo ven sin reiniciarlos. |
| Drive aparece dos veces en `findmnt`, o hay una línea `/mnt/phototag-archive /mnt/phototag-archive none bind,shared 0 0` en `/etc/fstab` | Un bind de la carpeta sobre sí misma de una versión anterior de esta guía | Para `storage`, borra esa línea de `/etc/fstab`, `sudo systemctl daemon-reload`, `while mountpoint -q /mnt/phototag-archive; do sudo umount -l /mnt/phototag-archive; done` (`findmnt /mnt/phototag-archive` ya no muestra nada) y arranca `storage`. |
| `storage` se queda en *unhealthy* y `web` no arranca | Falta el marcador `.phototag-archive` (no se migró), las contraseñas del cifrado no son las de la migración, o la carpeta del montaje no está en un montaje compartido | Mira el log de `storage` y `findmnt -o TARGET,PROPAGATION --target /mnt/phototag-archive` en el NAS (debe ser `shared`, fase 2, paso 6); si es el marcador, haz la fase 4 con `STORAGE_ENABLED=false`. Con contraseñas distintas Drive se ve vacío: pon las originales. |
| «El archivo no está disponible ahora mismo» en la vista de foto | El montaje de Drive se ha caído | Reinicia `phototag-storage-1`. Mientras, PhotoTag no escribe nada nuevo y los escaneos esperan en la bandeja. |
| Error 502 al abrir la web | Funnel no llega a `web` | Comprueba que `web` está *healthy* y que el destino de Funnel es exactamente `http://web:8000`. |
| `phototag` aparece *Expired* en Tailscale | Caducó la clave del nodo | **Machines → phototag → Reauthenticate** (o una clave nueva en `TS_AUTHKEY` y redesplegar) y desactiva *key expiry* (paso 5.1.3). |
| Tras redesplegar aparece otra máquina `phototag-1` | Se perdió el volumen `tailscale-state` | Borra la máquina antigua en Tailscale, renómbrala a `phototag` y repite el paso 5.1. |
| `web` no pasa a *healthy* | La base de datos no arranca o hay un error de configuración | Mira los logs de `web` y `db`. |
| `Permission denied` en los logs del `worker` | Las carpetas no son de `PUID:PGID` | Repite el paso 1.4 con los valores del paso 1.3. |
| Los escaneos no se procesan | El fichero aún se está copiando, o el formato no es JPG/PNG/TIFF | El worker espera a que el fichero lleve 5 s sin cambiar; revisa los logs del `worker`. |
| «Este navegador no admite avisos» | Navegador sin Web Push o iPhone sin la app instalada | En iPhone, instala la app y actívalos desde ella. En Android, usa Chrome. |
| La prueba de avisos falla | Claves VAPID vacías o mal copiadas, o el `worker`/`web` sin salida a internet | Revisa las variables `VAPID_*` (sin espacios ni comillas) y los logs de `worker` (`event=push_failed`). |
| No llegan los resúmenes | Horas de silencio, intervalo de una hora o el tipo desactivado | Es lo esperado: comprueba las casillas de la tarjeta «Avisos» y `NOTIFY_QUIET_HOURS`. |
| «La impresora no responde» al escanear | Impresora apagada, en reposo profundo o fuera de la WiFi | Enciéndela, comprueba el icono de WiFi y que `http://IP/eSCL/ScannerCapabilities` responde; ejecuta `scanner_check` en el worker. |
| «No se encuentra el escáner» | `SCANNER_URL` mal escrita o la IP cambió | Revisa la reserva de IP en el router y la variable (debe terminar en `/eSCL`). |
| El móvil no ofrece instalar la app | No es HTTPS, o el aviso se descartó | Abre siempre `https://…`; en Android usa menú ⋮ → Instalar; en iPhone, Safari → Compartir. Para volver a ver el aviso, borra los datos del sitio. |
