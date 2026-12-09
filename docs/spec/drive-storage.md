# Archivo en Google Drive con caché en el SSD y copia nocturna en los discos

> Especificación de funcionalidad. Cambia dónde vive el archivo de PhotoTag: pasa a **Google Drive** (cuenta de Google dedicada, cifrado con `rclone crypt`) y la aplicación lo usa a través de un **montaje de rclone con caché en el SSD**. Cada noche se copia a los **discos USB**. Amplía la [copia externa de la base de datos](remote-backup.md), que pasa a la misma cuenta. Guía de puesta en marcha: `docs/deployment.md`, sección 9.2.

## Objetivo

Hoy las fotos y los escaneos viven en los discos USB del NAS, un `mergerfs` de dos discos sin redundancia, y la única copia fuera de casa es la de la base de datos.

Se quiere:

1. **Google Drive como almacenamiento principal** del archivo (fotos, versiones, historias y escaneos originales), en una cuenta de Google dedicada a PhotoTag. Google no puede ver las fotos: todo va cifrado.
2. La aplicación lo ve como **carpetas normales** gracias a un montaje de rclone, con una **caché en el SSD** que guarda lo usado (en la práctica, todo el archivo cabe), para que vaya igual de rápido que ahora.
3. **Copia nocturna** del archivo a los discos USB, en claro, como segunda copia en casa.
4. Las **copias de la base de datos** también a esa cuenta, cifradas.
5. Avisos y un panel para saber que todo está al día, y un procedimiento de restauración probado.

Los vídeos subidos por la familia quedan para una fase posterior.

## Principios

- **Para el código de la aplicación casi nada cambia**: siguen siendo rutas locales (`/data/photos`, `/data/scans/processed`…). Lo que cambia es qué hay montado en ellas.
- **Nunca se escribe fuera del montaje**: si Drive no está montado, la aplicación no escribe en la carpeta vacía de debajo (ver «Salvaguardas»).
- **Cifrado de extremo a extremo** con `rclone crypt`, con nombres de ficheros y carpetas cifrados. Las contraseñas del cifrado viven en las variables del stack y en el gestor de contraseñas del administrador. **Sin ellas, Drive no sirve**; la copia nocturna en los discos (en claro) es la red de seguridad.
- **Nada se pierde de golpe**: lo que se borra en Drive va a la papelera de Drive (30 días), y la copia nocturna guarda aparte lo borrado durante 30 días.
- **Coste cero** mientras quepa en los 15 GB gratuitos de la cuenta; la aplicación avisa antes de llenarla.
- **Sin dependencias nuevas en la aplicación**: rclone ya está en la imagen del `worker`. Se añade un servicio con la imagen oficial de rclone.
- Ningún secreto en el repositorio ni en la base de datos; rclone se configura solo con variables `RCLONE_CONFIG_*` y `--config /dev/null`. Ningún servicio nuevo publica puertos.

## Qué vive dónde

| Contenido | Dónde vive | Copia nocturna en los discos |
|---|---|---|
| Fotos recortadas, versiones (restauradas, coloreadas), audios de historias | **Drive** (`/data/photos`) | Sí |
| Escaneos originales (`scans/processed`) y borrados (`scans/deleted`) | **Drive** | Sí |
| Miniaturas y vistas previas de escaneos | **SSD** (local) | No (se regeneran) |
| Subidas en curso (`scans/inbox`, `scans/incoming`, `scans/mobile`) | **SSD** (local) | No |
| Base de datos (volumen `pgdata`) | SSD | Por los volcados |
| Volcados de la base de datos (`/data/backups`) | SSD + `gcrypt:backups` | Sí |
| Vídeos de recuerdos generados (`/data/videos`) | SSD | Sí |
| Caché (`/data/cache`), caché del montaje | SSD | No |
| Exportación (`/data/export`: webs para la familia) | **SSD** | No (se regenera) |
| Modelos de IA (`/data/models`) | **SSD** | No (se descargan al desplegar) |
| Música de Navidrome | Discos USB (sin cambios: es de Navidrome) | No |

### Ningún paso del día a día toca los discos USB

Los **discos mecánicos solo se usan en la copia nocturna**. El camino de una foto nueva es siempre SSD → Drive:

