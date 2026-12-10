# Anécdotas narradas y su vídeo

**Amplía:**
- [anécdotas](anecdotes.md);
- [dictado y pregunta](anecdote-voice-and-question.md);
- [vídeos de recuerdos](videos.md);
- [historias de voz](voice-stories.md), por cómo se procesa el audio;
- [música etiquetada](music-tags.md).

**Depende de:** `change-anecdote-question-omniroute.md`, que tiene el motor de texto y la ocultación de todas las personas.

## Objetivo

Cada anécdota nueva **se cuenta en voz alta**. De esa grabación salen:

1. **El texto**, transcrito en el NAS con Parakeet y corregido por el autor. Del texto salen, como hasta ahora, el juego y la pregunta.
2. **Un vídeo con forma de adivinanza**:

| Parte | Qué se ve | Qué se oye |
|---|---|---|
| Portada | La pregunta: «¿Quiénes se comieron la empanada gigante?» | Música |
| Narración | Fotos con movimiento, con las **caras de los protagonistas difuminadas** y subtítulos | **La voz del narrador**, con los nombres de los protagonistas **tapados por un pitido**, y la música baja |
| Pausa | La pregunta otra vez y una cuenta atrás: «¿Ya lo sabes?» | Música sube y tic-tac |
| Solución | «Fueron…», las caras y los nombres, y la foto ya sin difuminar | Música |
| Créditos | Quién la contó, época, música | Fundido |

Todo se hace en el NAS, sin coste: transcripción con el servicio `stt` y montaje con el motor de vídeos.

**El juego y el vídeo son dos cosas distintas:**

- **El juego** (quiz «Anécdotas») sigue siendo como hasta ahora: la pregunta y el texto con los nombres ocultos, y adivinar quién o quiénes fueron. **Si aciertas**, aparece la opción de ver el vídeo como premio.
- **Los vídeos** tienen su propio sitio: la pestaña **Galería → Anécdotas** (apartado 5). Ahí se ven todos los vídeos y se cuentan las anécdotas nuevas.

---

## 1. Narrar es obligatorio en las anécdotas nuevas

### Modelo de datos (`Anecdote`)

| Campo | Descripción |
|---|---|
| `narration_key` | Audio procesado en el archivo, igual que `Story.audio_key`. Vacío en las anécdotas escritas antes de este cambio. |
| `narration_seconds` | Duración |
| `narration_status` | `none`, `processing`, `ready` o `failed` |
| `narration_words` | JSON: palabras de la transcripción con sus tiempos, `[{"w": "empanada", "s": 12.4, "e": 12.9}, …]` |
| `narration_text_hash` | Hash del texto **corregido** con el que se alinearon las palabras (ver 1.3) |
| `narration_transcript` | El texto tal como lo devolvió `stt`, con su puntuación; se sustituye al volver a narrar (ver 1.3). `narration_incoming_text` lo lleva desde la subida hasta que el worker la procesa |
| `mood`, `mood_source`, `mood_text_hash` | El tono (ver 3.5): la clave del tono, `ai` o `author`, y el hash del texto del que se dedujo |

Las anécdotas escritas antes de este cambio **siguen valiendo** para el juego y la página de anécdotas. Simplemente no tienen vídeo (ver 1.4).

### 1.1 Contar una anécdota nueva

Se abre con **«Nueva anécdota»**, en Galería → Anécdotas, en la ficha de una persona o desde una foto («Contar una anécdota de esta foto»). Es un `<dialog>`: hoja inferior en móvil y centrado en escritorio. Tiene **tres pasos**, con un indicador arriba y «Atrás» para volver sin perder nada.

**Paso 1 · Cuéntala**
- **«¿Quién la cuenta?»**: «Yo» (por defecto) u «Otra persona», con autocompletado, igual que `told_by`. Va antes de grabar porque sirve para entender «yo», «mamá» o «mi hermana» (1.6).
- Un botón grande de grabar (micrófono, ≥ 56 px), el contador de tiempo y «Parar».
  - Duración mínima `ANECDOTE_NARRATION_MIN_SECONDS` (10 s) y máxima `ANECDOTE_NARRATION_MAX_SECONDS` (240 s). Al llegar al máximo, la grabación se para sola.
  - Consejo: «Cuéntala como se la contarías a la familia, con nombres: los reconocemos para marcar a los protagonistas y luego los tapamos en el juego y en el vídeo».
- Al parar, se oye la grabación con el reproductor de las historias, y hay dos opciones: **«Volver a grabar»** y **«Siguiente»**.
- «Siguiente» sube el audio a `POST /anecdotes/narration/`, que exige sesión y CSRF. `web`:
  - guarda el audio original en un temporal de subidas (1.2);
  - lo transcribe con `stt`, con los tiempos de cada palabra (1.5);
  - detecta a las personas (1.6);
  - devuelve el texto, las palabras, las personas detectadas y un identificador de la subida.
  
  Mientras tanto aparece «Escuchando tu anécdota…». Si son unos segundos, no hace falta cambiar de paso.

**Paso 2 · ¿Quiénes son?**
- **Protagonistas**: chips rellenos con avatar y nombre de las personas detectadas como protagonistas. Debajo de cada chip se dice cómo se detectó: «dijiste "Aly"», «"mamá" → tu madre», «"yo"».
- **También salen**: chips con borde de las personas mencionadas que no son protagonistas. Al tocar uno, pasa a protagonista, y al tocar un protagonista, baja a «También salen».
- **Dudas**: si un nombre encaja con varias personas, sale un chip con «¿Cuál?» que abre la lista de candidatos (avatar, nombre y relación, por ejemplo «tu prima»), ordenados de más a menos probable.
- **No encontrados**: un nombre que suena a persona pero no está en el catálogo aparece en gris («"Toñito" no está en el catálogo»). No se puede crear desde aquí.
- **«Añadir persona»** con el autocompletado de siempre.
- **Al menos un protagonista**, sin máximo: se marcan todos los detectados como protagonistas y el autor baja los que no lo son.
- **No se guarda nada** de «También salen»: solo sirve para elegir. En `Anecdote` solo hay protagonistas.

**Paso 3 · Revisa y publica**
- **El texto**: editable y obligatorio (40 a 1.500 caracteres, como siempre), con el aviso «Revisa lo que ha entendido. Puedes corregir y acortar».
- **Más detalles (opcional)**: época y foto relacionada, como hasta ahora. La rejilla de fotos ya viene filtrada por los protagonistas del paso 2.
- **«Ver cómo queda»**: la vista previa del juego, con la pregunta (que sigue llegando en segundo plano).
- **Publicar** exige una narración subida y al menos un protagonista.

