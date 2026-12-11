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

> **Cambio** ([anécdotas narradas](anecdote-videos.md)): las anécdotas nuevas se cuentan en voz alta en el paso «Cuéntala» y la narración se guarda; «Dictar» queda solo al editar. `stt` devuelve además las palabras con sus tiempos (`words`) y el máximo pasa a 240 s.

### Flujo en la hoja «Contar una anécdota»

1. Junto al área de texto aparece un botón **«Dictar»** (icono `mic`, ≥ 44 px). Al pulsarlo pide permiso de micrófono y empieza a grabar. Se reutiliza la grabación de las historias (`MediaRecorder`, el mismo código de `app.js` que usa `_story_sheet.html`, sacado a una función común).
2. Mientras graba se ve el contador de tiempo y el botón **«Parar»**. Hay un **máximo de 4 minutos** (`STT_MAX_SECONDS`, 240), y al llegar para solo.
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

## Parte B · Pregunta del juego (solo con `ANECDOTE_GAME=true`)

> En **modo historia** (por defecto, [anécdotas](anecdotes.md)) la operación por defecto es el **título** (`anecdote_title`): el worker usa el mismo bucle, motor, máximo diario, registros y pausa que se describen aquí, pero pide un titular en lugar de una pregunta, y no genera preguntas. Las preguntas existentes se conservan sin usarse. El título está descrito en [anécdotas](anecdotes.md), «Título».

### Modelo de datos (`Anecdote`)

| Campo | Descripción |
|---|---|
| `question` | Pregunta del juego, hasta 90 caracteres. Vacía si no hay. |
| `question_source` | `ai` o `author`. Si es `author`, la IA **nunca** la toca. |
| `question_status` | `none`, `pending`, `ready` o `failed` |
| `question_text_hash` | Hash del texto del que salió. Si el texto cambia y la pregunta es de la IA, se vuelve a `pending`. |
| `question_attempts` | Peticiones a la IA hoy para esta anécdota (máximo 5 al día, contando «Proponer otra») |

### Motor de texto (`scanner/services/text_ai/`, `catalog/services/text_ai.py`)

`TEXT_AI_ENGINE` elige quién propone las preguntas:

- **`openai`**: un servidor compatible con la API de OpenAI (`POST {TEXT_AI_BASE_URL}/chat/completions`), pensado para **OmniRoute** en la red de casa (`http://192.168.18.250:20128/v1`, modelo o combo `phototag` en `TEXT_AI_MODEL`, clave en `TEXT_AI_API_KEY`). Con biblioteca estándar (`urllib`), sin dependencias nuevas:
  - cabecera `User-Agent: PhotoTag/…` obligatoria (OmniRoute responde 403 a la de `urllib`);
  - `max_tokens` 600, `temperature` 0.7 y `reasoning_effort` = `TEXT_AI_REASONING_EFFORT`; si el servidor responde 400 mencionando `reasoning_effort`, se repite una vez sin él y se recuerda para ese modelo;
  - de la respuesta se guardan, si vienen, `x-omniroute-provider`, `x-omniroute-model` y `x-omniroute-response-cost` (solo informativo);
  - errores: 401/403 pausan el motor con «OmniRoute ha rechazado la clave (HTTP 403). Revisa TEXT_AI_API_KEY y los permisos de la clave»; 429, 5xx y timeouts se reintentan en la vuelta siguiente; un 400/404 de modelo inexistente pausa con «Configuración del motor»;
  - no usa el presupuesto de pago: como mucho `TEXT_AI_DAILY_MAX` peticiones al día (200), contadas en `AiUsage` con proveedor `text` y coste 0.
- **`gemini`**: `GEMINI_TEXT_MODEL` con el razonamiento al mínimo, dentro del presupuesto de la IA de pago (`ai_budget.reserve`/`charge`/`release`, operación `anecdote_question`). Precio en la tabla `PRICES` (sobrescribible con `GEMINI_PRICES`).
- **`off`**: sin preguntas automáticas; el autor puede escribirlas.

Además de las anécdotas (pregunta, título y tono), el motor de texto propone el nombre en inglés, las etiquetas de música y los protagonistas de los **tipos de evento** ([eventos](events.md), «Tipos de evento: sugerencias de la IA de texto»), con la operación `event_type_suggest`.

