# Restaurar y colorear con IA de Google (Gemini)

> Especificación de funcionalidad. Añade un **motor de pago opcional** a la [restauración](restore.md) y al [coloreado](colorize.md): los modelos de imagen de Gemini («Nano Banana»). Reutiliza la cola nocturna y el aviso de la mañana de [restaurar con IA](restore-ai.md), y los estilos de [más motores de coloreado](colorize-engines.md). Guía de configuración: `docs/deployment.md`, sección 7h.

## Objetivo

Los modelos locales mejoran la restauración, pero no llegan al resultado de los modelos generativos grandes. Gemini restaura y colorea fotos antiguas con muy buena calidad y respetando las caras, a unos céntimos por foto.

Se añade como **un motor más**, con el mismo planteamiento de siempre:

- Una foto se ve **tal cual** y se alterna con su versión **restaurada** y su versión **coloreada**. Que una versión venga de Gemini no cambia nada de eso.
- Restaurar con Gemini produce **la** versión restaurada de la foto (sustituye a la clásica o a la de IA local, como ya pasa entre modos).
- Colorear con Gemini es **un estilo más** de coloreado («IA de Google»), que convive con los demás estilos.

## Principios

- **El saldo es solo para fotos**: restaurar y colorear. Nada más de la aplicación llama a Gemini.
- **Apagado mientras no haya clave.** Sin `GEMINI_API_KEY`, el motor no aparece en ningún sitio.
- **Gasto acotado por tres barreras**: saldo prepagado en Google sin recarga automática, tope mensual del proyecto en AI Studio y presupuesto de la propia aplicación (`GEMINI_MONTHLY_BUDGET_USD`). La aplicación **nunca** envía una petición que haga pasar su presupuesto.
- **De noche y por lotes por defecto** (la API por lotes cuesta la mitad). Un administrador puede pedir una foto **ahora**, a precio normal.
- **Solo administradores** piden versiones con Gemini. Los colaboradores ven las versiones resultantes.
- **El original nunca se toca**, y la catalogación, la detección de caras, los embeddings, los recortes de cara del juego y las sugerencias se hacen siempre sobre el original.
- **Honestidad**: el modelo inventa detalles plausibles. Toda versión hecha con Gemini lo indica.
- **Privacidad**: solo se envía la imagen (sin metadatos) y unas instrucciones fijas, nunca nombres, fechas, lugares ni otros datos de la catalogación. Solo con una clave de un proyecto **de pago** (en el tramo de pago Google no usa los datos para mejorar sus productos). La clave vive **solo en el `worker`**.
- **Motor intercambiable**: el código habla con un «proveedor de edición de imagen». Gemini es el primero; añadir otro (FLUX, Qwen…) no debe tocar ni la cola ni la interfaz.

## Proveedor de edición de imagen

Interfaz en `scanner/services/ai_edit/` (`base.py`), implementada por `gemini.py`:

- `available()`: configurado o no (y por qué no).
- `price(operation, size, batch)`: coste estimado por imagen en USD.
- `edit(image, operation, options)`: una petición inmediata; devuelve la imagen o un error tipificado.
- `submit_batch(items)` / `poll_batch(id)` / `fetch_batch(id)`: lotes asíncronos.
- Errores tipificados: `Transient` (reintentar), `Refused` (el proveedor no devuelve imagen: filtro de seguridad u otro motivo), `QuotaExceeded` (límite de peticiones o tope de gasto de Google), `NoCredit` (sin saldo), `AuthError` (clave inválida o revocada).

### Gemini

- SDK oficial **`google-genai`** (nueva dependencia, solo para esto).
- Modelos configurables:
  - `GEMINI_MODEL` (por defecto `gemini-3.1-flash-image`, «Nano Banana 2»),
  - `GEMINI_MODEL_PRO` (por defecto `gemini-3-pro-image`, «Nano Banana Pro»; opcional, para fotos especiales).
  - El agente comprueba en la documentación de Google los identificadores vigentes al implementarlo.
- Petición: la imagen y las instrucciones; `response_modalities=["IMAGE"]` (sin texto), una sola imagen de salida, `image_config` con `aspect_ratio` e `image_size`.
- **Tamaño de salida**: `GEMINI_RESTORE_SIZE` y `GEMINI_COLORIZE_SIZE`, las dos por defecto `1K`, como lo que devuelve el chat de Gemini sin pedir tamaño.
- **Precios** en una tabla del código (USD por imagen de salida, más la entrada), sobreescribible por `GEMINI_PRICES` (JSON) por si Google los cambia. Valores de partida, a verificar en la página de precios:

| Modelo | Tamaño | Normal | Lote (50 %) |
|---|---|---|---|
| `gemini-3.1-flash-image` | 1K | 0,067 $ | 0,034 $ |
| `gemini-3.1-flash-image` | 2K | 0,101 $ | 0,051 $ |
| `gemini-3-pro-image` | 1K/2K | 0,134 $ | 0,067 $ |

  La imagen de entrada cuenta unos 1.120 tokens (menos de 0,001 $); se suma igualmente.
- **Coste real**: cada respuesta trae el uso de tokens (`usage_metadata`). Se guarda junto al estimado y es el que cuenta en el presupuesto cuando está disponible.

### Encuadre: entrar y salir con el mismo tamaño

Gemini trabaja con proporciones fijas (1:1, 2:3, 3:2, 3:4, 4:3, 4:5, 5:4, 9:16, 16:9, 21:9). Las fotos escaneadas tienen cualquier proporción, y la variante debe tener **las dimensiones exactas del original**:

1. Se elige la proporción admitida más cercana y se **rellena** la foto hasta ella con un borde de color neutro (gris medio), centrada. Se guarda el rectángulo de la foto.
2. Se envía reducida al tamaño de entrada razonable (lado mayor 2048 px), como JPEG de calidad 92 **sin metadatos**.
3. A la vuelta, se recorta el rectángulo de la foto y se escala a las dimensiones originales.
4. **Comprobación de alineación**: se compara la vuelta con el original (ECC sobre la luminancia reducida, como en [antes y ahora](then-and-now.md)). Si el modelo ha desplazado, girado o reencuadrado la foto, se corrige con la transformación encontrada. Si no se puede alinear (correlación por debajo de `GEMINI_ALIGN_MIN`, por defecto 0,6), la tarea falla con «La IA cambió el encuadre» y se puede reintentar (cuenta el gasto).

### Instrucciones (prompts)

Fijas, **en español**, **palabra por palabra** las dos que dieron buen resultado probadas a mano en el chat de Gemini, y las **mismas** que las del panel «Editar con IA» ([versiones externas](external-versions.md)). Viven en `scanner/services/ai_edit/prompts.py`; `catalog/services/external_prompts.py` las reutiliza. No se les añade nada más: ni frases propias ni datos de la catalogación. Lo único opcional es la pista de color del administrador. Versionadas (`PROMPT_VERSION = 3`, guardado como `prompt_version` en las opciones de la variante).

- **Restaurar**:

  > Restaura esta fotografía antigua. Corrige solo sus defectos: arañazos, polvo, manchas, roturas, pliegues, zonas desvaídas y falta de nitidez. No cambies nada más. Mantén exactamente el mismo encuadre, la misma proporción y el mismo tamaño que la original, sin recortar, sin girar y sin añadir bordes. No inventes ni añadas detalles, personas ni objetos, y no modifiques caras, expresiones, peinados, ropa ni posturas. Si la foto es en blanco y negro o sepia, mantenla así. Devuélveme solo la imagen restaurada.

- **Colorear la restaurada** (paso 2, en la misma conversación, ver «Restaurar y colorear: la conversación del chat»):

  > Ahora colorea la imagen restaurada que acabas de generar. Usa colores realistas y propios de la época de la foto, con tonos de piel naturales. Cambia solo el color: mantén exactamente el mismo encuadre, la misma proporción y el mismo tamaño, y no modifiques ningún detalle, cara ni forma. Devuélveme solo la imagen coloreada.

- **Colorear sin esa conversación** (el original, o una restaurada que no salió de una conversación con el mismo modelo): el mismo texto empezando por «Colorea esta fotografía.» en lugar de «Ahora colorea la imagen restaurada que acabas de generar.», con la imagen en la petición.
- **Pista opcional** del administrador, hasta 200 caracteres («el vestido de la novia era marfil», «el coche era rojo»), añadida al final como «Datos de color: …» solo si se escribe. Se guarda en las opciones para regenerar.

### Sin retoques: la imagen de Google tal cual

Lo que se guarda es **la imagen que devuelve Google tal cual**, como en el chat: solo se recoloca en el encuadre de la foto y se lleva a sus dimensiones exactas (ver «Encuadre»). No se mezcla con el original ni se toma solo el color, ni al restaurar ni al colorear. La hoja lo dice: «La IA de Google reconstruye la foto: puede cambiar detalles. El original no se toca.».