**Si `stt` no está disponible o falla, la grabación no se pierde.**
- El paso 2 se rellena a mano, con el autocompletado.
- En el paso 3, el texto se escribe a mano: «No se ha podido pasar a texto; escríbela tú y se publicará con tu grabación».
- La anécdota se publica con su narración y el worker pide después las palabras con tiempos (1.2). Hasta tenerlas no hay subtítulos sincronizados ni pitidos, así que esa anécdota no puede tener vídeo todavía.

**Las anécdotas narradas valen +5 puntos más** que las escritas: +15 en lugar de +10, como mucho una vez por anécdota. Hay que añadir la regla en `gamification` y actualizar la tabla de puntos.

### 1.2 Procesado del audio (worker)

- La subida queda en `AnecdoteNarrationUpload` (fichero temporal, usuario, fecha) hasta que se publica la anécdota o pasan 24 h. La limpieza nocturna borra las subidas que nadie usó.
- Al publicar, la anécdota queda en `narration_status = processing`. El worker:
  - procesa el audio igual que las historias de voz, con `stories.AUDIO_FILTER` (recorte de silencios y `loudnorm`), el mismo formato y el mismo almacenamiento (`story_storage`), en el archivo;
  - si faltan `narration_words`, transcribe el audio procesado con `stt`;
  - pasa a `ready`, o a `failed` con reintento la noche siguiente.
- **Volver a narrar.** El autor, o un administrador, puede volver a grabar desde «Editar». La narración anterior se borra (`FileCleanup`) solo cuando la nueva está `ready`. El texto no cambia solo: se ofrece «Sustituir el texto por lo nuevo que has contado», con confirmación.
- El audio de la narración **se sirve siempre con sesión**, como las historias de voz, y solo a quien puede ver la anécdota completa (ver 3.6).

### 1.3 Texto corregido frente a palabras grabadas

El autor corrige la transcripción, pero los subtítulos y los pitidos necesitan tiempos.

- `align(words, text)` empareja las palabras del texto corregido con las grabadas, usando `difflib.SequenceMatcher` sobre palabras normalizadas: minúsculas y sin tildes ni signos.
  - Las palabras emparejadas toman los tiempos de su pareja grabada.
  - Las que no tienen pareja (correcciones) se interpolan entre sus vecinas.
- Si la proporción de palabras emparejadas es **menor de 0,6**, el texto ya no se parece a lo contado. En ese caso:
  - los subtítulos del vídeo se reparten por frases, en proporción a la duración;
  - en vez de pitar palabras concretas, se pita cada frase que nombra a un protagonista entera;
  - la anécdota muestra al autor el aviso «El texto es bastante distinto de lo que contaste; el vídeo llevará subtítulos aproximados».
- `narration_text_hash` guarda el texto con el que se alineó. Si el texto cambia, se vuelve a alinear: es rápido, no hay que volver a transcribir.

#### «Usar lo que contaste» como texto

- `narration_transcript` guarda lo que oyó `stt` (el del worker o, si no lo hubo, el de la subida). Para las narraciones anteriores, la migración lo reconstruye juntando las palabras.
- Junto al aviso de texto distinto, en la página de la anécdota y en «En preparación», el autor y los administradores tienen **«Usar lo que contaste como texto»**. Abre «Editar» con el texto ya relleno con la transcripción preparada, sin guardar todavía, la nota «Este es el texto de lo que contaste. Revísalo y guarda. Tu texto anterior no se pierde hasta que guardes» y «Ver el texto anterior» en solo lectura. En «Editar» hay además un enlace discreto «Usar lo que contaste» siempre que haya transcripción.
- **Transcripción preparada** (`narration.transcript_as_text`): los nombres que la búsqueda aproximada reconoce como de un protagonista o de una persona del catálogo («Maribí» ≈ «Mariví») se escriben como en el catálogo, para que `mask` los tape. Un parecido aproximado solo cuenta si `stt` escribió la palabra con mayúscula («casa» no pasa a «Casas»), y un nombre que ya es de otra persona del catálogo no se toca. Después, espacios normalizados, mayúscula inicial y punto final.
- Al guardar valen las validaciones de siempre (40–1.500 caracteres). El título (o la pregunta, en el juego) y el tono de la IA vuelven a deducirse, el vídeo queda desactualizado y el aviso desaparece. Se audita como `anecdote.text_from_narration`.

### 1.4 Anécdotas antiguas, sin narrar

- En la franja «En preparación» de Galería → Anécdotas (5) y en la ficha de la persona, el autor y los administradores ven **«Narrarla»**. Graba con los mismos límites y se procesa igual. **El texto no se sustituye**: se alinea con lo grabado (1.3). Si queda por debajo de 0,6, aparece el aviso anterior y la opción de sustituir el texto.
- Sin narración: sin vídeo y sin cambios en lo demás.
- Administración → Anécdotas muestra un filtro **«Sin narrar»** para animar a completarlas.

### 1.5 `stt` con tiempos

`POST /transcribe` devuelve también `"words": [{"w", "s", "e"}]`. Los resultados de sherpa-onnx para transductores (Parakeet TDT) traen `tokens` y `timestamps`, y los tokens se juntan en palabras según el marcador de inicio de palabra del vocabulario. El final de una palabra es **su duración real**: el inicio de su último token más la duración de ese token (`durations`, que dan los modelos TDT como Parakeet). Si el resultado no la trae, se estima por sus letras: `min(inicio de la siguiente, s + 0,09 × letras + 0,12, s + 1,2)`. **Nunca** se alarga hasta la palabra siguiente: un nombre seguido de una pausa de 8 s «duraría» 8 s y el pitido la cubriría entera.

Las palabras guardadas con el criterio antiguo (final = inicio de la siguiente) se corrigen **al leerlas** con la misma estimación (`narration.word_end`), así que no hay que volver a transcribir. `align()` usa estas duraciones; los subtítulos siguen apareciendo con la primera palabra y quitándose con la última, con el mínimo de 1,2 s. Esto **no cambia** el dictado de la [especificación anterior](anecdote-voice-and-question.md), que sigue usando solo `text`.

### 1.6 Reconocer a las personas de la narración

