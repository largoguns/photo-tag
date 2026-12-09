# Copia externa de la base de datos (Google Drive)

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).
> La guía para autorizar Google Drive está en la sección 9 de [docs/deployment.md](../deployment.md); las variables, en [despliegue](deploy.md).
> Con el [archivo en Google Drive](drive-storage.md), el destino pasa a ser **`gcrypt:backups`**, cifrado y en la cuenta de Google dedicada (`BACKUP_REMOTE=gcrypt:backups`); la tarjeta pasa a ser la pantalla «Archivo y copias» (`/admin/archive/`, solo superadmin, enlazada desde la [portada de Administración](admin-home-redesign.md); sus botones vuelven a ella), y «Probar conexión» se llama «Comprobar conexión» y comprueba también los remotos `gdrive` y `gcrypt`. Las copias de la cuenta anterior se quedan donde estaban.

## Objetivo

El `worker` hace cada día a las 03:00 un volcado de PostgreSQL en `/data/backups` y conserva 14 días (`exporter/services/backup.py`). Esas copias viven en los mismos discos del NAS que la base de datos: si los discos fallan, se pierden las dos.

Después de cada volcado, el `worker` **sube una copia fuera del NAS**, a **Google Drive**, y allí se guardan siempre **las dos últimas** (la actual y la anterior). Las copias locales siguen igual: 14 días.

## Principios

- **Agnóstico del destino**: la subida se hace con **rclone**, configurado solo con variables de entorno. Google Drive es el destino inicial, pero cambiarlo por otro que soporte rclone (OneDrive, R2, B2…) no requiere cambios de código.
- **Sin cifrado**: los volcados se suben tal cual (decisión del propietario).
- **Nunca se borra antes de tener la nueva**: la copia anterior en Drive solo se borra después de comprobar que la nueva ha llegado entera.
- **Un fallo de la copia externa no rompe la local**: si la subida falla, el volcado local queda igual y se avisa.
- **Desactivada por defecto**: mientras `BACKUP_REMOTE_ENABLED` no esté activa (o `BACKUP_REMOTE` esté vacía), solo se hacen las copias locales, como antes. Así se puede dejar el destino configurado y probado con `backup_remote_check` antes de encender la subida.

## Funcionamiento

1. `backup_database()` hace el volcado local como siempre.
2. Si `BACKUP_REMOTE_ENABLED` está activa y hay `BACKUP_REMOTE`, sube el fichero recién creado:
   - `rclone copyto <volcado> <BACKUP_REMOTE>/<nombre>` con tiempo máximo `BACKUP_REMOTE_TIMEOUT_SECONDS`.
   - Comprueba con `rclone lsjson` que el fichero existe en el destino con el mismo tamaño.
   - Si falla, **reintenta una vez** a los 5 minutos.
3. Si la subida se ha comprobado, aplica la retención remota:
   - Lista con `rclone lsf --files-only` los ficheros del destino que siguen el patrón `phototag-AAAAMMDD-HHMMSS.dump` (nunca toca otros ficheros de esa carpeta).
   - Los ordena por nombre (la marca de tiempo del nombre) y borra con `rclone deletefile` todos salvo los `BACKUP_REMOTE_KEEP` más recientes (por defecto 2).
   - Si falla el borrado, la copia nueva sigue contando como correcta y se anota el error.
4. Registra el resultado (ver «Estado y avisos»).

Detalles:

- rclone se ejecuta con `subprocess`, sin shell, y con `--config /dev/null` para que **solo** use la configuración de las variables `RCLONE_CONFIG_*` (sin fichero de configuración en el contenedor).
- La salida de rclone se registra en el log del `worker` sin incluir el token ni ninguna variable `RCLONE_CONFIG_*`.
- El `worker` ya tiene salida a internet por la red `egress`; no hace falta cambiar las redes.
- La lógica va en `exporter/services/remote_backup.py`; `backup.py` la llama al terminar el volcado.

## Estado y avisos

- **Modelo `BackupRun`** (app `exporter`): fecha, origen (programada, pedida desde la web o comando), fichero, tamaño, resultado local (`ok`/`failed`), resultado remoto (`ok`, `failed`, `skipped` si la copia externa está desactivada), destino y número de copias que quedan en él, número de intentos, ficheros remotos borrados y mensaje de error (recortado y sin secretos). Se conservan los 60 últimos. El servicio `web` no recibe las variables de rclone: lo que muestra Administración sale de aquí.
- **Administración** (portada, visible para administradores y superadmin), tarjeta **«Copias de seguridad»**:
  - última copia local (fecha y tamaño);
  - última copia externa correcta, con el destino (`BACKUP_REMOTE`) y cuántas hay allí;
  - aviso destacado si la última copia externa falló o si la última correcta tiene más de 48 h;
  - botón **«Hacer copia ahora»** (solo superadmin, con confirmación), que encola en el `worker` lo mismo que el proceso nocturno, y botón **«Probar conexión»** (administradores), que hace la comprobación de `backup_remote_check` y muestra su resultado.
  - Los dos botones crean una petición (`BackupRequest`) que ejecuta el `worker`, el único con rclone configurado; mientras hay una pendiente, la tarjeta se actualiza sola.
