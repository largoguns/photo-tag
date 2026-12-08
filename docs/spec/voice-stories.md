# Historias contadas

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).

## Objetivo

Lo que más se pierde de una foto antigua no es quién sale ni cuándo, sino **qué pasó**: «ese día se nos rompió el coche volviendo de la Feria». Quien mejor lo sabe suelen ser los mayores, a los que les cuesta más escribir que hablar.

Cualquier usuario puede **contar la historia de una foto con su voz** (o escribiéndola), y la familia puede escucharla desde la foto y desde la ficha de las personas que aparecen en ella.

## Conceptos

- Una **historia** es una grabación de voz (y opcionalmente un texto) asociada a una foto, con su autor y su fecha.
- Una foto puede tener varias historias, de distintas personas o de la misma.
- Las historias **no se votan**: son el testimonio de quien las cuenta. Solo las puede borrar su autor o un administrador.
- Una historia puede **mencionar personas** del catálogo (las que salen en la foto u otras), para que aparezca también en su ficha.

## Modelo de datos

**`PhotoStory`** (app `catalog`):

| Campo | Descripción |
|---|---|
| `photo` | Foto (`CASCADE`) |
| `author` | Usuario que la grabó (`SET_NULL`) |
| `told_by` | Persona del catálogo que la cuenta, si no es el propio usuario (opcional; ver «Grabar para otra persona») |
| `audio_key` | Clave del fichero de audio procesado (vacía si solo es texto) |
| `incoming_name` | Fichero recibido que espera al `worker` en la carpeta de entrada (se conserva si falla, para reintentar) |
| `duration_seconds` | Duración |
| `text` | Texto opcional (resumen, o la historia escrita si no hay audio) |
| `persons` | Personas mencionadas (M2M) |
| `status` | `processing`, `ready`, `failed` (con `error`, el motivo) |
| `created_at`, `updated_at`, `ready_at` | Fechas (`ready_at`: cuándo quedó lista, para los avisos) |

## Grabar

En la vista de foto (edición, panel **«Historias»**; modo vista, en la información), botón **«Contar su historia»**, que abre una hoja (inferior en móvil, centrada en escritorio):

1. **Grabar**: botón grande de micrófono. Se graba con `MediaRecorder` (Opus en WebM en Chrome y Android; AAC en MP4 en Safari e iOS). Mientras graba: tiempo transcurrido, nivel de voz y botón grande de parar. Duración máxima `STORY_MAX_SECONDS` (por defecto 600, 10 minutos), con aviso al quedar un minuto; al llegar al máximo se para sola.
2. **Escuchar y decidir**: reproducir lo grabado, **«Volver a grabar»** o **«Guardar»**.
3. **Opcional**: texto breve («De qué va», hasta 500 caracteres) y **personas mencionadas** (por defecto, las que salen en la foto con persona aceptada, que se pueden quitar; se pueden añadir otras con el autocompletado de nombres, solo personas ya existentes).
4. También se puede **escribir la historia sin grabar** (modo «Escribir», texto hasta 5.000 caracteres).

Detalles:

- Se pide permiso de micrófono solo al pulsar «Grabar». Si se deniega o el navegador no lo admite, se explica y se ofrece escribirla o **subir un fichero de audio** (`accept="audio/*"`), útil para grabaciones hechas con otra app.
- Mientras se graba, la pantalla no se bloquea (Wake Lock si está disponible).
- Si se cierra la hoja (botón, «Cancelar» o Escape) con una grabación o un texto sin guardar, se pide confirmación.
- Botones de al menos 56 px (el de grabar, 96 px), pensados para personas mayores.

### Grabar para otra persona

Caso típico: el nieto graba con su móvil a la abuela, que no tiene usuario. En la hoja, **«¿Quién la cuenta?»**: «Yo» (por defecto) u «Otra persona» del catálogo. La historia queda como «Contada por Carmen · grabada por Adrian».

## Procesado y almacenamiento

- `web` recibe el audio (límite de tamaño `STORY_MAX_UPLOAD_MB`, por defecto 30; acepta `audio/*` y los contenedores de vídeo que usan los navegadores al grabar audio) y lo deja en `/data/scans/incoming/stories/`, una carpeta del volumen de escaneos montada con escritura en `web` (como `inbox`). La historia queda en `processing`.
- El `worker` (cada `ROTATION_POLL_SECONDS`) la convierte con ffmpeg a **AAC en M4A, mono, 64 kbps**, recorta silencios al principio y al final (`silenceremove`), normaliza el volumen (`loudnorm`) y la limita a `STORY_MAX_SECONDS`. La guarda en el volumen de fotos (el [archivo en Drive](drive-storage.md), si está activado) como `stories/<uuid>.m4a`, borra el fichero de entrada y pasa la historia a `ready`. Si falla (o no queda sonido tras quitar los silencios), `failed` con el motivo, conservando la entrada: el autor o un administrador puede **reintentar** o borrarla.
- El audio se sirve con una vista que **exige sesión** y admite peticiones por rangos (para poder avanzar en la reproducción), nunca como estático público.
- Borrar una historia (o su foto) borra su audio mediante `FileCleanup` (tipo `story`) y su entrada pendiente.