`catalog/services/anecdote_people.py`, función `detect(text, narrator, user) -> [Candidate]`. Se hace todo **en el NAS**. A la IA de texto solo le llegan etiquetas, nunca nombres (paso c).

**a) Nombres y apodos**
- Se buscan en la transcripción, con `names.name_key` (sin distinguir mayúsculas ni tildes), y en este orden: el **nombre visible completo**, los **apodos** (`PersonNickname`) y el **nombre de pila** solo. Una palabra ya emparejada con un nombre más largo no vuelve a emparejarse.
- Solo personas activas, no fusionadas ni provisionales, y **nunca vetadas** por el usuario.
- Si una mención encaja con **varias personas** (dos «María»), los candidatos se puntúan por:
  - **cercanía familiar** al narrador y a las demás personas detectadas, con `kinship.relations_for`: familia directa > familia > social > nada;
  - **fotos juntas** con las demás personas detectadas, por número de fotos en común;
  - **época**: si la anécdota tiene época o la narración dice un año, que la persona hubiera nacido antes de esa fecha.
  
  Si el primero saca **claramente más** que el segundo (al menos el doble de puntos), se elige él. Si no, la mención queda como duda («¿Cuál?»).

**b) Palabras de parentesco** (respecto al narrador)
- Una tabla, `KINSHIP_WORDS`, traduce las expresiones a roles de `kinship`:
  - «yo», «me», «mi», «conmigo», «nosotros» → el **narrador**;
  - «mamá», «mi madre», «papá», «mi padre» → padre o madre;
  - «mi hermano» o «mi hermana», «mi tío» o «mi tía», «mi primo» o «mi prima», «el abuelo» o «la abuela», «mi mujer», «mi marido», «mi novio» o «mi novia»…
- Se resuelve con las relaciones, explícitas y deducidas, del narrador (`relations_for`).
  - Si hay **una sola** persona con ese rol (y ese género, si la persona lo tiene), se elige.
  - Si hay varias (dos hermanas o los dos abuelos), queda como duda con esos candidatos.
- El narrador es la persona elegida en «¿Quién la cuenta?», o, con «Yo», la persona vinculada al usuario con «Soy yo». **Sin narrador conocido**, estas palabras no se resuelven y el paso 2 dice: «Para reconocer "mamá" o "yo", vincula tu persona con "Soy yo"», con enlace.
- «Nosotros» añade al narrador. No añade a nadie más, porque no se sabe a quién se refiere.

**c) Protagonistas o solo mencionados**
- Con el **motor de texto disponible** ([OmniRoute o Gemini](change-anecdote-question-omniroute.md)), cada persona detectada se sustituye en el texto por una etiqueta: `[P1]`, `[P2]`… (la misma persona, la misma etiqueta). Las demás personas del catálogo se tapan con `███`, como en la pregunta. Se pide:

  > En esta anécdota, las personas aparecen como [P1], [P2]… Los protagonistas son quienes hacen o viven lo que se cuenta; los demás solo se mencionan. Responde solo con un JSON: {"protagonistas": ["P1", …], "mencionados": ["P3", …]}.

  Se usa la misma configuración, el mismo máximo diario y los mismos registros que las preguntas, con la operación `anecdote_people`. Una respuesta que no sea un JSON válido con etiquetas existentes se ignora.
- **Sin motor, o si falla**: todas las personas detectadas pasan a protagonistas, sin máximo, por orden de aparición, y el autor baja las que no lo son.
- Con la anécdota de la empanada, lo esperado es: protagonistas Aly, el narrador y María; también salen Mamá y Sonia.

**d) Qué devuelve**

`Candidate(person | None, candidates, role, evidence, score)`:
- `role` es `protagonist`, `mentioned`, `ambiguous` o `unknown`;
- `evidence` es el fragmento dicho, para el chip («dijiste "mamá"»).

La respuesta de `POST /anecdotes/narration/` lleva esta lista **solo con identificadores, nombres visibles y avatares**. El texto de las relaciones se calcula en la vista.

---

## 2. La pregunta (modo juego) o el título (modo historia)

En **modo historia** ([anécdotas](anecdotes.md), por defecto) el vídeo lleva el **título** de la anécdota, y nunca espera por él: mientras no lo hay, usa el principio del texto.

En **modo juego** (`ANECDOTE_GAME=true`), la pregunta no cambia: sale del texto, como hasta ahora, con el motor de texto configurado. En el vídeo se usa la pregunta que tenga la anécdota en ese momento. **Sin pregunta no hay vídeo**: el trabajo espera a que la haya. Si la pregunta queda en `failed`, el vídeo usa «¿De quién es esta anécdota?» o «¿Quiénes son?».

---

## 3. El vídeo de una anécdota

Es una fuente nueva del motor de vídeos: `VideoJob.source_type = "anecdote"`, con FK a la anécdota y `style = "anecdote"`. Usa lo que ya hay: Ken Burns dirigido a caras, rótulos, lienzo y color, música de Navidrome con etiquetas y codificación.

Hay **dos estilos**, guardados en `options["style"]` del trabajo (los trabajos de antes de los estilos son `riddle`):

- **`story`**, el normal (modo historia): la voz, las fotos y la gente tal cual (3.2 bis).
- **`riddle`**, el de adivinanza, solo con `ANECDOTE_GAME=true`: lo que describen 3.2 y 3.3.

Por defecto se usa el del modo actual; `make_plan` y `build` eligen según el del trabajo.

### 3.2 bis Estilo `story`

| Parte | Duración | Qué se ve | Qué se oye |
|---|---|---|---|
| **Portada** | 4 s | Fondo: la primera foto, desenfocada y oscurecida. En el centro, el **título**. Debajo, la época si la tiene («Hacia 1995») y «Contada por <nombre>» | Música, entrando |
| **Narración** | La de la voz + 1 s | Ken Burns de las fotos, con fundidos de 0,6 s y el movimiento terminando en las caras de los protagonistas. **Nada difuminado.** Subtítulos con el **texto completo**, sin `███` | La **voz tal cual**, sin tonos sobre los nombres, con la música por debajo (3.5) |
| **Final** | 4 s | La última foto quieta con un zoom muy suave. Abajo, sobre un degradado oscuro, los protagonistas: caras en círculo con su nombre (la mejor cara de la época, como en 3.2), todas a la vez | La música sube |
| **Créditos** | 3 s | Como en 3.2 | Fundido de salida |