```
Escáner / subida web / móvil
        │
        ▼
SSD: /data/scans/inbox (o incoming)        ← HOST_SCANS_DIR en el SSD
        │  el worker la procesa
        ▼
/data/photos y /data/scans/processed      ← montaje de Drive
        │  se escribe en la caché del montaje (SSD)
        ▼
Google Drive (cifrado), a los 10 s
        ⋮
04:00  copia nocturna SSD → discos USB    ← única escritura en los discos
```

Para ello, en la migración, **todas las carpetas del host de PhotoTag pasan al SSD** (por ejemplo, bajo `/var/lib/phototag`): `HOST_SCANS_DIR` (para `inbox`, `incoming` y `mobile`), `HOST_BACKUPS_DIR`, `HOST_VIDEOS_DIR`, `HOST_EXPORT_DIR`, `HOST_MODELS_DIR`, `HOST_STORAGE_CACHE_DIR` y `HOST_LOCAL_DIR`. Solo `HOST_LOCAL_COPY_DIR` apunta a los discos.

- **Exportación** (`/data/export`): ahí se generan las [webs para la familia](family-sites.md).
- **Modelos de IA** (~1,4 GB): se leen al cargar cada modelo. En el SSD, el `worker` no despierta los discos para restaurar o colorear. Si la IA local está apagada (`RESTORE_AI_ENABLED=false`), se pueden borrar.
- **Escaneos con `scans/processed` dentro del montaje y `scans/inbox` fuera**: `HOST_SCANS_DIR` es la carpeta local del SSD y el montaje de Drive se superpone en `processed` y `deleted`.

### Miniaturas y vistas previas, fuera de `/data/photos`

Hoy están dentro de `/data/photos` (`thumbs/`, `previews/`). Se piden constantemente y se regeneran, así que pasan a una carpeta local del SSD:

- Nuevas rutas configurables: `THUMBS_DIR` (por defecto `/data/local/thumbs`) y `PREVIEWS_DIR` (por defecto `/data/local/previews`), con un volumen local (`HOST_LOCAL_DIR`, por defecto un volumen Docker `phototag-local`) montado en `web` y `worker`.
- Todo el código que hoy construye esas rutas a partir de `PHOTOS_DIR` pasa a usar las nuevas.
- Comando **`python manage.py regenerate_thumbs [--missing]`** que rehace miniaturas y vistas previas desde los originales (si no existe ya uno equivalente). Se usa tras la migración y tras restaurar.

## El montaje

### Remotos de rclone

Configurados solo con variables, en el servicio `storage` y en el `worker`:

- `gdrive`: Drive de la **cuenta dedicada** (el mismo remoto que la copia externa, con el cliente y el token de la cuenta nueva), `scope=drive.file`.
- `gcrypt`: `crypt` sobre `gdrive:PhotoTag`, con `FILENAME_ENCRYPTION=standard`, `DIRECTORY_NAME_ENCRYPTION=true`, `PASSWORD` y `PASSWORD2` (con `rclone obscure`).

Dentro de `gcrypt:`:

```
archive/photos/…           lo que la aplicación ve en /data/photos
archive/scans/processed/…  /data/scans/processed
archive/scans/deleted/…    /data/scans/deleted
backups/…                  volcados de la base de datos
```

### Servicio `storage`

Nuevo servicio en `docker-compose.yml` con una imagen propia sobre la oficial `rclone/rclone` (versión fijada, `docker/storage.Dockerfile`), que monta `gcrypt:archive` en una carpeta del host y la comparte con `web` y `worker`:

- `rclone mount gcrypt:archive /mnt/phototag-archive/archive` (subcarpeta `archive` de la carpeta del host) con:
  - `--vfs-cache-mode full`, caché en el SSD (`HOST_STORAGE_CACHE_DIR`, montada en `/cache`), `--vfs-cache-max-size $STORAGE_CACHE_MAX_SIZE` (por defecto `25G`) y `--vfs-cache-max-age 8760h`: todo el archivo se queda en el SSD y las lecturas no van a internet;
  - `--vfs-write-back 10s`: lo escrito se sube a Drive a los 10 s; mientras, está seguro en la caché del SSD y se sube al reiniciar si se cortó;
  - `--dir-cache-time 8760h` con `--poll-interval 1m` (Drive avisa de cambios): los listados son instantáneos y se mantienen al día;
  - `--drive-use-trash=true` (lo borrado va a la papelera de Drive), `--tpslimit 8`, `--transfers 4`, `--allow-other`, `--uid`/`--gid` del usuario de la aplicación, `--umask 002`;
  - control remoto (`--rc --rc-addr :5572`, con usuario y contraseña de `STORAGE_RC_USER`/`STORAGE_RC_PASS`) solo en la red interna, para que el `worker` lea el estado (`vfs/stats`, `core/stats`). No se publica.