## Escuchar

- **Vista de foto**: sección «Historias (N)», una tarjeta por historia: quién la cuenta (y quién la grabó, si es distinto), fecha, duración, texto y chips de personas mencionadas, con un reproductor propio (play/pausa de 56 px, barra de progreso con arrastre, velocidad 1× / 1,25× / 1,5×). Quien la grabó (o un administrador) la ve también mientras se procesa o si falló. En el [modo vista inmersivo](screens.md), un indicador en la barra superior (micrófono y número) que abre la información en la sección de historias; un enlace a la foto con `#stories` la abre igual.
- **Ficha de persona**: sección **«Historias»** con las historias que la mencionan o que cuenta, con la miniatura de su foto.
- **Galería**: filtro **«Con historias»** y un pequeño icono de micrófono en las miniaturas de fotos con historias.
- **Inicio**: tarjeta «Historias recientes» con las últimas 3.
- Solo se reproduce una historia a la vez en la página.

## Editar y borrar

- El autor puede editar el texto y las personas mencionadas, y borrar la historia (con confirmación). Un administrador puede editar o borrar cualquiera.
- El audio no se edita: para cambiarlo, se borra y se graba otra.
- Si una persona mencionada (o quien la cuenta) se fusiona con otra, pasa a la persona resultante. Las personas vetadas por quien mira ([vetar personas](vetoes.md)) no aparecen en los chips, pero la historia sí.

## Avisos, puntos y auditoría

- **Aviso** (preferencia «Historias nuevas», activada por defecto): resumen agrupado como el de preguntas. Si las historias nuevas las cuenta una sola persona, «Carmen ha contado 2 historias nuevas»; si son de varias, «3 historias nuevas sobre las fotos». Abre la foto de la primera, en sus historias. Nunca a su autor, ni con el nombre de una persona que quien lo recibe ha vetado.
- **Puntos**: +10 por historia con audio de al menos 20 s o texto de al menos 200 caracteres, como mucho una vez por foto y usuario; se retiran si ya no le queda ninguna que cumpla. Logro «Cuentacuentos» (10 historias).
- **Auditoría**: `story.create`, `story.edit`, `story.delete`.

## Exportación

En la exportación a Immich, el texto de las historias (no el audio) se añade a `dc:Description` tras la descripción de los eventos, separado por « · », con «Historia de <nombre>:». Crear, editar o borrar una historia marca la foto para volver a exportarse. Se puede desactivar con `STORY_EXPORT_TEXT=false`.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `STORY_MAX_SECONDS` | `600` | Duración máxima de una grabación |
| `STORY_MAX_UPLOAD_MB` | `30` | Tamaño máximo del audio subido |
| `STORY_EXPORT_TEXT` | `true` | Incluir el texto de las historias en la exportación |

Volumen nuevo en `web`: `${HOST_SCANS_DIR}/incoming:/data/scans/incoming` con escritura (la carpeta se crea antes con el propietario de las demás). El `worker` ya ve toda la carpeta de escaneos.

## Tests

- Subida: audio aceptado y en `processing`; tamaño excesivo, fichero que no es audio y texto demasiado largo rechazados; sin sesión, rechazado.
- Procesado: con un audio sintético (tono entre silencios), el `worker` produce un M4A mono con la duración recortada (comprobado con `ffprobe`) y borra la entrada; un fichero corrupto deja la historia en `failed`, con la entrada guardada para reintentar.
- Historia solo de texto sin audio; «Contada por» otra persona; personas mencionadas por defecto y elegidas, y en la ficha de persona; vetadas fuera de los chips; fusión de personas.
- Permisos: editar y borrar solo autor o administrador; el audio exige sesión y admite rangos.
- Filtro «Con historias» de la galería, icono e Inicio.
- Avisos agrupados (nunca al autor), puntos con mínimos, una vez por foto, logro y retirada al borrar.
- Exportación: texto en `dc:Description`, y nada con `STORY_EXPORT_TEXT=false`.
- Revisión visual de la hoja de grabación y del reproductor en 390 px y 1440 px.

## Criterios de aceptación

1. Desde el móvil, en dos toques, se graba una historia sobre una foto y se puede escuchar antes de guardarla.
2. Al poco de guardarla, cualquiera de la familia la escucha desde la foto y desde la ficha de las personas mencionadas.
3. Se puede grabar a la abuela con el móvil de un nieto y queda como «Contada por» ella.
4. Sin micrófono, se puede escribir la historia o subir un audio.
5. Las historias nuevas llegan como aviso agrupado.
6. Funciona en Android, iOS y escritorio, y los audios no son accesibles sin sesión.

## Fuera de alcance

- Transcripción automática de la voz a texto (posible más adelante con un modelo local ligero, por ejemplo `whisper.cpp`, como tarea nocturna).
- Incluir el audio de las historias en los vídeos de recuerdos.
- Comentarios o respuestas a una historia.
