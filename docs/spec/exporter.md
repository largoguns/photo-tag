# Exportación a Immich (app `exporter`)

- Tarea manual (botón en administración) y opcionalmente periódica.
- Exporta solo fotos en estado `cataloged` cuya catalogación haya cambiado desde la última exportación.
- Por cada foto escribe en `/data/export/<año o "sin-fecha">/`:
  - La imagen JPG: la original o, con `RESTORE_EXPORT=true`, su [versión restaurada](restore.md#exportación-a-immich) si la tiene. Crear, regenerar o borrar la restaurada cuenta entonces como cambio de catalogación.
  - Un sidecar `<fichero>.jpg.xmp` con:
    - **Regiones de cara** en formato MWG (`mwg-rs:Regions`), con `mwg-rs:Name` = nombre a mostrar de la persona (sin honorífico, [honorífico y apodos](people.md#honorífico-y-apodos)) y `mwg-rs:Type` = `Face`, o `Pet` si es una mascota ([mascotas](people.md#mascotas)). Coordenadas **normalizadas (0–1) y centradas** (`stArea:x` y `stArea:y` son el centro), junto con `mwg-rs:AppliedToDimensions`.
    - `dc:subject` y `digiKam:TagsList` con **cada evento** de la foto (por ejemplo, `Eventos/Boda`) y su descripción libre; `dc:Description` une las descripciones con « · » ([varios eventos por foto](multiple-events.md)). Añadir, cambiar o quitar un evento cuenta como cambio de catalogación.
    - La ubicación aceptada en `Iptc4xmpCore:Location` y como etiqueta `Ubicaciones/<nombre>` en `dc:subject` y `digiKam:TagsList`. Aceptar otra ubicación, renombrarla o fusionarla cuenta como cambio de catalogación.
    - `exif:DateTimeOriginal` cuando la fecha aceptada tenga precisión suficiente. Si es solo un año, usar el 1 de enero de ese año y añadir la etiqueta `Fecha/aproximada`.
- Las [webs para la familia](family-sites.md) se escriben aparte, en **`/data/export/webs/`** (una carpeta y un ZIP por web), y **Immich no debe importarlas**: si su biblioteca externa apunta a `/data/export`, hay que añadir `**/webs/**` a sus patrones de exclusión (guía de despliegue, apartado 7).
- Immich debe tener `/data/export` montado como **biblioteca externa** y activada la importación de caras desde metadatos (Administración → Ajustes de metadatos). Debe documentarse en el README.
- Limitación conocida de Immich: las fotos con caras en metadatos no pasan por su detección facial automática. Es el comportamiento deseado.