- Requisitos de Docker: `devices: [/dev/fuse]`, `cap_add: [SYS_ADMIN]`, `security_opt: [apparmor:unconfined]`, y el montaje del host con propagación `rshared`. `web` y `worker` montan esa carpeta del host (no la subcarpeta de Drive) con propagación `rslave` en `/data/drive` y leen el archivo en `/data/drive/archive` (`ARCHIVE_DIR`). Así reciben cada montaje y desmontaje de Drive sin reiniciarse: si montaran el FUSE mismo, al reiniciar `storage` se quedarían con el antiguo, muerto. La carpeta del host tiene que estar en un montaje compartido (en OMV, `/` lo es); no se hace un bind de la carpeta sobre sí misma, que duplicaría el montaje. `read_only` en `web` cubre la carpeta del host, no el FUSE que se monta después dentro.
- `restart: unless-stopped`, salida limpia con `fusermount -u` al parar.
- **Healthcheck**: la carpeta del host está montada en el contenedor con propagación compartida, lo más alto de `/mnt/phototag-archive/archive` es el FUSE de rclone y el fichero marcador `/mnt/phototag-archive/archive/.phototag-archive` (creado en la migración) existe y se lee. Así `storage` no queda *healthy* con Drive montado solo dentro del contenedor.
- **Montaje**: rclone monta en la subcarpeta `archive`, nunca sobre la carpeta del host. Al arrancar, al parar y tras salir rclone solo se desmonta si lo más alto de la subcarpeta es un FUSE (uno muerto de un contenedor anterior se desmonta y se anota en el log); si el bind del host no está, `storage` no monta Drive y sale con error. Los scripts están en `docker/storage-mount.sh` y `docker/storage-health.sh`, dentro de una imagen propia sobre la de rclone (`docker/storage.Dockerfile`). `web` y `worker` dependen de `storage` con `condition: service_healthy`.

En `web` y `worker`, `/data/photos`, `/data/scans/processed` y `/data/scans/deleted` pasan a ser subcarpetas de `/data/archive` (enlaces en la imagen o rutas configurables `PHOTOS_DIR`, `SCANS_PROCESSED_DIR`, `SCANS_DELETED_DIR`; el agente elige la forma más simple y la documenta).

> **Implementado** con rutas configurables: con `STORAGE_ENABLED=true`, `PHOTOS_DIR`, `SCANS_PROCESSED_DIR` y `SCANS_DELETED_DIR` pasan a ser `ARCHIVE_DIR/photos`, `ARCHIVE_DIR/scans/processed` y `ARCHIVE_DIR/scans/deleted` (`ARCHIVE_DIR=/data/drive/archive` en `docker-compose.yml`) (`phototag/settings.py`); cada una se puede fijar también con su variable. Con `STORAGE_ENABLED=false` siguen en `/data/photos` y `/data/scans/…` como antes. El servicio `storage` está en el perfil de Compose `storage` (`COMPOSE_PROFILES=storage`); `web` y `worker` dependen de él con `required: false`.

### Salvaguardas

- Al arrancar y antes de cada escritura en el archivo (guardar foto, versión, escaneo procesado, audio), la aplicación comprueba que existe el marcador `.phototag-archive` (con una caché de 30 s). Si falta, **no escribe**: el procesado de escaneos se pausa (se reintenta al volver), las subidas quedan en `inbox` y la vista de foto muestra «El archivo no está disponible ahora mismo». Se avisa a los superadmin.
- El `worker` comprueba el estado del montaje cada 5 minutos (`vfs/stats`): subidas pendientes, errores de subida, uso de la caché. Avisa si hay ficheros pendientes de subir durante más de 1 h o errores repetidos.
- Lectura sin internet: lo que está en la caché (todo, en la práctica) se sigue leyendo; lo nuevo se queda en la caché y se sube al volver la conexión. La aplicación no necesita saberlo.

## Copias de la base de datos

- Destino **`gcrypt:backups`** (`BACKUP_REMOTE=gcrypt:backups`), en la cuenta nueva y cifrado. El resto de la [copia externa](remote-backup.md) sigue igual. Los volcados locales siguen en el SSD (`/data/backups`).
- Las copias antiguas de la cuenta anterior se quedan donde están; la guía explica cuándo borrarlas.

