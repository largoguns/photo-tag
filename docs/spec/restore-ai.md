# Restaurar con IA

> Especificación de funcionalidad. Amplía [restaurar fotos](restore.md) con un segundo modo, **«Con IA»**, que usa modelos locales en la CPU del NAS. Reutiliza la medición, la ejecución de motores pesados de [más motores de coloreado](colorize-engines.md), y cambia dónde viven los modelos grandes: en una carpeta del NAS, descargados al desplegar.

## Objetivo

La restauración clásica limpia motas y corrige el color, pero se queda corta con lo que más se nota en las fotos antiguas: **arañazos y roturas grandes**, **fotos blandas o con mucho grano** y, sobre todo, **caras pequeñas y borrosas**.

Se añade un modo **«Con IA»** que combina modelos especializados, todos abiertos, locales y ejecutables en CPU:

| Paso | Modelo | Qué hace |
|---|---|---|
| Rellenar daños | LaMa (*big-lama*) | Reconstruye las motas y arañazos que marca la detección clásica y las roturas anchas, a partir de lo que los rodea (en lugar de `cv2.inpaint`) |
| Detalle y grano | Real-ESRGAN x2plus | Quita grano y ruido de escaneo y devuelve nitidez |
| Caras | CodeFormer (alternativa: GFPGAN v1.4) | Reconstruye caras pequeñas o borrosas |

Nada sale de casa ni cuesta dinero: todo corre en el `worker`, y por eso es **lento** (minutos por foto). Por eso se hace **de noche por defecto**: un administrador marca las fotos con defectos y se restauran solas; si corre prisa, puede pedir una en ese momento.

> El selector de modo se llama ahora «Clásica · rápida» / «IA en el NAS · de noche» / «IA de Google · de pago»: el tercero, de pago y opcional, está en [restaurar y colorear con IA de Google](ai-editing-gemini.md), que reutiliza esta cola nocturna y el aviso de la mañana.

## Principios

- **El original nunca se toca**, y la catalogación, las votaciones, la detección de caras, los embeddings (SFace) y los recortes de cara del juego se hacen **siempre sobre el original**, nunca sobre una versión restaurada con IA. Una cara reconstruida puede parecerse a otra persona, y no debe contaminar las sugerencias.
- **Honestidad**: los modelos de caras y de relleno **inventan** detalles plausibles, no necesariamente reales. La interfaz lo dice siempre que se vea una versión hecha con IA.
- **Fidelidad antes que espectacularidad**: los valores por defecto priorizan parecerse al original (fidelidad alta en caras, mezcla parcial en detalle).
- **Nada que el NAS no aguante**: cada modelo se mide en el propio NAS como los motores de coloreado, y si no cumple los límites ese paso no se ofrece.
- Los modelos se ejecutan **solo dentro del `worker`**. Nunca se descargan en tiempo de ejecución.

## Pasos del modo «Con IA»

Se aplican en este orden; cada uno se puede desactivar.

### 1. Daños: detectar y rellenar

1. **Máscara de daños**: unión de las máscaras clásicas ya existentes, `dust_mask` y `scratch_mask`, dilatada 2–3 px, y de la máscara de **roturas anchas**. La detección clásica no cambia.
   - **Roturas anchas** (solo en este modo): zonas donde se ha perdido la emulsión y asoma el papel, más anchas que un arañazo (la clásica solo admite 6 px). Se marcan las componentes que, a la vez, son mucho más claras que lo que las rodea (*top-hat* con un elemento de `min(ancho, alto) / 25` px, como mínimo 31, y subida de más de 60 de luminosidad), casi blancas (luminosidad > 170), alargadas (lado largo / lado corto ≥ 2,5: pendientes, botones y brillos son redondos), de más de 6 px de grosor y de un área mínima. Su borde está deshilachado, así que se dilatan 9 px en lugar de 2–3. Sobre un fondo claro no se detectan (no hay contraste), y ahí casi no se ven.
2. **Proteger caras**: dentro de los recuadros de cara del original, la máscara solo se conserva en componentes alargadas (arañazos), para no borrar ojos, bocas ni lunares.
3. **Relleno con LaMa**: para cada grupo de componentes de la máscara, un recorte con contexto alrededor (la zona dañada más un margen del 50 %, mínimo 256 px), escalado a 512 × 512, rellenado con LaMa y devuelto a su tamaño. Se pegan **solo los píxeles de la máscara**, con un borde suavizado de 2 px. Las zonas sin daños no pasan por el modelo.
   LaMa también rellena las **esquinas redondeadas** que deja el recorte de las copias, al escanear ([esquinas redondeadas](rounded-corners.md)), con las cuatro esquinas en una sola pasada.
