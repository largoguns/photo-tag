# Música etiquetada para los vídeos (importador de Jamendo)

> Especificación de funcionalidad. Complementa a [vídeos de recuerdos](videos.md), sección 10 (música desde Navidrome).
> La puesta en marcha (carpeta de música y Client ID de Jamendo) está en la sección 7e de [docs/deployment.md](../deployment.md).

## Objetivo

La música de los vídeos sale de playlists de Navidrome: la general («PhotoTag»), las de etiqueta («PhotoTag – Navidad») y la de compartir. Pero la biblioteca del propietario es rock y metal: no hay música adecuada para cumpleaños, Navidad o la Feria, y elegir canción era buscar por título sin saber qué tono tiene.

1. **Conseguir música adecuada y legal**: un **importador** que descarga canciones con licencia Creative Commons de **Jamendo**, buscando por etiquetas (feliz, emotiva, fiesta, Navidad, chill out, flamenco…), y las deja en una carpeta que lee Navidrome.
2. **Etiquetarlas** para buscar y elegir por etiqueta (emotivo, alegre, festivo, Navidad, sevillanas, chill out), y que la música automática de cada vídeo encaje con su evento.

Decisiones del propietario:

- **Las etiquetas son playlists de Navidrome**: una por etiqueta; una canción puede estar en varias. Se revisan y corrigen como cualquier playlist.
- **El etiquetado es automático**: las etiquetas salen de las propias etiquetas de Jamendo, sin analizar el audio.

## Etiquetas y playlists

### Una etiqueta = una playlist

- Toda playlist llamada `<NAVIDROME_PLAYLIST> – <etiqueta>` (con raya o guion, sin distinguir mayúsculas) es una **etiqueta**: «PhotoTag – Emotivo», «PhotoTag – Sevillanas».
- **Generaliza** las playlists por tipo de evento de antes: «PhotoTag – Navidad» sigue funcionando igual y además es la etiqueta «Navidad».
- PhotoTag crea las playlists de las etiquetas que no existan (ver «Escritura en Navidrome») y reconoce también las creadas a mano.

### Catálogo de etiquetas

Modelo **`MusicTag`** (app `videos`), editable en Administración → Música:

| Campo | Descripción |
|---|---|
| `name` | Nombre de la etiqueta y de su playlist («Sevillanas»). Único |
| `name_en` | Nombre en inglés para la interfaz (opcional) |
| `jamendo_tags` | Etiquetas de Jamendo que la alimentan (lista) |
| `jamendo_search` | Texto libre que se busca además por nombre en Jamendo (opcional) |
| `instrumental_only` | Importar solo instrumentales para esta etiqueta |
| `target` | Canciones que se quieren tener en esta etiqueta |
| `order`, `active` | Orden en los filtros y si se ofrece |

Guarda además dónde se quedó cada búsqueda en Jamendo (para «Buscar más») y el id de su playlist en Navidrome (para renombrarla si cambia el nombre).

Etiquetas iniciales (migración de datos):

| Etiqueta | Etiquetas de Jamendo | Búsqueda | Instrumental | Objetivo |
|---|---|---|---|---|
| Emotivo | emotional, sad, melancholic, romantic | — | no | 40 |
| Alegre | happy, positive, upbeat, fun | — | no | 40 |
| Festivo | party, energetic, dance | — | no | 40 |
| Chill out | chillout, relaxing, lounge, calm | — | sí | 40 |
| Navidad | christmas | — | no | 40 |
| Sevillanas | flamenco | sevillanas | no | 20 |

Las etiquetas exactas de Jamendo se comprueban con `jamendo_check` y se ajustan desde Administración si alguna no devuelve nada.

### Tipos de evento ↔ etiquetas

Cada tipo de evento tiene **etiquetas de música** por orden de preferencia (`EventTypeMusicTag`), editables en Administración → Tipos de evento («Etiquetas de música», separadas por comas). Valores iniciales, solo para los tipos que existan:

| Tipo de evento | Etiquetas |
|---|---|
| Navidad | Navidad |
| Feria | Sevillanas, Festivo |
| Vacaciones | Chill out, Alegre |
| Cumpleaños | Alegre, Festivo |
| Boda | Emotivo, Festivo |
| Comunión, Bautizo | Emotivo |

Un tipo con una etiqueta de su mismo nombre (Navidad) se vincula a ella. Un tipo sin etiquetas usa la playlist con su nombre, como antes, y si no la hay, la general. Los vídeos de una persona usan **Emotivo** (`VIDEO_PERSON_MUSIC_TAGS`, configurable).

## Importador de Jamendo

### API

- **Jamendo API v3** (`https://api.jamendo.com/v3.0/tracks/`), con un `client_id` gratuito. Respetar sus [condiciones de uso](https://devportal.jamendo.com/api_terms_of_use) (uso no comercial) y sus límites de peticiones.
- Por cada etiqueta, búsquedas con `fuzzytags=<sus etiquetas de Jamendo>` (cualquiera de ellas) y, si tiene `jamendo_search`, otra con `search=<texto>`. Parámetros: `format=json`, `limit=50`, `offset` para paginar, `order=popularity_total` (lo más escuchado primero), `include=musicinfo licenses`, `audiodlformat=mp32`, y `vocalinstrumental=instrumental` si la etiqueta es solo instrumental.
- Cliente en `videos/services/jamendo.py` con la biblioteca estándar (`urllib`), como el de Subsonic. El Client ID nunca aparece en logs ni en mensajes de error.

### Qué se importa

Una canción se importa solo si:

- **Se puede descargar**: `audiodownload_allowed` es verdadero y `audiodownload` no está vacío.
- **La licencia sirve para vídeos**: se lee de `license_ccurl`. Se aceptan CC0, CC BY, CC BY-SA, CC BY-NC y CC BY-NC-SA (configurable, `MUSIC_IMPORT_LICENSES`). **Nunca ND** («sin obras derivadas»): sincronizar música con imágenes es una obra derivada.
- **Dura** entre 60 s y 8 min.
- **No se ha importado ya** (por su id de Jamendo) y **no ha sido eliminada** antes.
- **Cabe**: no supera el máximo de espacio de la música importada (`MUSIC_IMPORT_MAX_BYTES`, por defecto 5 GB). En la vista previa se estima el tamaño por la duración; al descargar, la descarga se corta si no cabe.

### Etiquetas de cada canción

Una canción recibe **todas** las etiquetas activas de PhotoTag cuyas `jamendo_tags` coincidan con sus etiquetas en Jamendo (`musicinfo.tags`: géneros, instrumentos y etiquetas libres), además de la de la búsqueda que la encontró. Así una canción *happy* + *party* entra en Alegre y en Festivo.

### Descarga y ficheros

- El `worker` las descarga de una en una, con una pausa entre descargas (`MUSIC_IMPORT_DELAY_SECONDS`, por defecto 2), a una carpeta temporal y, si llegan enteras, las mueve a la carpeta de música:

  ```
  /data/music/Jamendo/<Artista>/<Artista> - <Título> [<id de Jamendo>].mp3
  ```

  Nombres saneados (sin caracteres problemáticos, longitud limitada). Una descarga cortada no deja ficheros.
- Con ffmpeg (sin recodificar, `-c copy`) se escriben las etiquetas del fichero: título, artista, álbum, año, género, y en el **comentario** la licencia y el origen («CC BY-SA 4.0 · https://creativecommons.org/… · Jamendo <id>»). Los créditos del vídeo leen la licencia del comentario ([vídeos](videos.md), 10.4) y la muestran para toda la música importada, porque las licencias BY obligan a citar al autor.
- **Nunca se borra un fichero automáticamente**: solo al eliminar una canción desde Administración.

### Carpetas de etiqueta (música de otras fuentes)

Para lo que no esté en Jamendo (por ejemplo, sevillanas de otra fuente gratuita), basta con copiar los ficheros en:

```
/data/music/Etiquetas/<etiqueta>/…
```

Cada noche (04:30) el `worker` busca ficheros nuevos ahí y los añade a la playlist de esa etiqueta (crea la etiqueta y su playlist si no existen). La licencia es responsabilidad de quien los copia; si el comentario del fichero la incluye, sale en los créditos.

### Enlazar con Navidrome

Navidrome tiene que haber escaneado los ficheros antes de poder añadirlos a una playlist:

- Al terminar un lote o encontrar ficheros nuevos en las carpetas de etiqueta, si el usuario de PhotoTag tiene permiso, se pide un escaneo (`startScan`); si no (no es administrador), se espera al escaneo periódico o a la vigilancia de carpetas de Navidrome.
- Cada canción queda en estado **«esperando a Navidrome»** hasta encontrarla: el `worker` lee título, artista y duración del propio fichero (con `ffprobe`) y busca con `search3` la canción con el mismo título y artista (sin tildes ni mayúsculas) y una duración de ±2 s. Lo intenta cada 15 minutos durante `NAVIDROME_SCAN_WAIT_HOURS` (por defecto 24); si no aparece, queda con error visible en Administración.
- Encontrada, se guarda su id de Navidrome y se añade a la playlist general y a las de sus etiquetas (y a la de compartir, si está configurada y la licencia no es NC).

### Lotes

- **Importar música**: desde Administración → Música:
  1. **Vista previa**: por cada etiqueta por debajo de su objetivo, la lista de candidatas (título, artista, duración, licencia, etiquetas, enlace a Jamendo y escucha previa con el `audio` de streaming de Jamendo, desde el navegador), con el tamaño total estimado. La busca el servicio `web` al pulsar el botón.
  2. Se pueden desmarcar canciones antes de confirmar (las desmarcadas se olvidan; no se rechazan).
  3. Al confirmar, el `worker` descarga en segundo plano, con el progreso a la vista («23 de 220 canciones») y la posibilidad de pausar y reanudar.
- **Buscar más**: repite la búsqueda desde donde se quedó (`offset`) para las etiquetas por debajo de su objetivo, también con vista previa.
- No hay importación automática nocturna desde Jamendo: siempre la lanza un administrador. Lo nocturno son solo las carpetas de etiqueta y el enlace con Navidrome.
- No compite con los vídeos: si hay una tarea de vídeo en marcha, la descarga espera a que termine.

### Modelos

- **`MusicImport`**: un lote (vista previa, en cola, descargando, en pausa, terminado o descartado), quién lo pidió y fechas.
- **`ImportedSong`**: origen (`jamendo` o `folder`), id de Jamendo (único si existe), id de Navidrome, lote, título, artista, álbum, año, duración, licencia (URL y nombre corto), etiquetas de origen, URL de descarga, de escucha y de la página en Jamendo, tamaño estimado, ruta relativa del fichero, tamaño, etiquetas de PhotoTag asignadas, estado (`candidate`, `downloading`, `waiting_navidrome`, `ready`, `failed`, `rejected`), error y fechas.
- **`MusicTagAssignment`**: canción, etiqueta, origen (`auto`/`manual`), fecha, cuándo se añadió a la playlist, si alguien la quitó a mano y si hay que quitarla.

### Escritura en Navidrome

- El usuario de Navidrome de PhotoTag **crea y modifica sus propias playlists** (`createPlaylist`, `updatePlaylist` con `songIdToAdd` y `songIndexToRemove`), cosa que la API de Subsonic permite a cualquier usuario sin ser administrador.
- Las playlists de etiquetas se crean **públicas** para que el propietario las vea desde su cuenta. Para corregirlas en Navidrome hay que entrar con el usuario de PhotoTag; también se pueden corregir desde PhotoTag (ver «Administración»). Renombrar una etiqueta renombra su playlist.
- **PhotoTag solo añade a las playlists, nunca quita por su cuenta**:
  - Guarda qué canciones ha añadido a cada playlist (`MusicTagAssignment`).
  - Si una canción que añadió ya no está en la playlist, se entiende que alguien la quitó a mano y no se vuelve a añadir.
  - Las canciones que alguien añade a mano en Navidrome (por ejemplo, alguna de su propia biblioteca) se respetan y nunca se tocan.
  - Solo quita cuando un administrador lo pide en PhotoTag (cambiar etiquetas o eliminar).
- Las adiciones se agrupan (hasta 100 por `updatePlaylist`) y la caché de música (`videos:music-library`) se invalida después.

## Interfaz

### Selector de canción de los vídeos

En la hoja «Elegir una canción» ([vídeos](videos.md), 10.2):

- **Chips de etiquetas** encima del buscador, con las etiquetas activas que tienen canciones. Se pueden combinar: muestra las canciones con **todas** las elegidas.
- Al abrir la hoja, vienen preseleccionadas las etiquetas del tipo de evento del vídeo (o Emotivo en los de persona), con un botón «Quitar filtros».
- El buscador por título o artista sigue funcionando y se combina con los chips.
- Cada canción muestra sus etiquetas como chips pequeños, además de título, artista, duración, licencia (si es importada) y la previsualización de 15 s.
- Móvil: los chips en una fila con desplazamiento horizontal dentro de la hoja (sin scroll horizontal de la página); escritorio: en varias líneas.

### Música automática

1. Canciones con **todas** las etiquetas del tipo de evento (o de los vídeos de persona); si no hay, las que tienen **la primera**; si tampoco, la playlist con el nombre del tipo y, al final, la general.
2. Entre ellas, como siempre: azar entre las 3 de duración más cercana a la natural del vídeo, evitando repetir la canción del vídeo anterior de la misma fuente.

### Administración → Música

Nueva sección (solo administradores), con su tarjeta en la portada de Administración (canciones listas y con error):

- **Estado**: conexión con Navidrome y si hay Client ID de Jamendo, espacio usado por la música importada frente al máximo.
- **Etiquetas**: catálogo (crear, renombrar, activar, etiquetas de Jamendo, búsqueda, objetivo) con el número de canciones de cada una frente a su objetivo.
- **Importar música** / **Buscar más**: vista previa, confirmación y progreso (ver «Lotes»).
- **Canciones importadas**: lista filtrable por etiqueta, estado y licencia, con previsualización. Por cada canción:
  - **Cambiar etiquetas**: añadir una la añade a su playlist (`manual`); quitar una la quita de la playlist.
  - **Eliminar** (con confirmación): la quita de todas las playlists de PhotoTag, el `worker` borra el fichero y queda rechazada para no volver a importarla. Navidrome la da por desaparecida en su siguiente escaneo.
  - Las que quedaron con error («No apareció en Navidrome», «Descarga fallida») muestran el motivo y «Reintentar».
- Móvil: tarjetas con los botones al alcance del pulgar; escritorio: tablas con acciones en línea.

Queda en la [auditoría](administration.md): `music.import_start`, `music.song_delete`, `music.tag_edit`, `music.tag_rename`.

## Comandos

- `python manage.py jamendo_check`: comprueba el Client ID y muestra, por etiqueta, cuántas candidatas válidas hay.
- `python manage.py music_import [--tag NOMBRE] [--limit N] [--more] [--dry-run]`: lo mismo que el botón, por consola (descarga en el momento).
- `python manage.py music_link`: escanea las carpetas de etiqueta, busca en Navidrome las canciones pendientes de enlazar y actualiza las playlists (lo mismo que hace el `worker` cada noche).

## Variables de entorno

| Variable | Servicio | Defecto | Descripción |
|---|---|---|---|
| `JAMENDO_CLIENT_ID` | web, worker | — | Client ID de la API de Jamendo. Sin él, no se ofrece el importador. **Secreto** |
| `HOST_MUSIC_DIR` | — | — | Carpeta del NAS para la música de PhotoTag (montada en `/data/music` del `worker`) |
| `MUSIC_IMPORT_MAX_BYTES` | web, worker | `5368709120` | Espacio máximo de la música importada (5 GB) |
| `MUSIC_IMPORT_LICENSES` | web, worker | `cc0,by,by-sa,by-nc,by-nc-sa` | Licencias aceptadas (nunca ND) |
| `MUSIC_IMPORT_DELAY_SECONDS` | worker | `2` | Pausa entre descargas |
| `NAVIDROME_SCAN_WAIT_HOURS` | worker | `24` | Tiempo máximo esperando a que Navidrome vea una canción |
| `VIDEO_PERSON_MUSIC_TAGS` | web, worker | `Emotivo` | Etiquetas de los vídeos de persona (separadas por comas) |
| `VIDEO_ANECDOTE_MUSIC_TAGS` | worker | `Anécdota` | Etiquetas de respaldo de los [vídeos de anécdotas](anecdote-videos.md), cuando el tono no tiene canciones: se usa la primera con canciones. Las que no existen se crean vacías al migrar |
| `ANECDOTE_MOODS` | web, worker | `Divertido,Emotivo,Nostálgico,Tierno,Aventura` | Los tonos de las anécdotas: **cada tono es una etiqueta** del mismo nombre, que elige la música de su vídeo (3.5 de [vídeos de anécdotas](anecdote-videos.md)). Las que no existen se crean vacías al migrar, solo instrumentales y con sus términos de Jamendo (Divertido: funny, playful, quirky, comedy; Nostálgico: nostalgic, melancholic, retro, piano; Tierno: tender, sweet, soft, lullaby; Aventura: adventure, epic, cinematic, travel; Anécdota: background, acoustic, soft, piano), salvo que un administrador ya les haya puesto otros |

`JAMENDO_CLIENT_ID` va también en `web` porque la vista previa se busca al pulsar el botón. Solo en Portainer. El volumen de música solo lo monta el `worker`.

## Dependencias nuevas

Ninguna: `urllib` para Jamendo; ffmpeg y ffprobe ya están en la imagen.

## Tests

Con Jamendo y Navidrome simulados (respuestas falsas), sin red: búsquedas por etiqueta, texto e instrumentales y «Buscar más»; filtros (descarga no permitida, ND, duración, ya importada, eliminada, espacio); varias etiquetas por canción; descarga con nombre saneado, descarga cortada sin ficheros y etiquetas escritas (comprobado con `ffprobe`); enlace con Navidrome y su plazo; carpetas de etiqueta; playlists públicas, adiciones agrupadas, canciones quitadas o añadidas a mano; compatibilidad con «PhotoTag – Navidad»; selector con chips preseleccionados y licencia; música automática; Administración (vista previa, confirmación, pausa, cambiar etiquetas, eliminar, reintentar, auditoría) y comandos.

## Criterios de aceptación

1. Con el Client ID configurado, «Importar música» muestra candidatas de Jamendo por etiqueta, todas descargables y sin licencias ND.
2. Tras confirmar, las canciones aparecen en la carpeta de música, Navidrome las ve y quedan en «PhotoTag – Emotivo», «Alegre», «Festivo», «Chill out», «Navidad» y «Sevillanas» según sus etiquetas.
3. Copiando sevillanas descargadas de otra fuente en `Etiquetas/Sevillanas`, al día siguiente están en su playlist.
4. Al elegir canción para un vídeo de la Feria, la hoja se abre filtrada por «Sevillanas» y «Festivo»; la música automática de unas vacaciones sale de «Chill out».
5. Los créditos de los vídeos con música importada muestran autor y licencia.
6. La música importada nunca supera el espacio máximo configurado.
7. Si quito una canción de una playlist de etiqueta en Navidrome, PhotoTag no la vuelve a añadir.
8. Sin `JAMENDO_CLIENT_ID` o con Navidrome apagado, los vídeos siguen funcionando como hasta ahora.

## Fuera de alcance

- Analizar el audio para etiquetar música sin etiquetas (por ejemplo, con los modelos de Essentia).
- Otras fuentes con API (Free Music Archive, Pixabay); para ellas están las carpetas de etiqueta.
- Importaciones automáticas periódicas desde Jamendo.
- Etiquetar la biblioteca propia del propietario (rock, metal…).