- No hay pausa, cuenta atrás, tic-tac, «Fueron…» ni solución. Las fotos (3.1), el Ken Burns y el lienzo son los mismos.
- La miniatura es la portada, con el título.
- `reveal_at` vale 0: el reproductor no manda el aviso de «visto».
- El formulario «Crear vídeo» no tiene «Pausa»: solo formato y música.

### 3.1 Fotos

`anecdote_photos(anecdote)` devuelve una lista ordenada sin duplicados (pHash, como en 4.5 de vídeos):

1. La **foto relacionada**, si la tiene.
2. Las fotos del **mismo evento** que la foto relacionada en las que sale algún protagonista.
3. Fotos con **al menos un protagonista** (cara activa) **de la época** de la anécdota: año ± 2 si es `year`, la década si es `decade`. Primero las que tienen más protagonistas juntos y, a igualdad, la mejor puntuación de foto.
4. Sin época: fotos con protagonistas de cualquier año, con el mismo orden, y entre ellas las que tienen **a todos** los protagonistas.

Reglas:

- Se usa la versión coloreada o restaurada si existe y la foto original es en blanco y negro (como en el resto de vídeos).
- **Mínimo 1 foto.** Sin ninguna, no hay vídeo y la anécdota muestra «Para el vídeo hace falta al menos una foto con algún protagonista o una foto relacionada».
- Número de fotos de la narración: `ceil(duración / 6)`, entre 1 y 24. Si hay menos fotos de las necesarias, cada una dura más (hasta 12 s) y, si aun así no llegan, se repiten con otro encuadre. Si hay más, se cogen las primeras de la lista.

### 3.2 Estructura y tiempos (estilo `riddle`)

| Parte | Duración | Detalle |
|---|---|---|
| **Portada** | 4 s | Fondo: la primera foto desenfocada y oscurecida. En el centro, la **pregunta**, en tipografía grande (2–3 líneas como mucho), y debajo la época si la tiene («Hacia 1995»). |
| **Narración** | La de la voz + 1 s | Ken Burns de las fotos, con fundidos de 0,6 s. Cada foto se mueve hacia las caras de los protagonistas, que van **difuminadas** (3.3). Subtítulos abajo (3.4). |
| **Pausa** | `ANECDOTE_VIDEO_PAUSE_SECONDS` (5 s) | La pregunta, grande, y debajo «¿Ya lo sabes?» con una **cuenta atrás** de 5 a 1: un número grande y un anillo que se vacía. Un tic por segundo y la música a volumen normal. |
| **Solución** | 6 s + 1,5 s por protagonista | «Fueron…» (1 s). Aparecen una a una las **caras** de los protagonistas, en círculo y con el nombre debajo (la mejor cara de la época; si no hay, la mejor de cualquier época; si no hay ninguna, solo el nombre). Después, 4 s de la foto relacionada (o la primera) **sin difuminar**, con un zoom suave. |
| **Créditos** | 3 s | «Contada por <nombre>» (la persona de `told_by` o el autor), la época, «Música: …» con la licencia como en los demás vídeos, y «Creado con PhotoTag». |

La duración máxima es la de la narración más unos 30 s, así que siempre cabe en `VIDEO_MAX_DURATION_SECONDS` (narración de 240 s como mucho).

### 3.3 Sin destripar antes de la solución (estilo `riddle`)

- **Caras.** En la portada y la narración, las caras activas de los protagonistas se **difuminan** con un desenfoque gaussiano fuerte sobre la caja de la cara, ampliada un 30 % y con borde suave. Las caras de los demás se ven, porque son pistas, igual que sus nombres en el texto. Si la caja de una cara está incompleta, se difumina lo que se ve.
- **Voz.** Los nombres y apodos de los protagonistas se tapan en la voz. Se buscan **en lo que se oye**, no solo en el texto corregido:
  1. **En las palabras grabadas**: los términos de los protagonistas (nombre, apodos y cada palabra del nombre), los de varias palabras como palabras seguidas. La coincidencia es **aproximada** para lo que `stt` escribe distinto: misma inicial y `SequenceMatcher.ratio() ≥ 0,8` en términos de 4 letras o más («Mariví» ≈ «Maribí» sí; «Aly» ≈ «Ali» no), exacta en los de 3 o menos. Un nombre que también es palabra corriente («Rosa», «Pilar») solo cuenta si `stt` lo escribió con mayúscula.
  2. **En el texto corregido**: las menciones cuyas palabras están emparejadas con palabras grabadas. Las palabras interpoladas no aportan nunca.

  Cada tramo va del inicio de la primera palabra del nombre al final real de la última, con **40 ms** de margen a cada lado y **como mucho 1,5 s por mención** (si un nombre largo lo supera, se tapa su principio). Dos tramos solo se unen si los separan menos de 0,15 s. **No hay pitido por frase entera**: una mención que no se encuentra en lo grabado no se tapa, y se registra `event=anecdote_beep_missed anecdote=… term_hash=…` (sin el nombre). Si lo tapado supera el **15 %** de la narración, el vídeo se genera igualmente y el trabajo lleva el aviso «Hay muchos nombres tapados; revisa la narración».

  Lo que suena (`ANECDOTE_NAME_COVER`): con `tone` (por defecto), la voz se silencia y suena un **tono suave**, dos senos de 520 y 780 Hz (una quinta) a −30 dBFS en total, con rampas de 40 ms y un trémolo de 6 Hz (±20 %). Con `mute`, solo silencio.
- **Subtítulos.** Muestran el texto **oculto**, con `███` donde va un protagonista.
- **Portada y créditos**: en la portada no sale ningún nombre. Los créditos van después de la solución.
- Queda algo que no se puede evitar: la voz del narrador es reconocible, y «yo» dice que el narrador es protagonista. Se asume. En la hoja de grabar hay un consejo: «Si eres protagonista, puedes contarla en tercera persona para que cueste más adivinarla».

### 3.4 Subtítulos

- Frases de **2 líneas como mucho** y unos 42 caracteres por línea, cortadas por signos de puntuación y pausas de más de 0,6 s. Cada frase aparece al empezar su primera palabra y se quita al acabar la última, con un mínimo de 1,2 s en pantalla.
- Texto blanco con un contorno sutil sobre una franja inferior semitransparente, en la tipografía de los rótulos (`fonts-roboto`), a un tamaño legible en móvil: unos 4,5 % de la altura del vídeo.
- Se dibujan en los fotogramas (no van como pista aparte), igual que los rótulos.

### 3.5 Sonido

