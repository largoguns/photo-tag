# PhotoTag — Vídeos de recuerdos

> Especificación de funcionalidad para implementación por un agente de IA.
> Complementa al resto de la especificación ([índice](README.md)) y a `docs/storage-federation.md`.
> La forma de trabajar (comandos, convenciones, commits) está en `AGENTS.md`.
> Las adaptaciones a lo que existe hoy en el repositorio están en la sección 18, que manda sobre el resto en caso de conflicto.

## 1. Contexto y objetivo

PhotoTag ya dispone de caras detectadas (YuNet), personas aceptadas por votación para cada cara, eventos y tipos de evento aceptados, y una fecha aproximada aceptada para cada foto. Con esos datos se quiere generar **vídeos de recuerdos** a partir de distintas colecciones de fotos:

| Fuente | Ejemplo | Estilo por defecto |
|---|---|---|
| **Persona** | La abuela Carmen, 1950–2010 | Paso de los años (caras alineadas) o morphing |
| **Evento** | Boda de Luis y Ana | Pase de fotos con Ken Burns |
| **Temática** (tipo de evento a lo largo de los años) | Todas nuestras Navidades | Pase por capítulos con Ken Burns |
| **Combinada** (persona + tipo de evento) | Las Navidades de la abuela | Pase por capítulos con Ken Burns |
| **Todas las fotos de una persona** (solo a mano) | Todas las fotos de la abuela | Pase por capítulos con Ken Burns |

Los vídeos se pueden crear a mano o **generarse automáticamente** cuando una colección reúne suficientes fotos. Opcionalmente llevan **música** del servidor **Navidrome** que ya funciona en el NAS.

Restricciones:

- **Sin IA generativa.** No se inventa ni se reconstruye ningún rasgo. Solo se permiten modelos ligeros de *localización* (YuNet, ya en uso, y en la fase de morphing MediaPipe Face Landmarker), que se limitan a encontrar puntos en la cara real.
- Todo se ejecuta en **CPU**, en el servicio `worker`.
- Solo se usan datos **aceptados** por votación: personas, eventos, tipos de evento y fechas.

## 2. Arquitectura del motor

Un único motor de vídeo con tres etapas intercambiables:

1. **Selección**: a partir de una fuente (persona, evento, temática o combinada) obtiene una lista ordenada de elementos (caras o fotos), opcionalmente agrupada en capítulos.
2. **Estilo**: convierte esa lista en fotogramas (paso de los años, morphing o Ken Burns).
3. **Montaje**: portada, rótulos, música, créditos y codificación. Común a todos los estilos.

Añadir en el futuro una fuente o un estilo nuevo no debe requerir cambios en las otras etapas.

## 3. Flujo de usuario

### 3.1 Vídeos manuales

1. Botón **«Crear vídeo»** en la ficha de una persona, en la página de un evento y en la página de un tipo de evento (temática). En la ficha de una persona, el formulario permite además combinarla con un tipo de evento o hacer un vídeo con **todas sus fotos** (4.6).
2. Formulario (ver 8.1): estilo, rango de años, música y opciones visuales. Muestra cuántos elementos válidos hay y una previsualización de los que se usarán, con la posibilidad de desmarcar o cambiar alguno.
3. Al confirmar, se crea una tarea en segundo plano. La página muestra el progreso (HTMX con sondeo periódico).
4. Al terminar, el vídeo aparece en la sección **«Vídeos»** de la persona, evento o temática correspondiente, con reproductor integrado y opción de descarga.

### 3.2 Vídeos automáticos

Se generan de noche sin intervención (ver 9) y aparecen en la sección **«Vídeos nuevos»** de la página de inicio y en la página de su fuente.

## 4. Selección

### 4.1 Persona (caras)

Caras de la persona que cumplan:

- `Face.person` aceptada para esa persona.
- La foto tiene fecha aceptada con precisión de año o mejor. Las fotos con precisión de década se incluyen solo si el usuario lo activa (`include_decade_dates`), colocadas a mitad de la década.
- Tamaño mínimo de la cara en la foto original: `VIDEO_MIN_FACE_PX` (por defecto 80 px de alto).
- Pose aproximadamente frontal: a partir de los 5 puntos de YuNet, la asimetría entre las distancias ojo–nariz no debe superar `VIDEO_MAX_YAW_RATIO` (por defecto 0.35) y la línea de los ojos no debe girar más de 30° tras la alineación.

Si hay varias caras del mismo año, se elige la de mayor puntuación:

```
puntuación_cara = tamaño_normalizado × 0.5 + frontalidad × 0.3 + nitidez × 0.2
```

donde la nitidez es la varianza del laplaciano sobre la cara alineada, normalizada entre las candidatas.

Mínimo de caras en años distintos: `VIDEO_MANUAL_MIN_YEARS` (por defecto 2) en los vídeos hechos a mano y 3 en los automáticos (que además exigen `VIDEO_AUTO_PERSON_MIN_YEARS`, ver 9.1). Máximo `VIDEO_MAX_FRAMES` (por defecto 60), repartidas de forma uniforme a lo largo del rango de años si hay más.

### 4.2 Evento (fotos)

- Fotos con ese evento aceptado (una foto con varios eventos entra en el vídeo de cada uno, [varios eventos por foto](multiple-events.md)).
- Orden: por fecha si las fotos tienen fechas exactas distintas; si no, por orden de escaneo (escaneo y posición dentro del escaneo), que suele reflejar el orden del álbum.
- Mínimo `VIDEO_MANUAL_MIN_PHOTOS` (por defecto 2) en los vídeos hechos a mano y `VIDEO_EVENT_MIN_PHOTOS` (por defecto 8) en los automáticos.
- Máximo: a mano, las que caben en `VIDEO_MAX_DURATION_SECONDS` acelerando el ritmo (4.7); en los automáticos, `VIDEO_MAX_FRAMES`. Si sobran, se eligen las de mayor puntuación de foto (4.5) manteniendo el orden original.

### 4.3 Temática (tipo de evento a lo largo de los años)