- **Aviso push** a los superadmin con avisos activados ([notificaciones](notifications.md)) cuando la copia externa falla tras el reintento: «La copia de seguridad externa ha fallado», que abre la pantalla «Archivo y copias». Inmediato, como mucho uno al día y respetando las horas de silencio (la copia nocturna cae dentro de ellas: el aviso sale al terminar). Sin preferencia nueva.
- Queda en la [auditoría](administration.md): `backup.manual` (copia pedida desde la web) y `backup.remote_failed`.

## Comandos

- `python manage.py backup_db`: hace el volcado y además sube la copia si la copia externa está activada. Opción `--remote-only` para subir el volcado local más reciente sin hacer uno nuevo.
- `python manage.py backup_remote_check`: comprueba la configuración sin tocar las copias, también con `BACKUP_REMOTE_ENABLED` desactivada: escribe un fichero de prueba pequeño en `<BACKUP_REMOTE>/.phototag-check`, lo lee, lo borra, lista las copias que hay y muestra un resultado claro («Conexión correcta: 2 copias en gdrive:PhotoTag/backups») o el error comprensible (token caducado o revocado, carpeta inaccesible, sin conexión, destino sin configurar).

## Variables de entorno (servicio `worker`)

| Variable | Defecto | Descripción |
|---|---|---|
| `BACKUP_REMOTE_ENABLED` | `false` | Activa la subida. Desactivada = solo copias locales, aunque el destino esté configurado |
| `BACKUP_REMOTE` | (vacía) | Destino de rclone, p. ej. `gdrive:PhotoTag/backups`. Vacía = sin copia externa |
| `BACKUP_REMOTE_KEEP` | `2` | Copias que se conservan en el destino |
| `BACKUP_REMOTE_TIMEOUT_SECONDS` | `600` | Tiempo máximo de cada subida |
| `RCLONE_CONFIG_GDRIVE_TYPE` | — | `drive` |
| `RCLONE_CONFIG_GDRIVE_SCOPE` | — | `drive.file` (rclone solo ve lo que él mismo crea) |
| `RCLONE_CONFIG_GDRIVE_TOKEN` | — | Token de Google (JSON en una línea). **Secreto** |

El nombre del remoto (`GDRIVE`) es el que se usa en `BACKUP_REMOTE` (`gdrive:`). Están en el bloque `environment` del `worker` en `docker-compose.yml` (vacías por defecto) y en `.env.example` sin valores. Los secretos van solo en Portainer.

## Dependencias

- **rclone** en la imagen Docker (paquete `rclone` de Debian en la etapa final del Dockerfile). Sin dependencias Python nuevas.

## Autorizar Google Drive

Se hace una sola vez, en un ordenador con navegador: guía paso a paso en la sección 9 de [docs/deployment.md](../deployment.md), con la renovación del token, el uso de un `client_id` propio y cómo restaurar desde Drive.

## Tests

Con un rclone simulado (un script falso en el `PATH` de los tests que registra las llamadas y simula éxitos, fallos y listados), sin red:

- Sin `BACKUP_REMOTE`, no se llama a rclone y el resultado remoto es `skipped`.
- Subida correcta: se comprueba el tamaño, se borran solo los ficheros del patrón más antiguos que los 2 últimos y los demás ficheros de la carpeta no se tocan.
- Con menos de 2 copias en el destino, no se borra nada.
- Subida fallida: no se borra nada en el destino, se reintenta una vez, el volcado local se conserva, `BackupRun` registra el error y se envía un aviso a los superadmin (uno al día como mucho).
- Tamaño distinto tras subir: cuenta como fallo y no se borra nada.
- Los mensajes de error y los logs no contienen el token.
- `backup_remote_check`: resultado correcto y mensajes de error comprensibles.
- `backup_db --remote-only` sube el volcado local más reciente.
- Pantalla «Archivo y copias»: aviso si falló o si la última correcta tiene más de 48 h; «Hacer copia ahora» solo para superadmin.

## Criterios de aceptación

1. Con Drive configurado, cada noche aparece la copia nueva en `PhotoTag/backups` y en Drive quedan siempre las dos más recientes.
2. En el NAS siguen las copias de los últimos 14 días.
3. Si Drive no responde o el token se revoca, la copia local se hace igual, la copia anterior de Drive no se borra y el superadmin recibe un aviso.
4. Administración muestra cuándo se hizo la última copia externa correcta.
5. Sin `BACKUP_REMOTE_ENABLED` (o sin `BACKUP_REMOTE`), todo funciona como antes: solo copias locales.
6. Cambiar Drive por otro destino de rclone solo requiere cambiar variables de entorno.

## Fuera de alcance

- Copiar a Drive los escaneos originales, las fotos o los vídeos.
- Cifrar las copias.
- Varios destinos externos a la vez.
- Restaurar desde la web.