El motor de texto tiene su **propia pausa** (`AiProviderStatus` con `provider="text"`), independiente de la de imágenes; el `worker` la refresca y avisa en el registro si la configuración está incompleta. Nunca se registran la clave ni el texto enviado; cada petición deja una línea `event=anecdote_question anecdote=… engine=… provider=… model=… seconds=… tokens_in=… tokens_out=…`.

### Generación (worker)

- Al **publicar** una anécdota, o al **editar su texto** cuando `question_source` no es `author`, queda en `pending`. **Publicar nunca espera a la IA.**
- El worker, en su bucle habitual, coge las anécdotas en `pending` (como mucho 10 por vuelta) y por cada una pide la pregunta al motor. Si no cabe en el presupuesto o el máximo diario, o el motor está en pausa, la deja en `pending`.
- **Valida** el resultado:
  - empieza por «¿» y acaba en «?»; entre 3 y 90 caracteres; una sola línea; como mucho 14 palabras;
  - empieza por «¿Quién» o «¿Quiénes» (también «¿A quién…», «¿De quiénes…»);
  - «quiénes» si hay varios protagonistas y «quién» si hay uno;
  - `anecdotes.mask(pregunta, protagonistas)` no cambia nada y no contiene el nombre visible de **ninguna** persona del catálogo.

  Si falla, **un reintento** con la instrucción de corrección. Si vuelve a fallar, queda en `failed`. Las reglas de inicio, número y palabras no se aplican a las preguntas que escribe el autor.
- Se guardan `question_engine` (p. ej. `openai:groq/openai/gpt-oss-120b`), `question_prompt_version` y `question_generated_at`.

### Instrucciones (`catalog/services/anecdote_question.py`, `QUESTION_PROMPT_VERSION = 2`)

Mensaje de sistema con las reglas (constante `SYSTEM`: una pregunta de máximo 10 palabras que empiece por «¿Quién» o «¿Quiénes» y cuente lo que hicieron, sin nombres ni palabras que identifiquen, concordancia de número, sin pronombres sin referente, dos ejemplos inventados; nunca una anécdota real de la familia como ejemplo). Mensaje de usuario: `Protagonistas: N.`, una línea en blanco y el texto **con todos los nombres del catálogo ocultos** (`anecdotes.mask_everyone`: los protagonistas y cualquier otra persona, por nombre completo, palabras del nombre y apodos).

Instrucción de corrección para el reintento: «La pregunta anterior no cumplía: <motivo>. Vuelve a escribirla cumpliendo las reglas».

### Administración → IA

Tarjeta **«IA de texto (preguntas de anécdotas)»**: motor y modelo (nunca la URL completa ni la clave), estado («Disponible», «En pausa: <motivo>» con «Reanudar», o «Desactivada»), peticiones de hoy frente al máximo, las 5 últimas preguntas con su motor y fecha, y **«Probar»**: el `worker` envía en su vuelta siguiente un ejemplo fijo enmascarado y muestra la pregunta o el error. La lista «Últimas peticiones» de la IA de pago no incluye las del motor gratuito.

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
- `--redo-ai`: vuelve a poner en `pending` las preguntas propuestas por la IA con una versión anterior de las instrucciones (nunca las del autor). Con `--dry-run`, solo cuántas.

---

## Textos e idiomas

Todos los textos nuevos de la interfaz, en español con su traducción al inglés en el `.po`. La pregunta generada no se traduce: es contenido.

## Seguimiento de uso

En `phototag/features.json`, `anecdote_dictation` (al pulsar «Dictar») y `anecdote_question_edit` (al pulsar «Cambiar» o «Proponer otra»). Así se sabe si el dictado se usa y cuántas preguntas de la IA se corrigen.

## Variables

| Variable | Servicio | Por defecto |
|---|---|---|
| `GEMINI_TEXT_MODEL` | worker | `gemini-3.1-flash-lite` |
| `TEXT_AI_ENGINE` | worker | `gemini` (`openai`, `gemini` u `off`) |
| `TEXT_AI_BASE_URL` / `TEXT_AI_MODEL` | worker | (vacías) |
| `TEXT_AI_API_KEY` | worker | (vacía, **secreta**) |
| `TEXT_AI_REASONING_EFFORT` / `TEXT_AI_TIMEOUT` / `TEXT_AI_DAILY_MAX` | worker | `low` / `30` / `200` |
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
