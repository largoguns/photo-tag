# Anécdotas: dictado por voz y pregunta del juego

> Especificación de funcionalidad. Amplía [anécdotas](anecdotes.md), [quiz](quiz.md) e [IA de Google](ai-editing-gemini.md).
> Los importes se muestran en la moneda del panel «IA de pago» (dólares mientras no se cambie a euros).

## Objetivo

1. **Dictar la anécdota en vez de escribirla.** El audio se pasa a texto en el propio NAS, con un modelo local. No sale de casa y no cuesta nada.
2. **Que cada anécdota tenga su pregunta para el juego**, un titular corto y con gracia que no revela a nadie:

> *Se dice que un día volvían de fiesta ███ y yo… Al entrar en la cocina vieron que había una empanada de carne del tamaño de la bandeja del horno…*
>
> Pregunta: **«¿Quién se comió una empanada entera?»**

La pregunta la propone Gemini (modelo de texto, con la clave y el presupuesto de siempre) y el autor puede cambiarla.

---

## Parte A · Dictado local

### Modelo

- **NVIDIA Parakeet TDT 0.6B v3**: multilingüe, con español, y licencia CC-BY-4.0. Se usa la exportación ONNX cuantizada a INT8 para **sherpa-onnx**, que son unos 650 MB en total (encoder, decoder, joiner y `tokens.txt`).
- Va como el resto de modelos: se publica en una release del repo (`models-v3`) y se añade a `models/remote.json` con su tamaño, `sha256`, licencia y `source_revision`. El servicio `models` lo descarga en `HOST_MODELS_DIR` al desplegar. Nada de esto va dentro de la imagen.
- Dependencia nueva: `sherpa-onnx` en `pyproject.toml`. `ffmpeg` ya está en la imagen.

### Servicio `stt`

Un servicio nuevo en `docker-compose.yml` que usa la imagen de `web` (`pull_policy: never`, igual que `models`):

- `command: ["python", "scripts/stt_server.py"]`. Es un servidor HTTP mínimo (WSGI con `wsgiref`, sin frameworks) que **carga el modelo una sola vez** al arrancar y expone `POST /transcribe` (WAV de 16 kHz mono → `{"text": "…", "seconds": 12.3}`) y `GET /health`.
- **Solo en la red `internal`**: no publica puertos y no tiene salida a internet. `web` lo llama en `http://stt:8000`.
- Atiende **una transcripción a la vez**. Si llega otra mientras tanto, responde `429`.
- `mem_limit: ${STT_MEM_LIMIT:-1500m}` y `STT_THREADS` (por defecto 2). Así no se come la CPU del worker cuando coinciden.
- `restart: unless-stopped` y un `healthcheck` sobre `/health`.
- **Opcional**: perfil `stt` en `COMPOSE_PROFILES`. Si el servicio no está o no responde a `/health`, el botón de dictar **no aparece**. `web` lo comprueba con una caché de 60 s.

### Flujo en la hoja «Contar una anécdota»

1. Junto al área de texto aparece un botón **«Dictar»** (icono `mic`, ≥ 44 px). Al pulsarlo pide permiso de micrófono y empieza a grabar. Se reutiliza la grabación de las historias (`MediaRecorder`, el mismo código de `app.js` que usa `_story_sheet.html`, sacado a una función común).
2. Mientras graba se ve el contador de tiempo y el botón **«Parar»**. Hay un **máximo de 3 minutos** (`STT_MAX_SECONDS`, 180), y al llegar para solo.
3. Al parar aparece «Pasando a texto…» con indicador de progreso. El audio sube a `POST /anecdotes/dictate/`, que exige sesión y CSRF y tiene un tamaño máximo. Ahí `web`:
   - lo convierte con `ffmpeg` a WAV de 16 kHz mono en un fichero temporal;
   - llama a `stt` (timeout de 60 s);
   - **borra el temporal siempre**, también si hay error;
   - devuelve el texto.
4. El texto **se añade** donde esté el cursor o, si no hay cursor, al final, separado por un espacio. Nunca sustituye lo ya escrito. El autor lo corrige a mano, y puede dictar varias veces seguidas.
5. Errores, en español y sin perder lo escrito:
   - `429`: «El dictado está ocupado, prueba en unos segundos».
   - Sin servicio o timeout: «No se ha podido pasar a texto. Vuelve a intentarlo o escríbela».
   - Sin permiso de micrófono: «Hay que dar permiso al micrófono para dictar».
6. **El audio no se guarda nunca**: ni en disco más allá del temporal, ni en la base de datos, ni en los logs. En el log solo queda la duración y el tiempo que tardó.