La única excepción son **los ojos** de las coloreadas: después se les pone el color de ojos de cada persona ([color de ojos](eye-color.md)), y la imagen de Google tal cual se guarda en `raw_key` («Ver sin ajustar»). Las instrucciones no cambian.

### Restaurar y colorear: la conversación del chat

En el chat, el paso 2 se escribe en la misma conversación, y la IA colorea **su propia restauración**. PhotoTag hace lo mismo por la API:

1. La petición de restaurar es la foto y las instrucciones de restaurar. La respuesta del modelo se guarda **tal como llega** (todas sus partes, con sus firmas: los modelos Gemini 3 las necesitan para seguir la conversación) en un fichero junto a la restaurada (`<clave>.chat.json`, con el modelo, las instrucciones y el encuadre), que se borra con ella.
2. Colorear esa restaurada (a la vez o más tarde, con «Usar la versión restaurada») manda la conversación entera: la foto con las instrucciones de restaurar, la respuesta del modelo y, después, solo las instrucciones del paso 2. La respuesta se recoloca en el encuadre de la foto y se alinea con la restaurada.
3. Si no hay conversación (la restaurada es clásica, de IA en el NAS, subida a mano o de antes de este cambio), si el modelo elegido no es el que restauró (las firmas solo valen para el mismo) o si la foto ha cambiado desde entonces (girada), el coloreado es una petición aparte con la restaurada y «Colorea esta fotografía…».

La variante coloreada guarda `conversation` (si continuó la conversación) en sus opciones. Lo mismo vale para una restaurada guardada desde una prueba (`ai_edit_trial`).

## Cola, horario y presupuesto