- La voz se normaliza a −16 LUFS (ya viene así de 1.2).
- **Tono** (`ANECDOTE_MOODS`, por defecto «Divertido, Emotivo, Nostálgico, Tierno, Aventura»): cada tono es una etiqueta de música del mismo nombre, que la migración crea vacía si falta.
  - Lo deduce la IA de texto en el mismo bucle que el título o la pregunta (operación `anecdote_mood`, el mismo máximo diario por anécdota), con **todas las personas ocultas** (`mask_everyone`). La respuesta debe ser uno de los tonos (sin mayúsculas, tildes ni signos); si no, se repite una vez con «Responde solo con una de las palabras de la lista» y, si vuelve a fallar, queda sin tono. Sin motor de texto, o con `ANECDOTE_MOODS` vacío, no hay tono.
  - El autor puede elegirlo en «Más detalles» al contarla y en «Editar» (selector «Tono»: «La IA lo elegirá», los tonos o «Sin tono»); entonces es `author` y la IA no lo toca. Si cambia el texto y el tono es de la IA, se vuelve a deducir.
  - El autor y los administradores lo ven en la página de la anécdota y en el menú `⋮` del vídeo: «Tono: Divertido (lo eligió la IA)», y «— sin canciones; se usará la música de respaldo» si su etiqueta no tiene canciones (con enlace a la pantalla de música para los administradores).
  - El tono entra en la huella del vídeo solo si lo hay: cambiarlo deja el vídeo desactualizado, no lo rehace.
  - `anecdote_questions --moods [--dry-run]` pone a deducir el tono de las anécdotas que no lo tienen.
- **Música** («Automática»), por orden: una canción de la etiqueta del **tono**; si no tiene, de las etiquetas de respaldo `VIDEO_ANECDOTE_MUSIC_TAGS` (por defecto «Anécdota», la primera con canciones); si tampoco, la lista general. Entre las candidatas, la más cercana en duración y distinta de la anterior. Los créditos del trabajo (`music`) guardan por qué: `{"reason": "mood", "mood": "divertido"}`, `{"reason": "fallback", "tag": …}` o `{"reason": "general"}`. Si no hay música, el vídeo sale sin ella y con un aviso en el trabajo, que el autor y los administradores ven en la página de la anécdota y en el menú `⋮` del vídeo. El formulario del vídeo explica en «Automática» qué hará («Una canción de «Divertido», el tono de la anécdota.», «Una canción de la lista general: «Divertido» no tiene canciones.») y avisa si no hay ninguna canción («No hay canciones: el vídeo saldrá sin música»), con un enlace a la pantalla de música para los administradores.
- **Volumen de la música**: normal (`MUSIC_RMS_DBFS`, −18 dBFS) en la portada, la pausa, la solución y los créditos. **Durante la narración baja con una envolvente calculada**: como se sabe cuándo se habla (las palabras con su duración real), no se detecta en la señal.
  - Zonas de voz: los tramos de palabras unidos si los separan menos de 0,8 s, más 0,2 s antes y 0,4 s después.
  - En ellas la música baja **14 dB** (`MUSIC_UNDER_VOICE_DB`), unos −32 dBFS: se oye, pero no molesta. Baja en 0,3 s y sube en 0,6 s.
  - Sin palabras (un vídeo antiguo), las zonas salen de la propia voz: ventanas de 50 ms por encima de −40 dBFS.
  - El tic-tac de la pausa está a −24 dBFS para no tapar la música.
  - El fundido de salida empieza a mitad de los créditos.
- La canción se repite con un fundido cruzado si es más corta que el vídeo. En este estilo **no hay** «Ajustar a la música»: la duración la manda la voz.
- Audio AAC de 192 kbps, como en los demás vídeos.

### 3.6 Quién lo ve y cuándo

El vídeo esconde a los protagonistas hasta la solución (3.3), así que puede estar en la galería a la vista de todos sin estropear el juego a quien no la ha jugado:

- **En el juego**: el vídeo aparece **solo si aciertas**. Junto a la anécdota completa sale el botón **«Ver el vídeo»**, que abre el reproductor en un `<dialog>` a pantalla completa en móvil y centrado en escritorio. Si fallas no aparece; la anécdota completa se enseña como hasta ahora.
- **En Galería → Anécdotas** (apartado 5): la tarjeta del vídeo, cuya miniatura es la portada con la pregunta, nunca una foto sin difuminar.
- **Al llegar a la solución** mientras se ve, la anécdota cuenta como **vista** para ese usuario (`AnecdoteSeen`, origen nuevo `video`). Igual que con «Ver sin jugar», ya no le saldrá en el juego. El reproductor manda un aviso al servidor (`sendBeacon`) al pasar el segundo en que empieza la solución, que se guarda en `VideoJob.options["reveal_at"]`.
- No se muestra a quien tenga vetado a algún protagonista, igual que la anécdota.
- La **narración suelta** (el audio sin pitidos) solo se puede oír con la anécdota ya completa para ese usuario.
- La miniatura y el MP4 se sirven con sesión, como el resto de vídeos.

### 3.7 Formato y opciones

- **Horizontal 16:9** por defecto, pensado para verlo en familia en la tele. **Vertical** como opción en la generación manual. Se aplican las reglas de lienzo de 7.1 de vídeos.
- Color natural.
- Opciones del formulario manual: formato, canción (automática —por el tono, ver 3.5—, sin música o una concreta, con el buscador de siempre) y duración de la pausa (3, 5 u 8 s, solo en el juego).

---

## 4. Generación: uno por anécdota y nunca sobrescribir sin confirmar

### Regla

**Cada anécdota tiene como mucho un vídeo**: el vigente.

- `Anecdote.video`: FK a `VideoJob`, nula.
- **Índice único parcial** en `VideoJob(anecdote)` con `status IN (queued, running)`. Así, por mucho que se pulse, no puede haber dos trabajos de la misma anécdota a la vez.
- Un vídeo nuevo **solo sustituye** al anterior cuando se ha generado bien. Entonces se apunta en `Anecdote.video` y el anterior se borra (`StoredObject` y `FileCleanup`). Si falla, el anterior se queda.

### 4.1 Automática, por la noche

En la ventana de `VIDEO_AUTO_WINDOW`, después de los vídeos de cumpleaños y antes que los demás automáticos, se generan como mucho `VIDEO_ANECDOTE_AUTO_PER_NIGHT` (3) vídeos de anécdotas que cumplan **todo** esto:

- narración `ready`, con palabras;
- pregunta `ready` o `failed` (no `pending`);
- al menos una foto (3.1);
- **sin vídeo**;
- sin trabajo en cola.

Van primero las anécdotas más recientes. **La tarea nocturna nunca sustituye un vídeo existente**, esté desactualizado o no.

### 4.2 Desactualizado

`source_fingerprint` del vídeo = hash de:

- la narración (`narration_key`) y el texto;
- la pregunta (en el estilo `story`, el título que se muestra y el estilo; la huella de un `riddle` no lleva estilo, así que los vídeos de antes siguen al día en modo juego);
- los protagonistas;
- la foto relacionada y la época;
- la lista de fotos de 3.1.

Se compara con la huella en el estilo del modo actual: al cambiar de modo, los vídeos del otro estilo quedan **desactualizados**, sin rehacerse solos. Si cambia, en la página de la anécdota, solo para el autor y los administradores, aparece **«Hay cambios desde que se hizo el vídeo»** con «Rehacer el vídeo» (ver 4.3). Nada se regenera solo.

### 4.3 A mano

En la página de la anécdota, para el autor y los administradores:

- **Sin vídeo**: «Crear vídeo» abre el formulario (3.7) y lo encola. Una anécdota sin narración, sin foto o con la pregunta `pending` muestra el botón desactivado con el motivo.
- **Con vídeo**: «Rehacer el vídeo» abre el mismo formulario. Al enviarlo aparece la confirmación **«Ya hay un vídeo de esta anécdota. El nuevo lo sustituirá cuando esté listo. ¿Seguir?»**, con «Sustituir» y «Cancelar».
  - La confirmación también se comprueba en el servidor: el POST lleva `replace=1`, y sin él, con vídeo existente, se responde 409. La vista vuelve a pedir la confirmación.
- **Con un trabajo en cola o en marcha**: el botón queda desactivado («Generando el vídeo… N %») y se ofrece «Cancelar». El estado se vuelve a pedir cada 3 s (`anecdote_video_status`), también en la tarjeta de «En preparación» («Generando… N %»), y al terminar el trabajo la página se recarga para enseñar el vídeo y sus avisos.
- Se aplica el límite de una tarea manual por usuario a la vez y la cola única de vídeos (8.2 de vídeos). La generación manual va por delante de la automática.

### Arreglar el sonido de los vídeos que ya existen

`python manage.py anecdote_video_remix` (en el worker) vuelve a calcular **solo el audio** (pitidos y música) con las reglas actuales y lo sustituye en el MP4 **sin volver a codificar la imagen** (`ffmpeg -c:v copy`): son segundos por vídeo.

- Usa la misma canción del vídeo, que se vuelve a descargar de Navidrome. Si ya no está, o el vídeo no tenía, elige una automática y lo anota en el aviso del trabajo. Si Navidrome no responde, no toca el vídeo, para no dejar sin música uno que la tenía.
- `--dry-run` lista los vídeos con los segundos de pitido que tienen y los que tendrán, y su canción. `--anecdote ID` actúa solo sobre uno.
- Sustituye el fichero del vídeo actual, así que pide confirmación («Se sustituirá el audio de N vídeos. ¿Seguir? [s/N]»), salvo con `--yes`.
- El fichero nuevo se escribe aparte y solo cuando está completo sustituye al anterior, que va a `FileCleanup`. No cambian `source_fingerprint` ni `reveal_at`.

### Cambiar de estilo los vídeos que ya existen

`python manage.py anecdote_videos_restyle` (en el worker) encola **«Rehacer el vídeo»** en el estilo del modo actual para las anécdotas cuyo vídeo vigente tiene otro, sin tocar el formato ni la canción (la que eligió la música automática, si era automática).

- `--dry-run` las lista («anecdote 12 · job 40 · riddle → story»).
- Sin `--yes` pide confirmación: «Se rehará el vídeo de N anécdotas y se sustituirá el actual cuando el nuevo esté listo. ¿Seguir? [s/N]».
- Los trabajos van como **automáticos**, por detrás de los manuales. El vídeo anterior sigue hasta que el nuevo termina bien.

### 4.4 Espacio

Los vídeos de anécdotas **no entran** en la limpieza automática por espacio (`VIDEO_AUTO_MAX_BYTES`): si se borraran, la tarea nocturna los volvería a generar. Ocupan poco, pero aparecen en la pantalla de almacenamiento como tipo «Anécdotas», con su total, para poder borrarlos a mano.

---

## 5. Galería → Anécdotas

Sustituye a la lista actual de `/anecdotes/`. Esa plantilla se elimina, aunque la ruta se mantiene y ahora pinta esta pestaña.

### Pestañas

- `templates/catalog/_gallery_tabs.html` gana una tercera pestaña: **Fotos | Eventos | Anécdotas**. Enlaza a `anecdote_list` (`/anecdotes/`), que se muestra **como pestaña de la galería**, con el mismo encabezado y las pestañas arriba (`tab="anecdotes"`).
- La etiqueta accesible pasa a «Fotos, eventos o anécdotas».
- Las tres pestañas tienen que caber en una fila a 390 px, como en el control segmentado actual.
- **Se quita la entrada «Anécdotas» del menú de usuario**: a las anécdotas se llega por la galería. Los enlaces que ya apuntan a `/anecdotes/`, como el de «Faltan anécdotas» del quiz, siguen funcionando.

### Botón flotante

- En Fotos y Eventos sigue siendo **«Subir»**.
- En Anécdotas es **«Nueva anécdota»**, con el icono `record_voice_over` (hay que añadirlo al sprite con `scripts/make_icons.py`). Abre el diálogo de tres pasos de 1.1: cuéntala, quiénes son, revisa y publica.

### Contenido: los vídeos

Una rejilla de **tarjetas de vídeo**, una por anécdota **con vídeo**, de la más reciente a la más antigua. Son 2 columnas a 390 px y 4 a 1440 px, con la misma carga progresiva de la galería.

- **Tarjeta**:
  - la miniatura en 16:9: la portada con el título (modo historia) o con la pregunta, que nunca enseña una foto sin difuminar (modo juego);
  - un icono de reproducir grande y la duración en una esquina («1:42»);
  - debajo, el **título** o la **pregunta** (2 líneas como mucho); en modo historia, los **protagonistas** (chips pequeños con la cara, como mucho 3, y «+N»); la época y «Contada por …»;
  - en modo juego, un punto de color «Nuevo» si quien mira no lo ha visto hasta la solución.