- Fotos con algún evento aceptado de ese tipo (por ejemplo, Navidad).
- Se agrupan en **capítulos por año** (o por década, si la fecha es de década).
- **Vídeos hechos a mano**: las fotos sin fecha aceptada también entran, en un último capítulo «Sin fecha». Mínimo `VIDEO_MANUAL_MIN_PHOTOS` (por defecto 2) fotos. Entran todas las que caben (4.7); si sobran, las de mayor puntuación, repartidas por igual entre los capítulos.
- **Vídeos automáticos**: solo fotos con fecha aceptada; en cada capítulo, entre `VIDEO_THEME_MIN_PER_CHAPTER` y `VIDEO_THEME_MAX_PER_CHAPTER` fotos (por defecto 1 y 5), las de mayor puntuación; mínimo `VIDEO_THEME_MIN_YEARS` (por defecto 3) años distintos.

### 4.4 Combinada (persona + tipo de evento)

Como la temática, pero solo con fotos en las que la persona aparezca con cara aceptada. El movimiento de Ken Burns termina sobre la cara de esa persona (ver 6.3).

### 4.5 Puntuación de fotos y duplicados

Para fuentes de fotos (evento, temática, combinada y todas las fotos de una persona):

```
puntuación_foto = nitidez × 0.4 + caras_identificadas_normalizado × 0.4 + resolución_normalizada × 0.2
```

- Se descartan las fotos casi idénticas mediante **hash perceptual** (librería `imagehash`, pHash; distancia de Hamming ≤ `VIDEO_DUPLICATE_HAMMING`, por defecto 6), conservando la de mayor puntuación. El hash se calcula una vez al procesar el escaneo y se guarda en `Photo.phash`.
- Dentro de un capítulo se favorece la variedad: no se eligen dos fotos consecutivas del mismo escaneo si hay alternativas.

### 4.6 Todas las fotos de una persona

Solo a mano, con «Combinar con → Todas sus fotos» en el formulario de la persona: todas las fotos visibles en las que la persona tiene cara aceptada, de cualquier evento o sin él. Se montan como una temática (4.3, vídeos hechos a mano): capítulos por año o década, las fotos sin fecha al final en «Sin fecha», mínimo `VIDEO_MANUAL_MIN_PHOTOS` y el movimiento de Ken Burns terminando sobre su cara (como en la combinada). Sus vídeos aparecen en la ficha de la persona.

### 4.7 Ritmo de las fotos cuando no caben (vídeos hechos a mano)

Cada foto se ve 3 s. Si con ese ritmo el vídeo pasara de `VIDEO_MAX_DURATION_SECONDS`, primero se acorta el tiempo de cada foto, en décimas de segundo, hasta un mínimo de 2 s (con 2 s caben unas 100 fotos en 5 minutos). Si aun así no caben, se eligen las mejores como se indica en cada fuente. El formulario muestra cuántas fotos entran y a qué ritmo («58 fotos, unos 2,4 s cada una»), y el usuario puede marcar o desmarcar fotos. El ritmo elegido se guarda en la tarea; «Ajustar a la música» lo sigue recalculando si se marca. Los vídeos automáticos no cambian: 3 s por foto y como máximo `VIDEO_MAX_FRAMES`.

## 5. Procesado de caras (estilos de persona)

### 5.1 Alineación

Con los 5 puntos de YuNet (ojos, punta de la nariz y comisuras de la boca):

1. Calcular una transformación de similitud (rotación, escala y traslación; `cv2.estimateAffinePartial2D`) que lleve los puntos de cada cara a una plantilla fija en el lienzo de salida.
2. Plantilla de referencia: ojos a la misma altura, en el 38 % de la altura del lienzo y separados un 28 % de su anchura.
3. Aplicar la transformación sobre la **foto completa** (no sobre el recorte), para que el entorno de la cara rellene el lienzo de forma natural. Las zonas que queden fuera de la foto se rellenan con un desenfoque de la propia imagen, nunca con negro.

### 5.2 Destacar la cara

Opción activada por defecto: máscara elíptica difuminada alrededor de la cara y un ligero desenfoque y oscurecimiento del fondo, para que el ojo se centre en la persona y no en los fondos cambiantes.

## 6. Estilos de vídeo

### 6.1 Paso de los años (persona)

- Cada cara alineada se muestra `hold_seconds` (por defecto 1.5 s) y pasa a la siguiente con un fundido cruzado de `transition_seconds` (por defecto 0.8 s).
- Opción **«Movimiento suave»**: zoom lento del 100 % al 104 % durante cada fotograma.

### 6.2 Morphing (opción de «Paso de los años»)

- Es una opción del estilo «Paso de los años» («Transición con morphing», desactivada por defecto), no un estilo aparte: entre cara y cara, morphing en lugar del fundido cruzado.