Reutiliza la cola nocturna de [restaurar con IA](restore-ai.md#cola-y-horario-de-noche-por-defecto): tareas `night` / `now`, marcado por administradores y aviso resumen de la mañana. Las tareas de Gemini **no ocupan el `worker`** (el trabajo lo hace Google), así que no compiten con las pesadas ni con los vídeos: solo el pre y posprocesado, que son segundos.

### De noche, por lotes

1. A las `GEMINI_BATCH_HOUR` (por defecto 1:00), el `worker` reúne las tareas `night` de Gemini por orden de marcado.
2. **Reserva** el coste estimado de cada una mientras quepa en lo que queda del presupuesto del mes. Las que no caben se quedan para el mes siguiente (y se avisa a los administradores una sola vez: «Presupuesto de IA del mes agotado: N fotos esperan a enero»).
3. Las envía como **un lote** a la API por lotes de Gemini (peticiones en línea si caben en el límite de tamaño, si no un JSONL subido con la API de ficheros), con una clave por tarea.
4. Consulta el estado cada `GEMINI_BATCH_POLL_MINUTES` (15). Google apunta a 24 h, aunque suele tardar mucho menos. Al terminar, importa cada resultado: posprocesa, crea la variante, apunta el coste real y libera la reserva.
5. **Salvaguardas**:
   - si un lote no termina en `GEMINI_BATCH_TIMEOUT_HOURS` (36), se cancela y sus tareas vuelven a la cola (sin coste, salvo lo que Google informe);
   - si el coste real de un lote supera el doble del estimado, se **pausa el motor** y se avisa a los administradores (se han dado casos de lotes que devuelven y cobran varias imágenes por petición);
   - una tarea cuyo resultado no trae imagen queda como `Refused` con el motivo que dé Google.
6. El resumen de la mañana incluye las fotos hechas con Gemini y lo gastado («Esta noche: 38 fotos restauradas, 12 con IA de Google (0,61 $)»).

### Ahora

«Restaurar ahora» / «Colorear ahora» con Gemini hace una petición normal (precio completo) en cuanto el `worker` la recoge, sin esperar a tareas pesadas. Antes de confirmar se muestra el coste: «Esto cuesta unos 0,10 $ de tu saldo de IA (quedan 3,40 $ este mes)». Si no cabe en el presupuesto, el botón aparece desactivado con el motivo.

### Presupuesto

- Modelo `AiUsage`: tarea, proveedor, modelo, operación, tamaño, lote o no, coste estimado, coste real, estado (`reserved`, `charged`, `released`), fecha.
- **Gastado del mes** = suma de `charged` (real si existe, si no estimado) + `reserved`, en el mes natural de `TIME_ZONE`.
- Antes de cualquier envío: si gastado + coste estimado > `GEMINI_MONTHLY_BUDGET_USD`, no se envía. Esta comprobación y la reserva van en una transacción con bloqueo, para que dos tareas no se cuelen a la vez.
- Los reintentos también cuentan.
- `QuotaExceeded` o `NoCredit` → **motor en pausa** hasta el día siguiente (o hasta que un administrador pulse «Reanudar»), las tareas vuelven a la cola y se avisa: «Google ha rechazado las peticiones: sin saldo o tope alcanzado. Revisa AI Studio».
- `AuthError` → motor en pausa hasta que se cambie la clave y se reinicie; aviso «La clave de Gemini no es válida».
- `Transient` → hasta 3 reintentos con espera creciente.

### Operación de texto: preguntas de las anécdotas

El proveedor tiene además `text(prompt) -> (texto, tokens de entrada, tokens de salida)`, con el razonamiento al mínimo y unos 60 tokens de salida, para la pregunta del juego de las anécdotas ([dictado y pregunta del juego](anecdote-voice-and-question.md)). Usa `GEMINI_TEXT_MODEL`, va en peticiones inmediatas desde el `worker` y cuenta en el mismo presupuesto con la operación `anecdote_question` («Preguntas de anécdotas» en Administración → «IA de pago»): se reserva antes, se cobra por los tokens reales y se libera si falla. Su precio por millón de tokens está en la tabla `PRICES` y se puede sustituir con `GEMINI_PRICES`.

### Disponibilidad sin exponer la clave

La clave solo está en el `worker`. Al arrancar y cada hora, el `worker` escribe en la base de datos el estado del motor (`AiProviderStatus`: configurado, modelos, en pausa y por qué, última comprobación). `web` decide qué ofrecer leyendo ese estado, sin conocer la clave. «Comprobar conexión» en Administración pide al `worker` una llamada **gratuita** (listar modelos) y guarda el resultado.

## Datos

- `PhotoVariant`:
  - restaurada: `kind=restored`, `engine=gemini`. Sigue habiendo **una restaurada por foto**: generarla sustituye a la clásica o a la de IA local, y al revés.
  - coloreada: `kind=colorized`, `engine=gemini`. Un estilo más; convive con los otros.
  - `options`: modelo, tamaño, lote o no, `prompt_version`, pista, si continuó la conversación (`conversation`), de qué versión partió, correlación de alineación, coste.
- `ColorizeJob`: las operaciones existentes (`restore`, `colorize`) con `engine=gemini`, la planificación `night`/`now` ya existente, y `provider_batch` (identificador del lote de Google) y `provider_request_key`.
- `AiUsage` y `AiProviderStatus`, como arriba.

## Interfaz

### Hoja «Restaurar»

- El selector de modo añade **«IA de Google»**: «Clásica · rápida» / «IA en el NAS · de noche» / **«IA de Google · de pago»**. Solo para administradores y si el motor está disponible.
- En «IA de Google»:
  - calidad: **«Normal»** (Nano Banana 2, por defecto) / **«Máxima»** (Nano Banana Pro, si `GEMINI_MODEL_PRO` está configurado), con el precio de cada una;
  - «Restaurar y colorear a la vez» (solo en fotos monocromas o sepia): **dos peticiones**, restaurar y después colorear la restaurada en la misma conversación, como en el chat. «Ahora», una tras otra; de noche, la de color va en un **segundo lote esa misma noche**, en cuanto se importa la restauración. Las dos se reservan del presupuesto antes de enviar la primera: si no caben ambas, no se envía ninguna. Si la restauración falla, la de color no se hace y se libera su reserva. La hoja muestra el precio de las dos;
  - campo de **pista** opcional (solo si colorea);
  - texto fijo: «La IA de Google reconstruye la foto: puede cambiar detalles. El original no se toca.»;
  - botones **«Restaurar esta noche · 0,03 $»** (principal) y **«Restaurar ahora · 0,07 $»** (a 1K).
- Sin vista previa: el resultado es la vista previa (se puede borrar o regenerar).

### Hoja «Colorear»

- Nuevo estilo **«IA de Google»** en las tarjetas de estilos, con el precio, la pista opcional y «Usar la versión restaurada» (como los demás). Desde una restaurada de Google, continúa su conversación.
- Botones «Colorear esta noche» y «Colorear ahora», como en restaurar.

### Vista de foto

- El selector sigue siendo **«Original · Restaurada · Color»**, con el mismo fundido. En color, el chip de estilo «IA de Google» convive con los demás.
- Aviso discreto en las versiones de Gemini: «Hecha con IA de Google: puede no ser exacta».
- Panel de la versión: modelo, fecha, quién la pidió, pista, coste y «Volver a generar» (con su precio).
- Una foto con tarea pendiente muestra «Se hará esta noche con IA de Google», con «Hacer ahora» y «Quitar de la cola».

### Galería y lote

- Filtros «Restauradas» y «Coloreadas» con la opción «IA de Google».
- Lote (selección de la galería y página de evento): «Restaurar» y «Colorear» con IA de Google, **solo de noche**, con el coste total estimado y cuánto cabe en el presupuesto del mes («120 fotos · unos 6,10 $ · este mes caben 70; el resto, en enero»). «Restaurar» en lote ofrece también **«Restaurar y colorear a la vez»** si hay fotos en blanco y negro o sepia: solo esas se colorean, en la misma conversación y en el segundo lote de esa misma noche, y el total pasa a incluir las dos peticiones («Se colorean las 40 fotos en blanco y negro o sepia, en la misma conversación y esa misma noche»).

### Administración → «IA de pago»

- Estado del motor (disponible, en pausa y por qué, sin clave), modelos y «Comprobar conexión».
- **Presupuesto del mes**: gastado, reservado y disponible, con barra; histórico por mes.
- Cola: tareas pendientes, lote en curso y su estado, resultado del último lote.
- Lista de las últimas peticiones con coste estimado y real, y errores.
- «Reanudar» si está en pausa.
- Enlace a AI Studio para revisar el saldo real (la aplicación no puede leerlo).

## Comparar antes de lanzar el lote

Comando `python manage.py ai_edit_trial --photos 12,34,56 [--operation restore|colorize] [--model …]`: manda esas fotos (como mucho 10) en peticiones normales a cada modelo configurado, con su coste dentro del presupuesto, y guarda los resultados en la caché (no como variantes). Una restauración guarda su conversación, así que la versión guardada desde ella se colorea como paso 2 del chat. Administración → «IA de pago» → **«Pruebas»** los muestra en el comparador antes/después, por foto y modelo, y permite **«Guardar como versión»** el que guste. Se borran a los 7 días.

## Notificaciones

- Resumen de la mañana: añade lo hecho con Gemini y lo gastado (sin avisos por foto).
- Avisos a administradores: presupuesto del mes agotado, motor en pausa (sin saldo, tope de Google o clave inválida), coste anómalo de un lote. Cada uno una sola vez hasta que cambie la situación.

## Variables de entorno

Solo en el `worker`:

| Variable | Defecto | Descripción |
|---|---|---|
| `GEMINI_API_KEY` | (vacía) | Clave de la API. Vacía: el motor no existe. **Secreta** |
| `GEMINI_MODEL` | `gemini-3.1-flash-image` | Modelo de calidad «Normal» |
| `GEMINI_MODEL_PRO` | `gemini-3-pro-image` | Modelo de calidad «Máxima» (vacía: no se ofrece) |
| `GEMINI_MONTHLY_BUDGET_USD` | `5` | Presupuesto mensual de la aplicación |
| `GEMINI_RESTORE_SIZE` | `1K` | Tamaño de salida al restaurar |
| `GEMINI_COLORIZE_SIZE` | `1K` | Tamaño de salida al colorear |
| `GEMINI_BATCH_HOUR` | `1` | Hora de envío del lote nocturno |
| `GEMINI_BATCH_POLL_MINUTES` | `15` | Cada cuánto se consulta un lote |
| `GEMINI_BATCH_TIMEOUT_HOURS` | `36` | Tiempo máximo de un lote |
| `GEMINI_ALIGN_MIN` | `0.6` | Correlación mínima para aceptar el encuadre devuelto |
| `GEMINI_PRICES` | (vacía) | JSON para sustituir la tabla de precios |
| `GEMINI_TEXT_MODEL` | `gemini-3.1-flash-lite` | Modelo de texto de la pregunta del juego de las [anécdotas](anecdote-voice-and-question.md) |

El `worker` ya tiene salida a internet (red `egress`); no hay que abrir nada.

## Tests

Con un proveedor falso (sin llamadas reales):

- Sin clave, el motor no aparece en ninguna hoja ni filtro; con clave, solo para administradores.
- **Presupuesto**: una tarea que haría pasar el presupuesto no se envía; dos tareas simultáneas no lo superan (bloqueo); las reservas se liberan si la tarea falla o se cancela; el coste real sustituye al estimado; el mes cambia según `TIME_ZONE`.
- Lote nocturno: se envía a su hora con las tareas que caben; las demás esperan; un lote que no termina a tiempo se cancela y sus tareas vuelven; un coste real de más del doble pausa el motor.
- `QuotaExceeded`, `NoCredit` y `AuthError` pausan el motor y avisan una sola vez; `Transient` reintenta hasta 3 veces.
- **Encuadre**: una foto 7:5 se rellena hasta la proporción más cercana y vuelve con sus dimensiones exactas; una respuesta desplazada unos píxeles se alinea; una respuesta reencuadrada falla con su mensaje.
- **Sin retoques**: la restaurada y la coloreada son la respuesta de Google (con su detalle y su color), solo recolocada en el encuadre y el tamaño de la foto.
- Restaurar y colorear a la vez es la conversación del chat: la segunda petición lleva la foto con las instrucciones de restaurar, la respuesta del modelo tal como llegó (con su firma) y solo el texto del paso 2; crea las dos variantes; de noche, la segunda va en otro lote esa noche (en línea y en fichero JSONL); se reservan las dos o ninguna. Colorear más tarde una restaurada de Google continúa su conversación; con otro modelo, o desde otra restaurada, es una petición aparte con «Colorea esta fotografía». La conversación se borra con la versión.
- Instrucciones: las del chat palabra por palabra, las mismas que las del panel, y `prompt_version` 3 en la variante. `GEMINI_RESTORE_SIZE` es `1K` por defecto. Una imagen de «pensamiento» (`thought`) de la respuesta no se toma como resultado.
- Lote con «Restaurar y colorear a la vez»: la hoja da el total de las dos peticiones; se crea el color solo de las monocromas o sepia, y va en el segundo lote de esa noche continuando cada conversación.
- Lo que se envía: JPEG sin EXIF ni XMP y las instrucciones fijas (más la pista); nunca nombres ni datos de catalogación.
- La clave no aparece en `web`, en los registros ni en los mensajes de error.
- Generar una restaurada con Gemini sustituye a la clásica o a la de IA local; la coloreada de Gemini convive con los demás estilos.
- Nunca se calculan caras, embeddings ni sugerencias a partir de una variante.
- `ai_edit_trial`: respeta el máximo de 10 fotos y el presupuesto; «Guardar como versión» crea la variante.
- Una prueba real opcional (marcada, solo si hay `GEMINI_API_KEY` en el entorno de pruebas) con una imagen sintética.
- Revisión visual de las hojas, el panel de la versión y Administración → «IA de pago» en 390 px y 1440 px.

## Criterios de aceptación

1. Sin configurar nada, PhotoTag funciona como hoy y no aparece nada de IA de pago.
2. Con la clave puesta, un administrador marca 50 fotos para restaurar con IA de Google; a la mañana siguiente están restauradas, con el aviso resumen y lo gastado.
3. Un administrador pide «Colorear ahora» una foto y, en menos de un minuto, puede alternar entre original, restaurada y la nueva coloreada, tal como la devolvió Google.
4. Al llegar al presupuesto del mes, no se envía ni una petición más hasta el mes siguiente, y los administradores lo saben.
5. Si Google se queda sin saldo, el motor se pausa solo y avisa, sin errores en cadena.
6. Las versiones de Gemini tienen exactamente las dimensiones del original y están marcadas como hechas con IA.
7. La catalogación sigue basándose en el original.

## Fuera de alcance

- Otros proveedores (FLUX, Qwen, Seedream, OpenAI): la interfaz lo permite, pero no se implementan ahora.
- Usar Gemini para cualquier otra cosa (descripciones, fechas, OCR).
- Ampliar la resolución por encima de la del original.
- Leer el saldo real de Google desde la aplicación (no hay API para ello): se consulta en AI Studio.

## Cambios en otros ficheros

- `README.md` (índice de especificación): fila para este fichero tras la de `restore-ai.md`.
- `restore.md`, `restore-ai.md`, `colorize.md` y `colorize-engines.md`: mencionar el motor de Gemini y enlazar aquí.
- `security.md`: la clave de Gemini (solo en el `worker`, nunca en `web` ni en registros) y qué datos salen hacia Google.
- `notifications.md`: los avisos nuevos a administradores.
- `docs/deployment.md`: nueva sección **7h** con la guía de configuración (fichero `gemini-setup-guide.md` adjunto a esta especificación), y las variables en la lista del stack.