- **Al tocarla**, se abre el reproductor: un `<dialog>` a pantalla completa en móvil y centrado y grande en escritorio. Tiene los controles nativos y, debajo, «Contada por …» y la época.
  - Al cerrarlo después de la solución, aparecen los protagonistas (chips con cara) y la anécdota completa, con un enlace a la foto relacionada. Si se cierra después de la solución pero antes del final, el primer «Cerrar» (o Esc, o tocar fuera) para y oculta el vídeo y los muestra; el segundo cierra.
  - En modo historia, al cerrarlo se ven siempre el texto completo, los protagonistas y la foto relacionada.
- En modo juego, **nunca se ven los protagonistas en la tarjeta** (ni chips ni caras) salvo en las anécdotas ya completas para quien mira.
- **Filtros** (chips encima de la rejilla): «Mías» y, en modo historia, **«De…»** (un buscador de persona que deja las anécdotas en las que es protagonista; respeta los vetos); en modo juego, «Sin ver» (las que quien mira no ha visto hasta la solución) en lugar de «De…».
- Nunca aparecen vídeos de anécdotas con protagonistas vetados por quien mira.
- Menú `⋮` de la tarjeta, solo para el autor y los administradores: «Editar», «Volver a narrar», «Cambiar título» (modo historia) y «Rehacer el vídeo» (4.3).

### En preparación

Solo para **el autor** (sus anécdotas) y para los **administradores** (todas): encima de la rejilla hay una **franja horizontal desplazable** titulada «En preparación», con las anécdotas que todavía no tienen vídeo. Cada una es una tarjeta pequeña con fondo tonal, la pregunta (o «Sin pregunta todavía») y un chip de estado:

- «Generando… 40 %», si tiene un trabajo en marcha;
- «Vídeo esta noche», si cumple todo lo de 4.1;
- **«Sin narrar»**, con el botón **«Narrarla»** (1.4), en las anécdotas escritas antes de este cambio;
- «Falta una foto» o «Falta la pregunta» («Falta el título» en modo historia, que en la práctica nunca bloquea porque hay título calculado), según lo que le falte;

más **«Crear vídeo»** cuando ya se puede generar a mano. El resto de usuarios no ven esta franja: para ellos, una anécdota sin vídeo solo existe en el juego.

### Vacía

Si no hay ningún vídeo (y, para quien la ve, nada en preparación): «Aún no hay anécdotas en vídeo. ¡Cuenta la primera!», con el botón «Nueva anécdota».

---

### Página de la anécdota

La lista antigua de `/anecdotes/` desaparece, pero cada anécdota tiene su página, `/anecdotes/<id>/`: su tarjeta (en modo historia, siempre completa con sus protagonistas y «Cambiar título»; en modo juego, completa o con los nombres ocultos, con «Adivinar», «Ver sin jugar», avisos y privacidad como hasta ahora), su vídeo si lo tiene y, para el autor y los administradores, el bloque **«Narración y vídeo»**: el estado de la narración, «Narrarla» o «Volver a narrar», el aviso de texto distinto de lo contado, el de «Hay cambios desde que se hizo el vídeo», el de por qué el vídeo salió sin música (el aviso del trabajo) y «Crear vídeo», «Rehacer el vídeo» o «Cancelar». Los avisos, la auditoría y las tarjetas enlazan a esta página. En escritorio, la anécdota y el bloque van en dos columnas.

«Crear vídeo» y «Rehacer el vídeo» abren una página con el formulario (formato, pausa —solo en modo juego— y música, con el buscador de canciones de siempre). Si falta algo para el vídeo, el formulario dice qué.

Los vídeos de anécdotas no aparecen en la pantalla «Vídeos» ni en las novedades de vídeos: su sitio es Galería → Anécdotas.

---

## 6. Variables

| Variable | Servicio | Por defecto |
|---|---|---|
| `ANECDOTE_NARRATION_MIN_SECONDS` | web | `10` |
| `ANECDOTE_NARRATION_MAX_SECONDS` | web | `240` |
| `ANECDOTE_GAME` | web y worker | `false` (estilo `story`); `true`, estilo `riddle` ([anécdotas](anecdotes.md)) |
| `ANECDOTE_VIDEO_PAUSE_SECONDS` | worker | `5` (estilo `riddle`) |
| `VIDEO_ANECDOTE_AUTO_PER_NIGHT` | worker | `3` |
| `VIDEO_ANECDOTE_MUSIC_TAGS` | worker | `Anécdota` (respaldo cuando el tono no tiene canciones) |
| `ANECDOTE_MOODS` | web y worker | `Divertido,Emotivo,Nostálgico,Tierno,Aventura` (los tonos, ver 3.5; vacío: sin tonos) |
| `ANECDOTE_NAME_COVER` | worker | `tone` (tono suave sobre los nombres) o `mute` (solo silencio); estilo `riddle` |

Si las etiquetas (de respaldo y de los tonos) no existen, se crean vacías al migrar, para que aparezcan en la pantalla de música y se les puedan asignar canciones.

## 7. Textos, uso y documentación

- Textos en español con su traducción al inglés en el `.po`.
- En `phototag/features.json`: `anecdote_narrate`, `anecdote_renarrate`, `anecdote_video_create`, `anecdote_video_replace`, `anecdote_video_watch` (al llegar a la solución) y `anecdote_people_fix` (al cambiar algo de lo detectado en el paso 2, para saber cuánto acierta el reconocimiento).
- Documentación:
  - `anecdotes.md`: la narración es obligatoria y las antiguas se pueden narrar;
  - `videos.md`: la fuente «anecdote», su estructura y la regla de un vídeo por anécdota;
  - `anecdote-voice-and-question.md`: el dictado pasa a ser «Cuéntala», y `stt` da tiempos;
  - `gamification.md`: +15;
  - `music-tags.md`: las etiquetas nuevas;
  - `deploy.md`: las variables;
  - `screens.md` (y donde se describa el menú de usuario): la entrada «Anécdotas» desaparece del menú; la hoja nueva, la pestaña Galería → Anécdotas y el reproductor;
  - `ui.md` o donde esté descrita la galería: la tercera pestaña y el botón «Nueva anécdota».

## 8. Pruebas