- Puntos faciales con **MediaPipe Face Landmarker** (478 puntos, licencia Apache 2.0), en su conversión a ONNX ejecutada con OpenCV (ver §18). El modelo (`face_landmarks.onnx`) se descarga al desplegar en la carpeta de modelos, como todos ([restaurar con IA](restore-ai.md#dónde-viven-una-carpeta-del-nas)); nunca en tiempo de ejecución.
- Se añaden 8 puntos fijos en el borde del lienzo (esquinas y puntos medios) para que el fondo también se deforme de forma continua.
- Triangulación de Delaunay sobre la media de los puntos de cada par de caras (`cv2.Subdiv2D`).
- Para cada fotograma intermedio con factor `t` de 0 a 1: deformar ambas caras hacia los puntos interpolados (transformación afín por triángulo) y mezclarlas con peso `t`.
- Duración de cada transición: `morph_seconds` (por defecto 1.2 s), con una pausa en cada cara de `hold_seconds` (por defecto 0.6 s).
- Si MediaPipe no detecta la cara en alguna foto, esa transición se hace con un fundido cruzado, sin fallar el vídeo entero.

### 6.3 Ken Burns (evento, temática, combinada y todas las fotos de una persona)

En la interfaz se llama **«Zoom y desplazamiento»** («Zoom y desplazamiento por capítulos» en las temáticas): se nombra el estilo por cómo se ve, no por su creador.

- Cada foto se muestra completa sobre un fondo desenfocado de sí misma cuando su proporción no coincide con la del lienzo (nunca bandas negras ni recortes que corten caras).
- Durante `hold_seconds` (por defecto 3 s; entre 2 y 3 s si el vídeo hecho a mano tiene muchas fotos, ver 4.7) se aplica un movimiento lento de zoom (entre el 100 % y el 115 %) y desplazamiento.
- **El movimiento se dirige a las personas**: el encuadre final se centra en el rectángulo que engloba las caras de la foto (o en la cara de la persona, en la fuente combinada y en todas sus fotos). Se alterna entre acercarse y alejarse de una foto a la siguiente para que no resulte repetitivo. Si la foto no tiene caras, el encuadre final se elige al azar entre el centro y los tercios.
- Transiciones con fundido cruzado de 0.8 s.
- Los desplazamientos se calculan con interpolación suavizada (*ease-in-out*) y a resolución de subpíxel, para evitar temblores.

### 6.4 Capítulos (temática, combinada y todas las fotos de una persona)

- Antes de cada capítulo, un rótulo de 1.5 s con el año o la década («Navidad 1985», «Navidades de los 70») sobre una versión muy desenfocada y oscurecida de la primera foto del capítulo. El capítulo de las fotos sin fecha se rotula «Navidad · Sin fecha»; en todas las fotos de una persona, sin tipo de evento: «1985», «años 70» y «Sin fecha».
- Si una temática tiene muchos años, se puede limitar el número de capítulos (`VIDEO_THEME_MAX_CHAPTERS`, por defecto 30), repartidos de forma uniforme.

## 7. Elementos comunes de montaje

### 7.1 Lienzo y color

- Lienzo configurable: 1080 × 1080 (cuadrado), 1920 × 1080 (horizontal) o 1080 × 1920 (vertical, para el móvil y las redes sociales). Por defecto, cuadrado para personas y horizontal para eventos y temáticas.
- En vertical, en «Paso de los años» la cara mantiene el tamaño del cuadrado (la plantilla va por la anchura) con los ojos al 38 % de la altura, así que debajo caben los hombros y el entorno; en Ken Burns la foto entera va sobre su copia desenfocada y el movimiento sigue dirigiéndose a las caras.
- Homogeneización de color (elige el usuario): **Natural** (balance de blancos *gray world* y ajuste de luminancia de cada fotograma hacia la media), **Blanco y negro** o **Sepia**.

### 7.2 Rótulos

- Portada de 2 s: nombre de la persona, evento o temática, y rango de años.
- En los estilos de persona, año en la esquina inferior de cada fotograma («años 80» si la fecha es de década). Opcionalmente, el nombre del evento.
- En los estilos de fotos, el año aparece en los rótulos de capítulo; opcionalmente, también en cada foto.
- Créditos finales de 3 s (ver 10.4).
- El tamaño de los rótulos se calcula con el **lado corto** del lienzo, para que en vertical no salgan enormes; en cuadrado y horizontal no cambia.

## 8. Generación

### 8.1 Opciones del formulario

| Opción | Valores | Defecto |
|---|---|---|
| Estilo | Paso de los años / Ken Burns (según la fuente) | Según la fuente (tabla de la sección 1) |
| Transición con morphing | sí / no (solo paso de los años) | no |
| Combinar con | Ninguno / Todas sus fotos / tipo de evento (solo en fuente persona) | Ninguno |
| Rango de años | desde – hasta | Todo |
| Incluir fechas por década | sí / no | no |
| Formato | Cuadrado / Horizontal / Vertical (móvil) | Según la fuente |
| Color | Natural / Blanco y negro / Sepia | Natural |
| Destacar la cara | sí / no (solo estilos de persona) | sí |
| Mostrar evento o año en cada fotograma | sí / no | no |
| Usar versiones mejoradas (en color o restauradas, si las tienen; [display.md](display.md)) | sí / no | sí |
| Movimiento suave | sí / no (solo paso de los años) | sí |
| Música | Sin música / Automática / canción concreta (ver 10) | Sin música |
| Que el vídeo dure lo mismo que la canción («Ajustar a la música») | sí / no | sí |

### 8.2 Tarea en segundo plano

- Modelo `VideoJob`:
  - `source_type` (`person`, `event`, `event_type`, `person_event_type`) y referencias a la fuente.
  - `style`, opciones (JSON) y elementos seleccionados (lista ordenada de caras o fotos con capítulos).
  - `origin` (`manual` o `auto`) y usuario que lo pidió (nulo en los automáticos).
  - Estado (`queued`, `running`, `done`, `failed`, `cancelled`), progreso (0–100), mensaje de error, fechas.
  - `source_fingerprint`: hash de los elementos que componen la colección en el momento de generarse (ver 9.3).
  - Vídeo resultante y miniatura (FK a `StoredObject`).
- Se ejecuta en el `worker` con el mismo planificador que el resto de tareas.
- **Una sola tarea de vídeo a la vez** en todo el sistema (cola FIFO), para no saturar la CPU del NAS. Las tareas manuales tienen prioridad sobre las automáticas. Cada usuario puede tener como máximo una tarea manual en cola o en ejecución.
- El usuario puede cancelar su tarea; un administrador puede cancelar cualquiera.
- Tiempo máximo por tarea: `VIDEO_JOB_TIMEOUT_SECONDS` (por defecto 900).
- Los fotogramas se generan en una carpeta temporal local y se borran al terminar, salga bien o mal.

### 8.3 Codificación

- ffmpeg (incluido en la imagen Docker).
- Vídeo H.264 (`libx264`, `-preset medium`, `-crf 22`), 30 fps, `yuv420p`, `-movflags +faststart`.
- Audio AAC 192 kbps cuando haya música.
- Duración máxima: `VIDEO_MAX_DURATION_SECONDS` (por defecto 300).

### 8.4 Almacenamiento

- El MP4 se guarda en el almacenamiento federado como `StoredObject` de tipo `video` (clave `videos/<uuid>.mp4`), con su miniatura (`videos/<uuid>.jpg`). Cuenta para las cuotas.
- Los vídeos son **derivados regenerables**.
- Los vídeos automáticos tienen un límite de espacio propio: `VIDEO_AUTO_MAX_BYTES` (por defecto 2 GB). Si generar uno nuevo lo superaría, se borra antes el vídeo automático **menos visto** (o, a igualdad, el más antiguo). Los vídeos manuales nunca se borran automáticamente.
- Si el espacio libre total de la federación baja de `VIDEO_CLEANUP_FREE_RATIO` (por defecto 10 %), se suspende la generación automática y se avisa al administrador, que puede borrar vídeos desde la pantalla de almacenamiento.

## 9. Generación automática

### 9.1 Candidatos

Una tarea nocturna (ventana configurable, por defecto de 02:00 a 06:00, `VIDEO_AUTO_WINDOW`) busca colecciones que cumplan los mínimos y no tengan vídeo automático vigente:

- **Eventos** con al menos `VIDEO_EVENT_MIN_PHOTOS` fotos aceptadas.
- **Temáticas** (tipos de evento) con fotos en al menos `VIDEO_THEME_MIN_YEARS` años distintos, salvo los tipos con «Hacer vídeos automáticos de este tipo» desmarcado (`EventType.auto_theme_videos`; la migración lo desmarca en «Misceláneo», «Otros», «Varios» y «Sin clasificar»). A mano se pueden seguir haciendo, y los vídeos de sus eventos concretos no cambian.
- **Personas** con al menos `VIDEO_AUTO_PERSON_MIN_YEARS` años distintos con cara válida (por defecto 5). Las combinadas (persona + tipo de evento) no se generan automáticamente.
- **Cumpleaños** ([fechas de vida](life-dates.md)): la noche anterior al cumpleaños de una persona (nacimiento de precisión día, caras en al menos 3 años), un vídeo de paso de los años con la edad en cada fotograma, antes que los demás. Los vídeos de persona tienen la opción «Mostrar la edad»: el rótulo de cada fotograma dice «Tenía 29 años», «Tenía unos 30 años» si las fechas dejan margen o «Tenía meses».

### 9.2 Límites

- **Un vídeo por noche** (`VIDEO_AUTO_MAX_PER_NIGHT`, por defecto 1), **por turnos de tipo**: una noche un evento, la siguiente una temática y la otra una persona. El turno se guarda en `VideoSettings.auto_rotation` y solo avanza cuando se encola el vídeo de esa noche; si al tipo que le toca no le quedan candidatas, se usa el siguiente esa misma noche. Con un máximo mayor, los vídeos de la noche siguen el turno (uno de cada tipo antes de repetir).
  - Los **cumpleaños** van primero y ocupan ese hueco si hay alguno esa noche; entonces el turno no avanza. Las **anécdotas** tienen su propio máximo (`VIDEO_ANECDOTE_AUTO_PER_NIGHT`).
- **Pausa por fuente** (`VIDEO_AUTO_COOLDOWN_DAYS`, 30): una persona, un evento o una temática no recibe otro vídeo automático hasta pasados esos días desde el último, aunque tenga fotos nuevas.
- **Cambios de verdad**: una fuente con vídeo solo se rehace con al menos `VIDEO_AUTO_MIN_NEW_PHOTOS` (5) fotos nuevas o un `VIDEO_AUTO_MIN_NEW_RATIO` (20 %) más que el anterior. Cambios de fecha o de capítulo sin fotos nuevas no bastan.
- **Orden dentro de cada tipo**: primero las fuentes que nunca han tenido vídeo automático, luego más fotos nuevas, luego la que lleva más tiempo sin vídeo y, al final, un sorteo con la fecha como semilla para que en caso de empate no gane siempre la misma.
- Los vídeos automáticos anteriores de una fuente se buscan sin mirar la clave `birthday` en SQL (en PostgreSQL, una clave JSON ausente da NULL y la exclusión se llevaba todos los de evento y temática, que se volvían a hacer cada noche); los de cumpleaños se apartan en Python.
- Administración → Vídeos dice qué tipo empieza la próxima noche («Próxima noche: empieza por …») y, en cada vídeo automático, «Se podrá rehacer a partir del …». Si en la última semana se encoló dos veces la misma fuente con la misma huella, avisa: «Se ha repetido un vídeo automático; revisa los registros».
- `python manage.py video_auto_dedupe [--dry-run] [--yes]` (worker) borra los vídeos automáticos repetidos: agrupa los terminados por fuente y, en cada grupo con la misma huella, conserva el más reciente. Sin `--yes` pide confirmación («Se borrarán N vídeos automáticos repetidos (X MB). ¿Seguir? [s/N]»). Nunca toca los manuales ni los de anécdotas.
- La tarea se detiene al salir de la ventana horaria, aunque queden candidatos.
- Se puede desactivar por completo (`VIDEO_AUTO_ENABLED`) o por tipo de fuente desde la administración.

### 9.3 Vídeos desactualizados

- Cada vídeo guarda la huella (`source_fingerprint`) de la colección con la que se generó.
- Si la colección cambia (fotos nuevas, fotos que dejan de pertenecer al evento, cambios de fecha o de persona aceptada), el vídeo automático se marca como **desactualizado** y se regenera en una noche posterior, sustituyendo al anterior.
- Los vídeos manuales desactualizados solo muestran un aviso («Hay fotos nuevas desde que se creó este vídeo») con un botón para regenerarlo con las mismas opciones.

### 9.4 Opciones por defecto

Los vídeos automáticos usan los estilos por defecto de su fuente, color natural, música automática (10.2) y «Ajustar a la música».

### 9.5 Vídeos de anécdotas

Fuente `anecdote` (`VideoJob.anecdote`, estilo «Adivinanza»): el vídeo de una [anécdota narrada](anecdote-videos.md), con portada con la pregunta, la narración con las caras de los protagonistas difuminadas y sus nombres tapados por un pitido, una cuenta atrás y la solución. **Uno por anécdota** (`Anecdote.video` e índice único parcial sobre los trabajos activos): uno nuevo solo sustituye al anterior cuando termina bien, y rehacerlo a mano pide confirmación (`replace=1`; sin ella, 409). De noche se hacen como mucho `VIDEO_ANECDOTE_AUTO_PER_NIGHT`, después de los de cumpleaños, y nunca se sustituye uno existente. No entran en la limpieza por espacio (8.4) y no salen en la pantalla «Vídeos»: están en Galería → Anécdotas.

## 10. Música desde Navidrome

### 10.1 Integración

Navidrome implementa la API de Subsonic (OpenSubsonic). PhotoTag la usa como cliente; solo escribe en sus propias playlists de etiquetas ([música etiquetada](music-tags.md)):

- Autenticación por token: en cada petición se envían `u` (usuario), `s` (sal aleatoria), `t` = md5(contraseña + sal), `v` (versión de la API), `c=phototag` y `f=json`.
- `getPlaylists` y `getPlaylist?id=…` para listar las canciones de una playlist.
- `download?id=…` para descargar el fichero original de la canción elegida.
- Para la [música etiquetada](music-tags.md): `createPlaylist`, `updatePlaylist`, `search3` y, si el usuario tiene permiso, `startScan`.
- Cliente en un módulo propio, con tiempo de espera de 10 s y tests con respuestas simuladas.

### 10.2 Biblioteca y música automática

- La biblioteca de música de PhotoTag es **una playlist de Navidrome** (`NAVIDROME_PLAYLIST`, por defecto «PhotoTag»). Las canciones se gestionan desde Navidrome.
- **Etiquetas** ([música etiquetada](music-tags.md)): toda playlist llamada `<NAVIDROME_PLAYLIST> – <etiqueta>` (por ejemplo, «PhotoTag – Emotivo» o «PhotoTag – Navidad») es una etiqueta; una canción puede estar en varias. Cada tipo de evento tiene sus etiquetas por orden de preferencia (Feria → Sevillanas, Festivo) y los vídeos de persona usan `VIDEO_PERSON_MUSIC_TAGS` (Emotivo). Un tipo sin etiquetas usa la playlist con su nombre, como antes.
- **Música automática**: canciones con **todas** las etiquetas del vídeo (las de su tipo de evento, o las de los vídeos de persona); si no hay, las que tienen **la primera**; si tampoco, la playlist con el nombre del tipo y, al final, la playlist general. Entre ellas, al azar entre las 3 de duración más cercana a la duración natural del vídeo, evitando repetir la canción del vídeo anterior de la misma fuente.
- Playlist opcional de música para compartir (`NAVIDROME_PLAYLIST_SHAREABLE`), solo con música Creative Commons compatible (CC0, CC BY, CC BY-SA o CC BY-NC; nunca ND), mostrada como grupo separado en el formulario. Nunca se usa para la música automática salvo que sea la única configurada.
- **Elegir una canción concreta**: el formulario no lista las canciones (con una biblioteca grande sería inmanejable). Muestra la canción elegida en un chip y el botón «Elegir una canción» o «Cambiar canción», que abre una hoja (inferior en móvil, ventana centrada en escritorio, como las demás hojas) con un buscador por título o artista, sin distinguir acentos ni mayúsculas. Los resultados los da el servidor, 20 cada vez con «Ver más»: primero la playlist del tipo de evento, luego la general y aparte la de compartir. La canción elegida va siempre la primera, así que buscar otra cosa no la pierde.
- En la hoja, **chips de etiquetas** encima del buscador, que se combinan (canciones con todas las elegidas) y vienen preseleccionados con las etiquetas del vídeo, con «Quitar filtros» ([música etiquetada](music-tags.md)).
- Cada canción muestra título, artista, duración, sus etiquetas y su licencia (si es importada), con previsualización de audio de 15 segundos servida a través de PhotoTag (que exige sesión), nunca enlazando directamente a Navidrome.
- Textos del formulario: «Automática» explica que «PhotoTag elige una canción de la playlist del evento (o de la general)»; la casilla «Que el vídeo dure lo mismo que la canción» aclara que cambia el tiempo de cada foto y que, si no se marca, la música se corta con un fundido al acabar el vídeo.
- Las listas se cachean 10 minutos.

### 10.3 Mezcla

- El `worker` descarga la canción a la carpeta temporal y la borra al terminar. **Las canciones nunca se guardan en el almacenamiento federado.**
- Normalización de volumen con el filtro `loudnorm` de ffmpeg; fundido de entrada de 1 s y de salida de 3 s.
- Con «Ajustar a la música»: la duración de cada elemento se recalcula para que el vídeo, con portada, capítulos y créditos, dure lo mismo que la canción, dentro de estos límites por elemento: 0.8–4 s en estilos de persona y 2–6 s en Ken Burns. Si no es posible, se recorta la canción con el fundido de salida.
- Sin «Ajustar a la música»: se recorta la canción a la duración del vídeo con fundido de salida.

### 10.4 Créditos

Incluyen el título del vídeo, el rango de años, «Creado con PhotoTag» y, si hay música, «Música: *Título* — Artista». Se añade su licencia si figura en la etiqueta de comentario del fichero y la canción viene de la playlist de música para compartir o el comentario es una licencia (toda la música importada la lleva: las licencias BY obligan a citar al autor, [música etiquetada](music-tags.md)).

### 10.5 Robustez y conexión

- Si Navidrome no responde o no hay credenciales, el formulario solo ofrece «Sin música» con un aviso discreto, y los vídeos automáticos se generan sin música.
- **Descarga de la canción.** Tiene su propio tiempo de espera, `NAVIDROME_DOWNLOAD_TIMEOUT_SECONDS` (60 s), para la conexión y cada lectura: el disco del NAS puede estar despertando. El resto de llamadas (playlists, búsqueda, previsualización) siguen con 10 s.
- **Reintentos.** Si la descarga o `ffprobe` fallan, se reintenta la misma canción hasta 2 veces más, esperando 5 s y luego 15 s. Si sigue fallando y la música es automática, se prueba otra canción del mismo grupo, elegida igual y sin repetir las que fallaron, hasta 3 canciones; una canción elegida a mano solo se reintenta. Todo ocurre antes de codificar, y el vídeo se sigue ajustando a la canción que se use. Los vídeos de anécdotas usan el mismo camino.
- **Sin música.** Solo cuando fallan todas, el vídeo se genera sin música con el aviso «No se pudo descargar la canción: el vídeo se generó sin música.» y `VideoJob.music_error` guarda el último error (`download: TimeoutError`, `download: HTTP 404`, `ffprobe: …`), que el historial de Administración → Vídeos muestra junto al aviso. Cada fallo deja `event=video_music_retry job=… song=… attempt=… error=…` en el log y, al final, `event=video_music_failed` con las canciones y los intentos.
- **Rehacer los que quedaron sin música.** `manage.py video_music_redo [--ids 52 53] [--since 2026-12-10] [--dry-run]` vuelve a poner en cola los vídeos automáticos o manuales terminados, sin música y con ese aviso, con las mismas opciones y fotos; el vídeo nuevo sustituye al fichero anterior. El vídeo actual de una anécdota solo rehace su audio, como `anecdote_video_remix`. Escribe una línea por vídeo.
- Navidrome está en otro stack de Portainer: conexión por red Docker compartida o por la IP del NAS, según `NAVIDROME_URL`. Se usa un **usuario de Navidrome propio para PhotoTag, sin permisos de administración**.

## 11. Vídeos en la interfaz

- Sección **«Vídeos»** en la ficha de la persona, la página del evento y la página del tipo de evento: miniatura, título, estilo, rango de años, origen (manual o automático), creador, fecha, duración y aviso de desactualizado si procede.
- Sección **«Vídeos nuevos»** en la página de inicio con los vídeos generados en los últimos 14 días, marcando como «nuevo» los que el usuario aún no ha visto.
- Aviso push **«Vídeos nuevos»** (preferencia propia): los automáticos y los manuales de otros, nunca los de cumpleaños, con la miniatura del vídeo ([avisos enriquecidos](rich-notifications.md)).
- Pantalla **«Vídeos»** con todos los vídeos y filtros por fuente, persona, tipo de evento y origen.
- Reproductor HTML5 (`<video>` con URL prefirmada del almacenamiento federado). Se registra cada reproducción (usuario y fecha) para el criterio de borrado de 8.4 y la marca de «nuevo».
- Descarga con URL prefirmada, `Content-Disposition: attachment` y nombre legible (por ejemplo, `navidades-1970-2005.mp4`).
- Envío a Chromecast, si esa funcionalidad está disponible, con la misma URL prefirmada.
- Borrado: el creador de un vídeo manual o un administrador; los automáticos, solo un administrador.
- Administración: estado de la cola, historial de tareas, configuración de la generación automática y espacio ocupado por vídeos.
- Diseño responsive según la especificación general ([diseño responsive](ui.md)).

## 12. Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `NAVIDROME_URL` | — | URL base de Navidrome (sin música si no se define) |
| `NAVIDROME_USER` | — | Usuario de Navidrome para PhotoTag |
| `NAVIDROME_PASSWORD` | — | Contraseña de ese usuario |
| `NAVIDROME_PLAYLIST` | `PhotoTag` | Playlist general y prefijo de las playlists por tipo de evento |
| `NAVIDROME_PLAYLIST_SHAREABLE` | — | Playlist opcional de música Creative Commons |
| `NAVIDROME_DOWNLOAD_TIMEOUT_SECONDS` | `60` | Tiempo de espera de la descarga de la canción (conexión y cada lectura) |
| `VIDEO_MIN_FACE_PX` | `80` | Alto mínimo de cara en la foto original |
| `VIDEO_MAX_YAW_RATIO` | `0.35` | Asimetría máxima para considerar una cara frontal |
| `VIDEO_MAX_FRAMES` | `60` | Número máximo de caras por vídeo y de fotos por vídeo automático |
| `VIDEO_MANUAL_MIN_PHOTOS` | `2` | Fotos mínimas de un vídeo de fotos hecho a mano |
| `VIDEO_MANUAL_MIN_YEARS` | `2` | Años distintos mínimos de un «Paso de los años» hecho a mano |
| `VIDEO_EVENT_MIN_PHOTOS` | `8` | Fotos mínimas para un vídeo automático de evento |
| `VIDEO_THEME_MIN_YEARS` | `3` | Años distintos mínimos para un vídeo temático automático |
| `VIDEO_THEME_MIN_PER_CHAPTER` | `1` | Fotos mínimas por capítulo (automáticos) |
| `VIDEO_THEME_MAX_PER_CHAPTER` | `5` | Fotos máximas por capítulo (automáticos) |
| `VIDEO_THEME_MAX_CHAPTERS` | `30` | Capítulos máximos por vídeo temático |
| `VIDEO_DUPLICATE_HAMMING` | `6` | Distancia máxima de pHash para considerar dos fotos duplicadas |
| `VIDEO_MAX_DURATION_SECONDS` | `300` | Duración máxima del vídeo |
| `VIDEO_JOB_TIMEOUT_SECONDS` | `900` | Tiempo máximo de una tarea |
| `VIDEO_AUTO_ENABLED` | `true` | Activa la generación automática |
| `VIDEO_AUTO_WINDOW` | `02:00-06:00` | Ventana horaria de la generación automática |
| `VIDEO_AUTO_MAX_PER_NIGHT` | `1` | Vídeos automáticos máximos por noche (por turnos de tipo) |
| `VIDEO_AUTO_COOLDOWN_DAYS` | `30` | Días antes de que una misma fuente reciba otro vídeo automático |
| `VIDEO_AUTO_MIN_NEW_PHOTOS` | `5` | Fotos nuevas que bastan para rehacer el vídeo automático de una fuente |
| `VIDEO_AUTO_MIN_NEW_RATIO` | `0.2` | O esta proporción más de fotos que el vídeo anterior |
| `VIDEO_AUTO_PERSON_MIN_YEARS` | `5` | Años distintos mínimos para un vídeo automático de persona |
| `VIDEO_AUTO_MAX_BYTES` | `2147483648` | Espacio máximo para vídeos automáticos (2 GB) |
| `VIDEO_CLEANUP_FREE_RATIO` | `0.10` | Espacio libre por debajo del cual se suspenden los vídeos automáticos |

## 13. Dependencias nuevas

- `ffmpeg` (paquete del sistema en la imagen Docker).
- `imagehash` (hash perceptual para duplicados).
- El modelo Face Landmarker de MediaPipe convertido a ONNX (`models/face_landmarks.onnx`, solo para el morphing), ejecutado con OpenCV: sin el paquete `mediapipe` (ver §18).
- Para el cliente de Subsonic basta con la librería HTTP que ya use el proyecto.

## 14. Tests

- Selección por fuente: filtrado por datos aceptados, mínimos, una cara por año, capítulos por año, límites por capítulo y orden en eventos (fecha o escaneo).
- Duplicados: dos fotos con pHash cercano solo aportan una al vídeo.
- Alineación: con caras sintéticas, los ojos quedan en la posición de la plantilla con una tolerancia de ±2 px.
- Ken Burns: el encuadre final contiene el rectángulo de las caras; las fotos sin caras no fallan.
- Cálculo de tiempos con «Ajustar a la música» para varias duraciones, respetando los límites de cada estilo.
- Cliente de Subsonic con respuestas simuladas: token, playlists (incluidas las de tipo de evento), descarga y errores.
- Generación automática: detección de candidatos, límite por noche, respeto de la ventana horaria, prioridad de las tareas manuales, marcado de desactualizados por cambio de huella y borrado del vídeo automático menos visto al superar el límite de espacio.
- Tarea completa con elementos sintéticos para cada estilo: genera un MP4 válido (comprobado con `ffprobe`) con la duración esperada, con y sin audio.
- Permisos: solo usuarios con sesión ven y descargan vídeos; reglas de borrado de 11.

## 15. Criterios de aceptación

1. Desde la ficha de una persona con al menos 3 caras aceptadas en años distintos se genera un vídeo de paso de los años con los ojos estables de un fotograma a otro.
2. Desde la página de un evento con suficientes fotos se genera un vídeo Ken Burns en el que el movimiento termina sobre las personas.
3. Desde la página del tipo de evento «Navidad» se genera un vídeo con un capítulo por año y sin fotos repetidas.
4. Con menos elementos de los necesarios, la interfaz explica por qué no se puede generar el vídeo.
5. Al alcanzar un evento el mínimo de fotos, a la mañana siguiente su vídeo aparece en «Vídeos nuevos»; al añadirle fotos, se regenera en una noche posterior.
6. Si existe la playlist «PhotoTag – Navidad», los vídeos navideños automáticos usan su música.
7. Nunca se ejecuta más de una tarea de vídeo a la vez, las manuales pasan por delante de las automáticas y la web sigue respondiendo con normalidad mientras se genera un vídeo.
8. Los vídeos automáticos nunca superan su límite de espacio y los manuales nunca se borran solos.
9. Con Navidrome apagado, se siguen generando vídeos sin música.
10. Ninguna canción queda guardada en el almacenamiento federado ni en el disco del NAS después de generar un vídeo.

## 16. Fuera de alcance

- Cualquier modelo de IA generativa (restauración de caras, envejecimiento sintético, interpolación de fotogramas con IA).
- Edición manual de los puntos faciales o de los encuadres de Ken Burns.
- Editor de vídeo (reordenar a mano dentro del vídeo, textos personalizados por fotograma).
- Gestión de música dentro de PhotoTag (se gestiona en Navidrome).
- Publicación directa en redes sociales.
- Generación automática de vídeos combinados (persona + tipo de evento).

## 17. Plan de implementación sugerido

1. Motor común: modelo `VideoJob`, cola en el `worker`, montaje y codificación con ffmpeg, almacenamiento del resultado.
2. Fuente persona con estilo paso de los años (selección, alineación, color, destacado de cara) y sección «Vídeos» con reproducción, descarga y borrado.
3. Cálculo de pHash al procesar escaneos (y comando para calcularlo en las fotos existentes), puntuación de fotos y estilo Ken Burns dirigido a caras.
4. Fuentes evento, temática (con capítulos) y combinada.
5. Cliente de Subsonic, selector de música, playlists por tipo de evento y «Ajustar a la música».
6. Generación automática: candidatos, ventana nocturna, huellas y desactualizados, límite de espacio y sección «Vídeos nuevos».
7. Morphing con MediaPipe y caída a fundido cruzado cuando no haya puntos.

## 18. Adaptaciones al repositorio

El repositorio no tiene todavía algunas piezas que este documento presupone. Mientras no existan, se aplica lo siguiente:

- **Almacenamiento** (8.4 y 11): no hay almacenamiento federado ni `StoredObject`. Los vídeos y sus miniaturas se guardan en un volumen local `/data/videos` (`HOST_VIDEOS_DIR`; `worker` lectura y escritura, `web` solo lectura) con las mismas claves (`videos/<uuid>.mp4`, `videos/<uuid>.jpg`), a través del servicio `videos/services/storage.py`, que es lo único que habrá que cambiar al migrar. `VideoJob` guarda la clave y el tamaño en lugar de una FK. Se sirven con una vista Django que exige sesión y admite peticiones `Range` en lugar de URLs prefirmadas. El borrado lo hace el `worker` mediante `FileCleanup` de tipo `video`, porque `web` no puede escribir en el volumen.
- **Evento** (4.2, 9.1): no hay una entidad «Evento». Un evento es la combinación del tipo de evento y la descripción libre aceptados en la foto (`PhotoEvent`: tipo + descripción, por ejemplo Boda — «Boda de Luis y Ana»; una foto puede tener varios), sin distinguir mayúsculas ni espacios en los extremos. Solo hay evento si la descripción no está vacía; un tipo sin descripción es una temática. Su página es `/events/<tipo>/?d=<descripción>`, enlazada desde el evento de cada foto. `VideoJob` guarda ambos.
- **Hash perceptual** (4.5): se reutiliza el dHash de 64 bits que ya se calcula al procesar, girar o recortar cada foto y se guarda en `Photo.phash` (`scanner/services/dedupe.py`). No se añade la dependencia `imagehash`; `VIDEO_DUPLICATE_HAMMING` se aplica sobre ese hash. El comando para las fotos existentes es el ya existente `find_duplicates`.
- **Nitidez de las fotos** (4.5): se calcula en el `worker` junto con la huella de escena (varianza del laplaciano sobre una copia de 400 px de ancho) y se guarda en `Photo.sharpness`; se recalcula al girar o recortar.
- **Rótulos** (7.2): se dibujan con Pillow usando Roboto, la fuente de la interfaz, instalada en la imagen con el paquete `fonts-roboto` (ruta en `VIDEO_FONT_PATH`).
- **Fotogramas** (8.2): no se escriben en disco; se envían sin comprimir a ffmpeg por una tubería. La carpeta temporal local contiene el MP4 en curso, la miniatura y la canción descargada, y se borra siempre al terminar.
- **Puntos faciales** (4.1 y 5.1): los 5 puntos de YuNet y la nitidez de cada cara se calculan en el `worker` junto con su huella SFace y se guardan en `Face.landmarks` y `Face.sharpness`, para que el formulario pueda seleccionar las caras sin abrir las fotos. Se recalculan cuando cambia la geometría de la cara (giro, recorte o reprocesado).
- **Balance de blancos** (7.1): el *gray world* mide la dominante solo con los píxeles casi neutros y la corrige de forma parcial y con límites, para no volver gris la piel de los primeros planos ni teñir la foto por un fondo de color intenso. Sin suficientes píxeles neutros, la foto no se corrige.
- **Capítulos** (6.4): el plural del tipo de evento («Navidades de los 70») no se puede formar para cualquier tipo, así que los rótulos son «Navidad 1985» y «Navidad · años 70». La tarea guarda claves neutras (`1985`, `1970s`) y el rótulo se compone al renderizar, en el idioma del servidor. Un capítulo de década va antes de los años de esa década.
- **Fotos por capítulo** (4.3): en los automáticos, además de `VIDEO_THEME_MAX_PER_CHAPTER` y `VIDEO_MAX_FRAMES`, el número de fotos por capítulo se limita para que el vídeo, con sus rótulos, no supere `VIDEO_MAX_DURATION_SECONDS` (por ejemplo, con 30 capítulos cabe una foto por capítulo). En los hechos a mano el límite es solo esa duración con 2 s por foto (4.7). El capítulo «Sin fecha» se guarda con la clave neutra `undated` y cuenta para `VIDEO_THEME_MAX_CHAPTERS`.
- **Temática y combinada** (3.1): la temática se crea desde la página del tipo de evento (`/events/types/<id>/`), enlazada desde el tipo de cada foto y desde la página de evento; incluye todas las fotos de ese tipo, tengan o no descripción (las automáticas, solo las que tienen fecha). La combinada se elige en el formulario de la persona con «Combinar con», que solo ofrece tipos con fotos de esa persona; sus vídeos aparecen en la ficha de la persona y en la página del tipo. «Todas sus fotos» es la primera opción de «Combinar con» (`?combine=all`) y crea tareas de fuente `person_photos`.
- **Música** (10): el cliente de Subsonic usa la biblioteca estándar de Python (`urllib`), sin dependencias nuevas. Las playlists por tipo de evento se reconocen con raya o guion («PhotoTag – Navidad» o «PhotoTag - Navidad»), sin distinguir mayúsculas, y con el nombre del tipo en español o en inglés. La licencia de la música para compartir se lee con `ffprobe` de la etiqueta de comentario del fichero descargado. La previsualización de 15 s la pide `web` a Navidrome (`stream` en MP3 a 128 kbps) y reenvía solo esos segundos. La canción elegida y cualquier aviso («Navidrome no respondió: el vídeo se generó sin música») quedan en `VideoJob.music` y `VideoJob.notice`. `manage.py navidrome_check` comprueba la conexión.
- **Ajustar a la música** (10.3): la duración del vídeo depende linealmente del tiempo de cada elemento, así que ese tiempo se despeja de la duración de la canción y se limita a 0,8–4 s (persona) o 2–6 s (Ken Burns) y a `VIDEO_MAX_DURATION_SECONDS`.
- **Encuadre de las caras** (5.1): con los ojos separados un 28 % del ancho, la cara llenaba el fotograma y «Destacar la cara» apenas se notaba. Por defecto se separan un 18 % (cabeza y hombros), ajustable con `VIDEO_FACE_EYE_DISTANCE`. El destacado (5.2) protege una elipse que cubre la cabeza con el pelo y oscurece el resto un 40 % con un desenfoque ligero (uno fuerte arrastra la luz de la cara y deja un halo).
- **Generación automática** (9): el `worker` comprueba cada 5 minutos; dentro de la ventana encola un vídeo automático solo si no hay otro automático en cola o generándose (así los manuales siguen pasando delante), y al salir de ella cancela el que siga en cola. Una vez por noche marca los vídeos desactualizados (`VideoJob.stale`); la página de un vídeo lo recalcula al abrirse. El automático que sustituye a otro desactualizado lo guarda en `VideoJob.replaces` y lo borra al terminar bien. La activación por tipo de fuente está en `VideoSettings` (Administración → Vídeos).
- **Reproducciones** (11): se registran en el servidor cuando el navegador pide el vídeo desde el principio (o lo descarga), una vez por usuario y vídeo cada 30 minutos, en `VideoView`.
- **Espacio** (8.4): sin almacenamiento federado, `VIDEO_CLEANUP_FREE_RATIO` se mide sobre el disco del volumen `/data/videos`; por debajo, los automáticos se pausan y Administración lo muestra. El tamaño de un automático se estima con el promedio de bytes por segundo de los vídeos ya generados; tras generarlo se vuelve a comprobar el límite.
- **Morphing** (6.2 y 13): es una opción de «Paso de los años», no un estilo aparte. Los 478 puntos los da Face Mesh V2 (servicio común `scanner/services/face_mesh.py`, que también usa el [color de ojos](eye-color.md)) de MediaPipe convertido a ONNX ([fernandotonon/QtMeshEditor-facemesh-onnx](https://huggingface.co/fernandotonon/QtMeshEditor-facemesh-onnx), Apache-2.0; `models/face_landmarks.onnx`, origen y sha256 en `models/NOTICE.md`), ejecutado con `cv2.dnn` como YuNet y SFace, porque el paquete `mediapipe` arrastra `opencv-contrib-python`, incompatible con el `opencv-python-headless` del proyecto. El modelo solo localiza puntos en la cara real: el morphing es geometría (Delaunay, afín por triángulo y mezcla) y no genera nada. Los puntos se buscan sobre el fotograma ya alineado (recorte fijo alrededor de la plantilla); el destacado y el rótulo se aplican después del morphing. La deformación se calcula a media resolución y se amplía (es continua), unas 4 veces más rápido. Los vídeos automáticos no usan morphing.