4. Si la máscara cubre más del 25 % de la foto, el paso se omite y se avisa («Demasiado daño para repararlo automáticamente»), porque LaMa inventaría media foto.

### 2. Color y contraste

Los pasos 3 y 4 de la [restauración clásica](restore.md#3-color-desvaído-y-dominantes-solo-fotos-en-color) (color desvaído y contraste), con las mismas opciones. Van antes del detalle para que Real-ESRGAN trabaje sobre la foto ya corregida.

El **contraste** se calcula como el clásico, pero sobre una copia suavizada (desenfoque gaussiano de `min(ancho, alto) / 400` px, como mínimo 3), y se suma a la foto como cambio de luminosidad. Así ganan contraste las formas y los tonos, pero no se refuerzan el grano ni la textura fina del papel (las rayas del papel gofrado), que el clásico amplifica al estirar cada píxel. El grano lo trata el paso de detalle.

### 3. Detalle y grano

1. Real-ESRGAN x2plus sobre la foto entera, **por teselas** (512 px con 32 px de solape, para que la memoria no dependa del tamaño de la foto). El modelo necesita lados pares: una tesela impar (el borde de una foto de ancho o alto impar) se amplía por reflejo y se recorta después.
2. El resultado (el doble de grande) se reduce a las dimensiones originales con `INTER_AREA`. **La variante tiene siempre el tamaño del original** (lo necesitan los recuadros de cara).
3. Se mezcla con la entrada según la intensidad: baja 40 %, **media 70 %** (por defecto), alta 100 %. Real-ESRGAN tiende a dejar texturas de «pintura»; la mezcla lo evita.
4. En fotos monocromas o sepia, el modelo recibe la luminancia como RGB gris y se conserva el tono original (solo se sustituye la luminancia).

### 4. Caras

1. Caras **detectadas de nuevo** con YuNet sobre la foto de este punto (dentro de los recuadros conocidos, ampliados un 30 %), porque hacen falta los 5 puntos (ojos, nariz, boca) para alinear. Una cara de la catalogación sin detección se deja como está.
2. Se omiten las caras de menos de `RESTORE_AI_FACE_MIN_PX` (por defecto 24 px de alto): a ese tamaño el modelo se inventaría la cara entera. Como mucho `RESTORE_AI_FACE_MAX` caras por foto (20), de mayor a menor.
3. Alineación a 512 × 512 con la plantilla FFHQ de 5 puntos (`cv2.estimateAffinePartial2D`), **CodeFormer** con fidelidad `w` (deslizador «Fidelidad», por defecto **0,7**: más alto, más parecido al original), y vuelta con la transformación inversa.
4. Pegado con una máscara elíptica suavizada; además, se mezcla con la cara de partida al 85 % para conservar algo de la textura real. En fotos monocromas, solo se sustituye la luminancia.
5. Se guarda en las opciones cuántas caras se reconstruyeron (`faces_restored`).

Motor de caras configurable con `RESTORE_AI_FACE_ENGINE`: `codeformer` (por defecto) o `gfpgan`. **Licencia**: CodeFormer se distribuye con la *S-Lab License 1.0*, que solo permite uso **no comercial**; es válido para el uso familiar de PhotoTag. GFPGAN (Apache-2.0) es la alternativa si algún día el uso cambia. Dejarlo indicado en `models/NOTICE.md`.

## Modelos: ya convertidos, descargados al desplegar en una carpeta del NAS

### Sin conversiones propias

Se usan modelos **ya publicados en ONNX** por sus autores o por proyectos conocidos, en lugar de convertir los pesos de PyTorch:

| Modelo | Origen del ONNX | Licencia | Tamaño aprox. |
|---|---|---|---|
| LaMa | `Carve/LaMa-ONNX` (Hugging Face), `lama_fp32.onnx`: es el que usa el OpenCV Model Zoo (`opencv/inpainting_lama`) con OpenCV 5, así que debería ir con `cv2.dnn` | Apache-2.0 | 208 MB |
| Real-ESRGAN x2plus | Repositorio de modelos de FaceFusion (`facefusion/models` en Hugging Face o las Releases de `facefusion-assets`) | BSD-3-Clause | 70 MB |
| CodeFormer | Ídem | S-Lab License 1.0 (no comercial) | 377 MB |
| GFPGAN v1.4 | Ídem | Apache-2.0 | 340 MB |

- El agente **comprueba** cada fichero antes de fijarlo: que exista, su licencia, su entrada y salida (con `onnx` o abriéndolo con OpenCV), y que dé un resultado correcto sobre una foto de prueba. Si una URL no está, busca el mismo modelo en otra fuente reconocida y lo anota.
- Cada URL se fija a una **revisión concreta** (commit de Hugging Face o etiqueta de Release, nunca `main`/`latest`) y a su **sha256**.
- **Solo ONNX**: nunca `.pth`, `.pt`, `.ckpt` ni `.bin` de PyTorch, porque son *pickles* que pueden ejecutar código al abrirse. El script de descarga rechaza cualquier otra extensión.
- Si un modelo no se encuentra en ONNX, su paso queda fuera de esta versión (no se convierte). Por eso se descarta el detector de arañazos de *Bringing Old Photos Back to Life*, que no está publicado en ONNX.

### Dónde viven: una carpeta del NAS

- Nueva carpeta del host **`HOST_MODELS_DIR`** (por ejemplo, junto a las demás carpetas de datos de PhotoTag), montada en `web` y `worker` en **`/data/models` de solo lectura**. Variable `REMOTE_MODELS_DIR=/data/models` en la aplicación.
- **Todos los modelos viven en esa carpeta**, también los pequeños (YuNet, SFace, MobileNetV2, Face Mesh y los de coloreado `zhang2016`, `zhang2017` y `ddcolor`, en la Release `models-v2`): ninguno está en el repositorio ni en la imagen, que se clona y construye antes en cada despliegue. Todas las rutas de modelos parten de `REMOTE_MODELS_DIR`; en local es la carpeta `models/` del repositorio, ignorada por git y rellenada con `python scripts/fetch_models.py models/remote.json models` (los tests lo piden si falta alguno).
- Los modelos de la Release `models-v1` (`deoldify`, `ddcolor_large`) **pasan también a la carpeta**: el Dockerfile deja de descargarlos, la imagen pesa medio giga menos y se construye antes.
- Así los modelos sobreviven a las reconstrucciones de la imagen y no se descargan de nuevo en cada despliegue.

### Cuándo se descargan: al desplegar

- Nuevo servicio de un solo uso **`models`** en `docker-compose.yml`, con la misma imagen: ejecuta `python scripts/fetch_models.py models/remote.json /data/models` con la carpeta montada en **lectura y escritura**, en la red `egress`, con `restart: "no"`. No publica puertos.
- El `worker` depende de él con `condition: service_completed_successfully`: cada despliegue desde Portainer comprueba los modelos antes de arrancar el `worker`.
- `fetch_models.py` (solo biblioteca estándar, el actual adaptado):
  - descarga solo lo que **falta o no coincide** con su sha256;
  - escribe en `nombre.part` y renombra al acabar, para no dejar nunca un fichero a medias;
  - si una descarga falla, lo avisa y **termina bien** igualmente: el `worker` arranca y ese paso o motor queda no disponible (Administración lo muestra);
  - no borra nada, pero lista los ficheros que ya no están en `remote.json` para que el administrador los borre a mano.
- Nunca se descarga nada desde la aplicación en marcha: la regla «nunca en tiempo de ejecución» se mantiene.
- `models/remote.json` añade a cada entrada la licencia y la revisión de origen.

### Ejecutarlos

- Primero con **OpenCV (`cv2.dnn`)**, como el resto de modelos.
- Si alguno no carga en `cv2.dnn` o da un resultado incorrecto (lo más probable es CodeFormer, que lleva un transformer), se añade **`onnxruntime`** (CPU) como única dependencia nueva, solo para esos modelos.
- `models/NOTICE.md`: por cada modelo, origen y revisión exacta, sha256, tamaño, licencia (con su texto cuando lo pida), entrada y salida, con qué se ejecuta, y la indicación de que el ONNX es de terceros y no se ha convertido aquí.

## Recursos y tiempos

Estimaciones para una foto de 2000 × 1500 en el i3 del NAS (2 núcleos para el `worker`), **sin medir**:

| Paso | Estimación |
|---|---|
| Rellenar daños | 5–10 s por zona |
| Detalle y grano | 3–5 min |
| Caras | 15–30 s por cara |
| **Total** | **unos 5–8 min por foto** (unas 50–70 por noche) |

- Comando **`python manage.py restore_benchmark [--step NOMBRE]`**, igual que `colorize_benchmark`: cada paso en un proceso aparte sobre la imagen de prueba, con tiempo y memoria máxima en `RestoreStepBenchmark`. Se ejecuta solo la primera vez que el `worker` arranca con un modelo nuevo o con otra versión, de noche.
- Un paso se ofrece si su modelo está presente, su memoria no pasa de `COLORIZE_MAX_MEMORY_MB` y su tiempo no pasa de `RESTORE_AI_MAX_SECONDS`. Si ningún paso se ofrece, el modo «Con IA» no aparece.
- Las tareas «Con IA» son **pesadas**, con las mismas reglas que el coloreado pesado: no coinciden con un vídeo, cargan cada modelo al empezar su paso y lo liberan al acabarlo (`malloc_trim`), y respetan `COLORIZE_THREADS`. El pico de memoria debe quedar por debajo de los 4 GB del `worker`.
- Tiempo máximo por tarea: `RESTORE_AI_MAX_SECONDS` (por defecto 1200 s).
- Los tiempos medidos se usan en la interfaz para estimar cuánto tardará una foto o un lote.

## Cola y horario: de noche por defecto

La restauración con IA es **una tarea nocturna por defecto**. Solo los **administradores** la piden (la clásica sigue disponible para todos, como hoy).

- **Marcar para restaurar**: un administrador marca una foto (o varias) como **«Con defectos · restaurar esta noche»**, con el preajuste «Automático» o con sus ajustes. Queda en la cola nocturna.
- **Franja nocturna**: la cola se procesa solo dentro de `RESTORE_AI_HOURS` (por defecto `1-7`), por orden de marcado, hasta `RESTORE_AI_NIGHTLY_MAX` fotos por noche (por defecto 60). Lo que quede sigue la noche siguiente. Si al acabar la franja hay una foto a medias, termina (no se corta) y no se empieza otra.
- **Restaurar ahora**: un administrador puede pedir que una foto se restaure **en ese momento**. Pasa por delante de toda la cola y empieza en cuanto el `worker` termine la tarea pesada en curso (no la interrumpe), a cualquier hora. Se muestra la estimación («unos 6 min») y se avisa al terminar. Si la foto ya estaba marcada para la noche, sale de esa cola.
- Una foto marcada muestra el aviso «Se restaurará esta noche», con «Restaurar ahora» y «Quitar de la cola».
- **Por la mañana**, los administradores reciben un aviso resumen: «Esta noche se restauraron 42 fotos» (con enlace a la galería filtrada por «Restauradas esta noche»), y los fallos si los hubo. Usa el sistema de avisos existente, sin avisos por foto.
- Si se gira, recorta o reprocesa el original de una foto marcada, sigue marcada y se restaura con el original nuevo.
- Las tareas se pueden cancelar; las reglas de tareas pesadas (no coincidir con un vídeo, un modelo cargado cada vez) se aplican igual de noche y «ahora».

## Datos

- `PhotoVariant` de tipo **`restored`** con motor **`ai`** (además del actual `classic`). Se mantiene **una versión restaurada por foto**: generar en un modo sustituye a la del otro.
- `options` guarda los pasos activos, intensidades, fidelidad, motor de caras, `faces_restored`, el porcentaje de máscara y la versión (sha256 corto) de cada modelo usado.
- `RestoreJob` añade `mode` (`classic` / `ai`) y `schedule` (`night` / `now`), con `requested_by` y fecha de marcado (orden de la cola nocturna). Marcar una foto crea su tarea `night`; «Restaurar ahora» la pasa a `now` o crea una. Como mucho una tarea IA pendiente por foto.
- `RestoreStepBenchmark`: paso, segundos, MB, fecha, versión del modelo, estado.

## Interfaz

### Hoja «Restaurar»

- Arriba, selector de modo: **«Clásica · rápida»** / **«IA en el NAS · de noche»**. El modo IA solo aparece a los administradores y si algún paso se ofrece.
- En «Con IA», el preajuste «Automático» activa todos los pasos ofrecidos. La sección «Ajustar» añade:
  - «Reparar arañazos y roturas» (sí/no),
  - «Color y contraste» (como en la clásica),
  - «Detalle y grano»: no / baja / media / alta,
  - «Mejorar caras» (sí/no) y «Fidelidad» (deslizador, de «Más nítida» a «Más fiel»).
- Texto fijo bajo el modo IA: «La IA reconstruye detalles que no se ven en la foto. Puede no ser exacto, sobre todo en las caras.»
- Si algún paso no se ofrece todavía, la hoja lo dice en vez de omitirlo sin más: «Aún no disponible: Detalle y grano (se mide esta noche) · Mejorar caras (se mide esta noche)». Los motivos: «falta el modelo», «se mide esta noche» (sin medir) y «no cabe en el NAS» (la medición falló o supera los límites). Una tarea pedida entonces se hace sin esos pasos.
- **Vista previa** en modo IA: un recorte de 512 px alrededor de la cara más grande (o de la zona con más daños si no hay caras), con todos los pasos. Tarda medio minuto o más, así que se pide con un botón «Ver vista previa» (no al cambiar cada opción), con indicador de progreso por HTMX, y se muestra en el comparador antes/después. Pasa por delante de cualquier tarea en cola, pero no interrumpe la que esté en marcha.
- Dos botones en modo IA: **«Restaurar esta noche»** (principal) y **«Restaurar ahora»** (secundario, con la estimación: «unos 6 min»).

### Vista de foto

- El selector sigue siendo **«Original · Restaurada · Color»**. En una restaurada con IA, el aviso discreto dice «Restaurada con IA» y, si hubo caras, «Caras reconstruidas: pueden no ser exactas».
- El panel de la versión muestra el modo, los pasos y la fidelidad usados.
- Los recuadros de cara siguen ocultos en las versiones, como ahora.

### Galería y lote

- Filtro «Restauradas» con subfiltro «Con IA».
- Filtro **«En cola para esta noche»** (administradores).
- Selección de la galería y página de evento: «Restaurar N fotos» permite elegir el modo; en IA, **«Marcar para restaurar de noche»**, con el número de noches estimado («unas 3 noches»). En lote no hay «ahora».
- Administración → «Coloreado y restauración»: cada paso del modo IA con su tiempo, memoria, fecha y estado (como los motores de coloreado), número de fotos restauradas con IA, fotos en la cola nocturna con noches estimadas, resultado de la última noche y botón «Marcar todas las Para restaurar».

### Colorear a partir de la restaurada

Funciona igual con una restaurada con IA (y es donde más se nota). La coloreada guarda de qué partió.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `RESTORE_AI_ENABLED` | `true` | Ofrecer el modo «Con IA» (si además algún paso pasa la medición) |
| `RESTORE_AI_FACE_ENGINE` | `codeformer` | `codeformer` o `gfpgan` |
| `RESTORE_AI_FACE_MIN_PX` | `24` | Alto mínimo de una cara para reconstruirla |
| `RESTORE_AI_FACE_MAX` | `20` | Máximo de caras reconstruidas por foto |
| `RESTORE_AI_MAX_SECONDS` | `1200` | Tiempo máximo por foto (y límite de la medición) |
| `HOST_MODELS_DIR` | (obligatoria) | Carpeta del NAS con los modelos grandes (servicios `models` y `worker`) |
| `REMOTE_MODELS_DIR` | `/data/models` | Ruta de esa carpeta dentro de los contenedores |
| `RESTORE_AI_HOURS` | `1-7` | Franja de la cola nocturna |
| `RESTORE_AI_NIGHTLY_MAX` | `60` | Máximo de fotos de la cola nocturna por noche |

Solo en el `worker` (y en `web` las que necesite la interfaz para decidir qué ofrecer, si no lo lee de la base de datos).

## Tests

Sin modelos reales (con sustitutos que devuelven la entrada o un valor fijo), salvo los marcados como lentos:

- Relleno: solo cambian los píxeles de la máscara; con más del 25 % de máscara el paso se omite y se avisa.
- La máscara dentro de una cara conserva los arañazos alargados y descarta las motas redondas.
- Roturas anchas: una rotura clara y ancha sobre una zona oscura entra en la máscara; un pendiente redondo, una línea fina y el fondo claro no; una foto sin roturas da una máscara vacía.
- Contraste: sube el contraste de las formas sin reforzar la textura fina del papel (el clásico sí la refuerza); en sepia conserva el tono.
- Una tesela de lados impares se procesa con un modelo que solo admite lados pares y vuelve con el doble de su tamaño.
- Detalle: la variante tiene las dimensiones del original; la mezcla respeta la intensidad; en monocromo solo cambia la luminancia.
- Teselas: una imagen procesada por teselas con un sustituto identidad es igual a la original (sin costuras).
- Caras: alinear y deshacer la alineación con un sustituto identidad devuelve la misma cara (error pequeño); se omiten las caras por debajo del mínimo; como mucho `RESTORE_AI_FACE_MAX`; `faces_restored` correcto.
- **Nunca** se calculan embeddings, recortes de cara ni sugerencias a partir de una variante.
- Un paso sin modelo o que no pasa la medición no se ofrece; sin pasos, no aparece el modo IA. La hoja dice qué pasos no están disponibles y por qué.
- Cola: las tareas `night` solo se toman dentro de `RESTORE_AI_HOURS`, por orden de marcado y hasta `RESTORE_AI_NIGHTLY_MAX`; una tarea a medias al acabar la franja termina y no empieza otra; `now` se toma a cualquier hora y antes que cualquier `night`; «Restaurar ahora» sobre una foto marcada no la duplica; una tarea IA no coincide con un vídeo.
- Permisos: solo los administradores ven el modo IA, marcan y piden «ahora»; los colaboradores ven las versiones resultantes.
- Aviso resumen de la mañana: uno por noche con fotos restauradas, con el número correcto y los fallos.
- Generar en un modo sustituye la variante del otro.
- Lentos (se saltan si falta el modelo): cada ONNX abre con su motor y, sobre la foto de prueba, devuelve una salida con la forma y el rango esperados.
- `fetch_models.py`: no vuelve a descargar un fichero correcto; descarga de nuevo uno con otro sha256; no deja `.part`; rechaza extensiones que no sean `.onnx`; una descarga fallida no hace fallar el proceso.
- Revisión visual de la hoja con los dos modos, la vista previa y los avisos en 390 px y 1440 px.

## Criterios de aceptación

1. Una foto con arañazos y una rotura queda reparada con el modo IA sin borrar ojos ni detalles finos.
2. Una foto de grupo con caras pequeñas y blandas gana nitidez en las caras sin que dejen de parecerse a quien son (fidelidad por defecto), y la vista lo avisa.
3. Una foto con grano de escaneo queda más limpia sin aspecto de pintura con la intensidad media.
4. Administración muestra el tiempo y la memoria medidos de cada paso en el NAS, y el `worker` nunca pasa de su límite de memoria.
5. Un administrador marca 150 fotos y se restauran solas en varias noches, sin interferir con los vídeos; por la mañana recibe el resumen.
6. Un administrador pide «Restaurar ahora» una foto a media tarde y la tiene en unos minutos.
7. La catalogación, las caras y las sugerencias siguen basándose en el original.

## Fuera de alcance

- Modelos generativos de edición (FLUX Kontext, Gemini, «Reimaginar»): no caben en el NAS y los de pago tienen coste.
- Los modelos de *Bringing Old Photos Back to Life* (detector de arañazos y restauración global): no están publicados en ONNX y habría que convertirlos.
- Convertir pesos de PyTorch dentro del proyecto.
- Ampliar la resolución (×2, ×4) como versión aparte.
- Usar Claude u otras APIs externas.

## Cambios en otros ficheros de la especificación

- `README.md`: añadir la fila de `restore-ai.md` tras la de `restore.md`.
- `restore.md`: en «Objetivo», indicar que este es el modo «Clásica» y enlazar a `restore-ai.md` para el modo «Con IA»; quitar de «Fuera de alcance» la restauración con modelos de IA y poner el enlace.
- `colorize-engines.md`: mencionar que la medición y las reglas de tareas pesadas se comparten con `restore-ai.md`.
- `colorize-engines.md`: en «Modelos grandes», los de la Release pasan a la carpeta `HOST_MODELS_DIR` y se descargan con el servicio `models`, no al construir la imagen.
- `deploy.md`: crear la carpeta `HOST_MODELS_DIR` con el propietario de las demás, el servicio `models`, las nuevas variables y qué hacer si una descarga falla (volver a desplegar).