## Copia nocturna en los discos

Comando **`python manage.py local_copy`** y tarea del `worker` cada noche a las `LOCAL_COPY_HOUR` (por defecto 04:00, después de la copia de la base de datos de las 03:00):

- `rsync -a --delete --backup --backup-dir=.trash/<fecha>` de `ARCHIVE_DIR` (fotos y escaneos), `/data/backups` y `/data/videos` a `/data/local-copy` (`HOST_LOCAL_COPY_DIR`, una carpeta de los discos USB), **en claro**.
- Lee de la caché del SSD (no descarga de Drive) y solo escribe lo que cambió: apenas toca los discos.
- Salvaguarda: si el marcador del archivo no está, o una carpeta de origen está vacía y su copia no, **no se copia nada** y se avisa (para no vaciar la copia por un montaje caído). Además, `--max-delete=$LOCAL_COPY_MAX_DELETE` (200).
- `.trash` se limpia: se borran las carpetas de más de `LOCAL_COPY_TRASH_DAYS` (30) días.
- Resultado en `LocalCopyRun` (inicio, fin, ficheros, bytes, error) y aviso si falla.
- Sin `HOST_LOCAL_COPY_DIR`, la tarea no hace nada (y Administración lo dice).

## Comprobaciones

- **Semanal** (`STORAGE_CHECK_WEEKDAY`, domingo 05:00): `rclone cryptcheck` de la copia en los discos (`/data/local-copy`) contra `gcrypt:archive`. Confirma que lo que hay en Drive se descifra y coincide con la copia de casa. Las diferencias se avisan.
- **Mensual**: `python manage.py storage_restore_test` descarga directamente de `gcrypt:archive` (sin pasar por el montaje) 20 ficheros al azar y el último volcado de `gcrypt:backups` a una carpeta temporal, los compara con los de la copia en los discos y comprueba el volcado con `pg_restore --list`. Resultado en Administración.
- **`python manage.py check_files [--deep]`**: recorre fotos, escaneos, versiones, historias y vídeos de la base de datos y comprueba que su fichero existe y se lee (y se decodifica, con `--deep`). Para después de la migración, de una restauración o como diagnóstico.

## Restaurar

Casos documentados en la guía, con comando **`python manage.py restore_archive --from drive|local [--only photos,scans,backups,videos] [--dry-run]`** (copia con `--ignore-existing`, nunca borra ni sobrescribe; al terminar, `check_files`):

| Qué falla | Qué se hace |
|---|---|
| El SSD (o el NAS entero) | Se reinstala, se despliega el stack con las mismas variables: el montaje vuelve a ver Drive y la caché se rellena sola. La base de datos, con `pg_restore` del último volcado de `gcrypt:backups`. `regenerate_thumbs --missing`. |
| La cuenta de Google (perdida, bloqueada) o las contraseñas del cifrado | Cuenta nueva y cifrado nuevo (guía), y `restore_archive --from local` sube a Drive la copia de los discos. |
| Los discos USB | Se cambian y la siguiente copia nocturna los rellena. |
| Un fichero borrado o estropeado por error | De la papelera de Drive (30 días) o de `.trash` de la copia en los discos (30 días). |

## Migración

Comando **`python manage.py storage_migrate`** (desde el `worker`, con el stack funcionando y el servicio `storage` aún sin usar por la aplicación):

1. `rclone copy` de las carpetas actuales (fotos sin miniaturas ni vistas previas, `scans/processed`, `scans/deleted`) a `gcrypt:archive`, con progreso en el log.
2. `rclone cryptcheck` de lo subido contra lo local: debe dar 0 diferencias.
3. Crea el marcador `.phototag-archive` en `gcrypt:archive`.
4. Copia miniaturas y vistas previas a la nueva carpeta local.

Después, en la guía: cambiar las variables y desplegar (la aplicación pasa a usar el montaje), `check_files`, primera `local_copy` hacia una carpeta **nueva** de los discos, y conservar las carpetas antiguas 30 días antes de borrarlas.

## Administración

La tarjeta «Copias de seguridad» pasa a **«Archivo y copias»** (superadmin). Es una pantalla propia (`/admin/archive/`, con las acciones de copia bajo esa ruta: `backups/now/`, `backups/check/`…), enlazada desde el bloque Sistema de la [portada de Administración](admin-home-redesign.md); sus botones vuelven a ella:

- **Archivo en Drive**: montado o no, ficheros pendientes de subir, errores de subida, última comprobación semanal y última prueba de restauración.
- **Espacio de la cuenta de Google** (`rclone about gdrive:`): usado de 15 GB (o del plan que tenga), con aviso al 80 % («pronto hará falta ampliar el plan») y al 95 %.
- **Caché del SSD**: usado del límite (`vfs/stats`) y espacio libre del SSD, con aviso a partir de `DISK_WARN_PERCENT` (85 %).
- **Copia de la base de datos**: como hoy.
- **Copia nocturna en los discos**: última, ficheros y estado.
- Botones: «Copiar a los discos ahora», «Comprobar conexión» (`backup_remote_check` para `gdrive` y `gcrypt`), «Probar restauración».

Avisos (a los superadmin, una vez por situación hasta que se resuelva; también como chips en «Requiere atención» de la portada de Administración): archivo sin montar, subidas pendientes más de 1 h o con errores, cuenta de Google al 80 % y al 95 %, SSD por encima del límite, copia nocturna fallida o sin hacer en 48 h, comprobación semanal con diferencias, prueba de restauración fallida.

## Variables de entorno

| Variable | Servicios | Defecto | Descripción |
|---|---|---|---|
| `STORAGE_ENABLED` | todos | `false` | Usar el archivo en Drive. Desactivado: carpetas locales como hasta ahora |
| `HOST_ARCHIVE_MOUNT` | `storage`, `web`, `worker` | (obligatoria si está activo) | Carpeta del host en cuya subcarpeta `archive` se monta Drive (p. ej. `/mnt/phototag-archive`) |
| `HOST_STORAGE_CACHE_DIR` | `storage` | (obligatoria si está activo) | Carpeta del SSD para la caché del montaje |
| `STORAGE_CACHE_MAX_SIZE` | `storage` | `25G` | Tamaño máximo de la caché |
| `STORAGE_RC_USER` / `STORAGE_RC_PASS` | `storage`, `worker` | — | Acceso al control remoto de rclone (red interna). **Secreta** |
| `HOST_LOCAL_DIR` | `web`, `worker` | volumen `phototag-local` | Miniaturas y vistas previas |
| `HOST_LOCAL_COPY_DIR` | `worker` | (vacía) | Carpeta de los discos para la copia nocturna |
| `LOCAL_COPY_HOUR` | `worker` | `4` | Hora de la copia nocturna |
| `LOCAL_COPY_TRASH_DAYS` | `worker` | `30` | Días que se guarda lo borrado en la copia |
| `LOCAL_COPY_MAX_DELETE` | `worker` | `200` | Máximo de borrados por copia |
| `STORAGE_CHECK_WEEKDAY` | `worker` | `6` | Día de la comprobación semanal (0 = lunes) |
| `DISK_WARN_PERCENT` | `worker` | `85` | Aviso de espacio del SSD |
| `RCLONE_CONFIG_GCRYPT_*` | `storage`, `worker` | — | `TYPE=crypt`, `REMOTE=gdrive:PhotoTag`, `FILENAME_ENCRYPTION=standard`, `DIRECTORY_NAME_ENCRYPTION=true`, `PASSWORD`, `PASSWORD2` (**secretas**) |
| `RCLONE_CONFIG_GDRIVE_*` | `storage`, `worker` | — | Como en la [copia externa](remote-backup.md), con la cuenta nueva |

Todas en `docker-compose.yml` (vacías por defecto) y en `.env.example` sin valores. Con `STORAGE_ENABLED=false` el servicio `storage` no arranca (perfil de Compose) y todo funciona como hoy.

> **Implementado**: el perfil se activa con `COMPOSE_PROFILES=storage` en las variables del stack. `HOST_ARCHIVE_MOUNT` tiene por defecto `/mnt/phototag-archive` y `HOST_STORAGE_CACHE_DIR` un volumen Docker, para que Compose pueda interpolar el fichero con todo desactivado.

## Puesta en marcha por fases

La implementación **no necesita la cuenta de Google**: los tests usan un rclone simulado, y con `STORAGE_ENABLED=false` (por defecto) el despliegue funciona como hoy. El orden es:

1. **Implementar y desplegar** con todo desactivado. Solo cambia de sitio lo local: miniaturas y vistas previas en `THUMBS_DIR`/`PREVIEWS_DIR` (`regenerate_thumbs --missing` o copia), y las carpetas del host al SSD si se quiere ya.
2. **Configurar la cuenta de Google** dedicada, el cliente OAuth, el token y las contraseñas del cifrado (guía, sección 9.2), y poner las variables en Portainer.
3. **Comprobar** con `backup_remote_check` (los remotos `gdrive` y `gcrypt` responden).
4. **Migrar** con `storage_migrate` (sube, comprueba y crea el marcador).
5. **Activar** `STORAGE_ENABLED=true` y `HOST_LOCAL_COPY_DIR`, desplegar y ejecutar `check_files` y la primera `local_copy`.

## Tests

Con el rclone simulado de los tests de la copia externa (script falso en el `PATH`) y carpetas temporales en lugar del montaje:

- Sin el marcador, ninguna escritura en el archivo: el procesado se pausa, la subida queda en `inbox`, la vista de foto muestra el aviso y se avisa una sola vez.
- Las miniaturas y vistas previas se escriben y se leen en `THUMBS_DIR`/`PREVIEWS_DIR`, nunca en el archivo; `regenerate_thumbs --missing` rehace las que faltan.
- `local_copy`: llama a `rsync` con `--delete`, `--backup-dir` y `--max-delete`; sin marcador o con un origen vacío y su copia llena, no copia nada y avisa; sin `HOST_LOCAL_COPY_DIR` no hace nada; limpia `.trash` de más de 30 días.
- `storage_migrate`: copia lo que toca (sin miniaturas), ejecuta `cryptcheck`, solo crea el marcador si no hay diferencias, y se puede repetir.
- `restore_archive` usa `copy --ignore-existing` (nunca `sync`), respeta `--only` y `--dry-run`, y termina con `check_files`.
- `check_files` detecta un fichero que falta y uno corrupto (`--deep`).
- `storage_restore_test`: éxito con ficheros iguales y fallo con uno distinto.
- Estado del montaje a partir de respuestas simuladas de `vfs/stats`: avisos por subidas pendientes y errores; avisos de espacio de la cuenta y del SSD en sus umbrales.
- Con `STORAGE_ENABLED=false`, todo como antes.
- Ningún secreto (`RCLONE_CONFIG_*`, `STORAGE_RC_*`) en logs, mensajes ni en Administración.
- Revisión visual de la pantalla «Archivo y copias» en 390 px y 1440 px.
- Prueba manual en el NAS (en el PR): montaje, subida de un escaneo, lectura con la red cortada, reinicio del `storage` con subidas pendientes.

## Criterios de aceptación

1. Tras la migración, PhotoTag funciona igual de rápido, `check_files` no encuentra nada que falte y en Drive solo se ven nombres cifrados.
1b. Durante el día (escanear, subir, procesar, restaurar, colorear, ver fotos), los discos USB no reciben ninguna lectura ni escritura de PhotoTag; solo la copia de las 04:00 los usa.
2. Un escaneo nuevo está en Drive en segundos y en los discos a la mañana siguiente.
3. Con internet cortado, las fotos se siguen viendo; lo que se sube mientras, llega a Drive al volver la conexión.
4. Si el montaje no está, la aplicación no escribe nada fuera de él y avisa; la copia nocturna no vacía los discos.
5. Con un SSD nuevo, siguiendo la guía, PhotoTag vuelve a estar como estaba.
6. Administración muestra el espacio de la cuenta de Google y avisa antes de llenarla.

## Fuera de alcance

- Vídeos subidos por la familia.
- Otros proveedores (el diseño con rclone lo permite cambiando las variables del remoto).
- Limpieza de Docker en el host (tarea del sistema, en la guía).

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `remote-backup.md`: destino `gcrypt:backups` en la cuenta dedicada.
- `scanner.md`, `restore.md`, `colorize.md`, `voice-stories.md`: las miniaturas y vistas previas en `THUMBS_DIR`/`PREVIEWS_DIR`.
- `administration.md`: la pantalla «Archivo y copias».
- `security.md`: el cifrado, dónde viven sus contraseñas, el servicio `storage` (privilegios de FUSE, sin puertos publicados) y el control remoto solo en la red interna.
- `docs/deployment.md`: sección 9.2 con la guía, el servicio `storage` y las variables nuevas.