Funciona igual en Android e iOS: el formato que grabe cada navegador lo normaliza `ffmpeg`. Debe verse bien a 390 px y a 1440 px.

### Medir antes de dar por bueno

Comando `python manage.py stt_bench <fichero>` en `web`: transcribe el fichero e imprime cuánto dura el audio, cuánto tardó y el texto. **Se adjunta la medición en el NAS (i3-6100)** con una grabación de 1 minuto. El objetivo es que tarde **menos de 15 s**. Si no se llega, se prueba con `STT_THREADS=4` y se anota.

---

## Parte B · Pregunta del juego

### Modelo de datos (`Anecdote`)

| Campo | Descripción |
|---|---|
| `question` | Pregunta del juego, hasta 90 caracteres. Vacía si no hay. |
| `question_source` | `ai` o `author`. Si es `author`, la IA **nunca** la toca. |
| `question_status` | `none`, `pending`, `ready` o `failed` |
| `question_text_hash` | Hash del texto del que salió. Si el texto cambia y la pregunta es de la IA, se vuelve a `pending`. |
| `question_attempts` | Peticiones a la IA hoy para esta anécdota (máximo 5 al día, contando «Proponer otra») |

### Generación (worker)

- Al **publicar** una anécdota, o al **editar su texto** cuando `question_source` no es `author`, queda en `pending`. **Publicar nunca espera a la IA.**
- El worker, en su bucle habitual, coge las anécdotas en `pending` (como mucho 10 por vuelta) y por cada una:
  1. **Reserva** en el presupuesto (`ai_budget.reserve`, operación `anecdote_question`). Si no cabe o el motor está en pausa, la deja en `pending` y no hace nada más.
  2. Llama a **`GEMINI_TEXT_MODEL`** (por defecto `gemini-3.1-flash-lite`) con el razonamiento al mínimo que permita el modelo y una salida de unos 60 tokens como mucho. Al proveedor (`scanner/services/ai_edit/gemini.py` y la interfaz de `base.py`) se le añade un método `text(prompt) -> (texto, tokens_entrada, tokens_salida)`.
  3. **Cobra** el coste real a partir de los tokens (`charge`), o **libera** la reserva si hubo error.
  4. **Valida** el resultado:
     - empieza por «¿» y acaba en «?»;
     - tiene entre 3 y 90 caracteres;
     - es una sola línea;
     - `anecdotes.mask(pregunta, protagonistas)` no cambia nada (no hay nombres ni apodos de los protagonistas);
     - no contiene el nombre visible de **ninguna** persona del catálogo.

     Si falla, **un reintento** con la instrucción de corrección. Si vuelve a fallar, queda en `failed`.
- Precios: se añade el modelo de texto a la tabla `PRICES`, en USD por millón de tokens de entrada y de salida, con el precio vigente en `ai.google.dev/gemini-api/docs/pricing` y la fecha en un comentario. Se puede sobrescribir con `GEMINI_PRICES`, como los demás. Orientativo: unas 600 palabras de entrada y una línea de salida salen por **milésimas de céntimo** por anécdota.
- En el panel «IA de pago» estas peticiones cuentan en el mismo presupuesto. En la lista de peticiones aparecen como «Preguntas de anécdotas».

### Instrucciones para Gemini (`catalog/services/anecdote_question.py`, versionadas con `QUESTION_PROMPT_VERSION = 1`)

En español:

> Eres quien escribe las preguntas de un juego familiar de anécdotas. Te paso una anécdota; los jugadores tendrán que adivinar quiénes son sus protagonistas. Escribe **una sola pregunta** corta (máximo 12 palabras), en español de España, que resuma de qué va la anécdota con gracia y despierte la curiosidad, como un titular.
>
> Reglas:
> - **No pongas ningún nombre propio, apodo ni pronombre que identifique a nadie** (ni «yo», ni «mamá», ni «la abuela», ni «los primos»). Usa «quién» o «quiénes».
> - Usa «quiénes» si la anécdota tiene varios protagonistas (te digo cuántos).
> - No reveles el desenlace si es la gracia de la historia.
> - Responde solo con la pregunta, entre «¿» y «?», sin comillas ni nada más.
>
> Ejemplo. Anécdota: «Volvían de fiesta… había una empanada de carne del tamaño de la bandeja del horno… la empanada no llegó viva al día siguiente…» (3 protagonistas) → ¿Quiénes se comieron una empanada entera?