- **Estilo `story`** (`tests/videos/test_anecdote_story_video.py`): estilo por defecto según el modo y sin pausa; portada, narración, final y créditos, sin pausa ni tic-tac y con `reveal_at` 0; subtítulos con los nombres; portada con el título y «Contada por …»; fotos sin difuminar; el estilo y el título en la huella (y un vídeo `riddle` desactualizado en modo historia); nunca espera por el título; un vídeo real en el que el primer nombre suena como se grabó; `anecdote_videos_restyle` (`--dry-run` no cambia nada, pide confirmación, encola solo los de otro estilo con su formato y su canción, y el anterior sigue hasta que el nuevo termina). Los tests del estilo `riddle` van con `ANECDOTE_GAME=true`.

- **Narración**:
  - sin narración no se puede publicar;
  - por debajo del mínimo se rechaza y al llegar al máximo se para;
  - si `stt` falla, se publica con el texto escrito a mano y el worker consigue después las palabras;
  - una subida sin usar se borra a las 24 h;
  - el audio se sirve solo a quien tiene la anécdota completa y nunca sin sesión;
  - al volver a narrar, la anterior se borra solo cuando la nueva está `ready`;
  - +15 puntos una sola vez.
- **`stt`**: devuelve palabras con tiempos crecientes, con un reconocedor simulado que da tokens y tiempos; con `durations`, el final es el del último token más su duración; sin ellas, la estimación; una palabra seguida de una pausa de 8 s dura como mucho 1,2 s. `word_end` corrige igual las palabras guardadas con el criterio antiguo.
- **Alineación**:
  - un texto idéntico empareja todo;
  - una palabra corregida se interpola;
  - un texto muy distinto (< 0,6) pasa a subtítulos por frases y aviso, pero solo pita los nombres que se oyen, nunca la frase;
  - cambiar el texto vuelve a alinear sin transcribir.
- **Fotos**: el orden de 3.1, los duplicados fuera, el mínimo de 1 con su motivo, y el reparto de duraciones con pocas y con muchas fotos.
- **Sin destripar**:
  - en la portada y la narración, los píxeles de las caras de los protagonistas están difuminados y los de los demás no (comparando con la foto, en una imagen sintética);
  - en la solución, sin difuminar;
  - en el audio, el tramo de un nombre es el tono (energía en 520 Hz) y el resto es la voz;
  - pitidos: un nombre seguido de una pausa larga pita como mucho 1,5 s; un nombre corregido («Mariví» / «Maribí») pita en su sitio; uno que no se oye no pita y deja `anecdote_beep_missed`; las palabras interpoladas no aportan tramos; el aviso salta por encima del 15 %;
  - el tono tiene energía en 520 y 780 Hz y nada en 880, a −30 dBFS ± 1; con `mute` no hay tono;
  - los subtítulos llevan `███`;
  - la miniatura es la portada.
- **Sonido**: la envolvente baja 14 dB ± 1 en las zonas de voz, con sus rampas, y está a nivel normal fuera; en un mezclado sintético (voz a −20 dBFS en 10–20 s, música de ruido rosa), la música en 12–18 s está entre 12 y 16 dB por debajo de la de 2–8 s y por encima de −40 dBFS; el tic-tac está a −24 dBFS. El aviso del trabajo («sin música», «muchos nombres tapados») lo ven el autor y los administradores y nadie más; el formulario avisa si las etiquetas no tienen canciones.
- **`anecdote_video_remix`**: `--dry-run` no cambia nada; sin `--yes` pide confirmación; el MP4 nuevo conserva la imagen (mismo número de fotogramas y mismo hash del flujo de vídeo) con el audio nuevo; el anterior se borra solo después; sin Navidrome no toca el vídeo.
- **Generación**:
  - el índice único impide un segundo trabajo de la misma anécdota;
  - la tarea nocturna solo coge anécdotas sin vídeo y nunca sustituye;
  - el manual con vídeo existente sin `replace=1` da 409;
  - con `replace=1`, el anterior sigue hasta que el nuevo termina bien y se borra después;
  - si falla, el anterior se queda;
  - el desactualizado avisa y no se regenera solo;
  - los vídeos de anécdotas no entran en la limpieza automática.
- **Vista**:
  - en el juego, «Ver el vídeo» aparece **solo al acertar** y nunca al fallar, ni en «Adivinar»;
  - el aviso de solución marca la anécdota como vista (origen `video`) y deja de salir en el juego;
  - no se muestra a quien tiene vetado a un protagonista.
- **Galería → Anécdotas**:
  - las tres pestañas, con «Anécdotas» marcada;
  - el menú de usuario ya no tiene la entrada «Anécdotas»;
  - el botón flotante dice «Nueva anécdota» y abre el diálogo, mientras que en Fotos y Eventos sigue diciendo «Subir»;
  - solo salen las anécdotas con vídeo, de la más reciente a la más antigua;
  - «En preparación» solo la ve el autor (las suyas) y los administradores (todas), con los chips correctos;
  - las tarjetas de anécdotas no completas no enseñan protagonistas;
  - los filtros «Sin ver» y «Mías»;
  - el estado vacío.
- **Reconocer personas** (1.6):
  - con la anécdota de la empanada, un catálogo de prueba (narrador vinculado con «Soy yo», con su madre, Aly, María y Sonia) y la IA de texto simulada, salen protagonistas el narrador, Aly y María, y también salen Mamá y Sonia;
  - dos «María» sin ventaja clara quedan como duda, y con una prima del narrador frente a una desconocida se elige la prima;
  - «mi hermana» con dos hermanas queda como duda;
  - sin «Soy yo», las palabras de parentesco no se resuelven y aparece el aviso;
  - las personas vetadas nunca salen;
  - **a la IA solo le llegan etiquetas `[P1]` y `███`, ningún nombre del catálogo**;
  - sin motor de texto, todas pasan a protagonistas, sin máximo;
  - un JSON inválido se ignora;
  - un nombre que no está en el catálogo sale como «no encontrado».
- **Diálogo**:
  - los tres pasos con «Atrás» sin perder nada;
  - no se puede publicar sin narración ni sin protagonistas;
  - si `stt` falla, los pasos 2 y 3 se rellenan a mano.
- **Visual** a 390 px y a 1440 px: los tres pasos del diálogo (con chips de protagonistas, «También salen» y dudas), la pestaña Anécdotas (rejilla, «En preparación» y vacía), el reproductor y el formulario con la confirmación de sustituir.
- **Real**: en el PR, un vídeo de una anécdota narrada de prueba con dos protagonistas, con capturas de la portada, la narración (con caras difuminadas y subtítulos), la pausa y la solución, y el tiempo que tardó en el NAS.