Se envía la anécdota **con los nombres ya ocultos** (`mask`) y el número de protagonistas. Así Google no recibe los nombres, y el modelo tampoco puede colarlos en la pregunta.

Instrucción de corrección para el reintento: «La pregunta anterior no cumplía: <motivo>. Vuelve a escribirla cumpliendo las reglas».

### Lo que ve el autor

- En **«Ver cómo queda»**, encima del texto oculto, aparece la pregunta tal como saldrá en el juego, con estos estados:
  - `pending`: «La pregunta la propondrá la IA en un momento». La vista previa se refresca sola con HTMX cada 5 s, durante 2 minutos como mucho. En una anécdota nueva, que aún no está publicada, la IA la propone al publicar; mientras tanto se puede escribir una.
  - `ready`: la pregunta, con un botón **«Cambiar»** (campo de texto, mismas validaciones de forma y nombres) y otro **«Proponer otra»** (vuelve a `pending`; cuenta para el máximo diario).
  - `failed`, o motor no disponible: «No hay pregunta todavía» y un campo para escribirla.
- La anécdota **se puede publicar en cualquier estado**. Si el autor escribe la pregunta, queda como `author`.
- En el formulario de **editar** aparece el mismo bloque.
- Un administrador puede cambiar o borrar la pregunta de cualquier anécdota. Borrarla la deja sin pregunta y la IA ya no la vuelve a proponer.

### En el juego

- Si hay pregunta, va **arriba, como titular** de la tarjeta, y debajo, como siempre, el texto oculto, la época y la instrucción («¿De quién es esta anécdota?» o «¿Quiénes son? Elige 2»).
- Sin pregunta, la tarjeta queda **exactamente como hoy**.
- En `/anecdotes/`, las anécdotas que todavía no se ven completas muestran la pregunta como título. Las completas también la muestran.

### Anécdotas que ya existen

Comando `python manage.py anecdote_questions` en el `worker`:

- `--dry-run`: cuántas faltan y el coste estimado.
- Sin opciones: las pone en `pending` y el bucle normal las procesa dentro del presupuesto.
- `--limit N`.

---

## Textos e idiomas

Todos los textos nuevos de la interfaz, en español con su traducción al inglés en el `.po`. La pregunta generada no se traduce: es contenido.

## Seguimiento de uso

En `phototag/features.json`, `anecdote_dictation` (al pulsar «Dictar») y `anecdote_question_edit` (al pulsar «Cambiar» o «Proponer otra»). Así se sabe si el dictado se usa y cuántas preguntas de la IA se corrigen.

## Variables

| Variable | Servicio | Por defecto |
|---|---|---|
| `GEMINI_TEXT_MODEL` | worker | `gemini-3.1-flash-lite` |
| `STT_MEM_LIMIT` | stt | `1500m` |
| `STT_THREADS` | stt | `2` |
| `STT_MAX_SECONDS` | web | `180` |
| `STT_URL` | web | `http://stt:8000` |

## Pruebas

- **Dictado**:
  - Sin sesión, rechazado.
  - Fichero que no es audio o demasiado grande, rechazado.
  - Con `stt` simulado: el texto vuelve y el temporal se borra, también cuando `stt` falla, da timeout o devuelve `429`.
  - Sin servicio, el botón no aparece.
  - El audio no queda en ninguna tabla ni en el log.
- **`stt_server.py`**: `/health`; un WAV corto de prueba (generado en la prueba, sin modelo real, con el reconocedor simulado); `429` con una transcripción en curso.
- **Pregunta**:
  - Publicar deja `pending` y no espera.
  - El worker reserva, cobra y guarda.
  - Sin presupuesto, sigue en `pending` sin llamar a la API.
  - Pregunta con un nombre o un apodo de un protagonista: reintento, y luego `failed`.
  - Sin «¿…?» o demasiado larga: rechazada.
  - Lo que se envía a Gemini va con los nombres ocultos.
  - Editar el texto vuelve a `pending` solo si la pregunta es de la IA; la del autor no se toca.
  - Máximo de 5 al día.
  - El juego sin pregunta queda igual que antes, y con pregunta, el titular aparece.
  - `anecdote_questions --dry-run` no gasta nada.
- **Visual** a 390 px y a 1440 px: botón «Dictar», estado «Pasando a texto…», pregunta en la vista previa y en la tarjeta del juego.

## Fuera de alcance

- Transcribir las **historias de voz** con el mismo servicio. Quedaría fácil después, como tarea nocturna, pero va aparte.
- Dictado en tiempo real, con el texto saliendo mientras se habla.
