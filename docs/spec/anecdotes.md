# Anécdotas

> Especificación de funcionalidad. Complementa a [quiz](quiz.md) y a [personas](people.md).

## Objetivo

Toda familia tiene sus anécdotas: «la que se quedó encerrada en el baño en la boda de la prima», «los dos que se perdieron en la Feria del 88». Se quiere poder **contarlas por escrito asociadas a una o varias personas** y convertirlas en un **minijuego**: leer la anécdota y adivinar quiénes son sus protagonistas.

> **Anécdotas narradas** ([anécdotas narradas y su vídeo](anecdote-videos.md)): cada anécdota nueva se cuenta en voz alta; las escritas antes se pueden narrar («Narrarla»). La página `/anecdotes/` es ahora la pestaña Galería → Anécdotas, con los vídeos, y cada anécdota tiene su página `/anecdotes/<id>/`.

A diferencia de las [historias contadas](voice-stories.md), una anécdota no va ligada a una foto sino a **personas**.

## Modo historia (por defecto) y modo juego (`ANECDOTE_GAME`)

Probado en familia, contar anécdotas gusta, pero como juego no encaja. Por eso hay dos modos, que se eligen con la variable `ANECDOTE_GAME` (web y worker). La única forma de consultarla es `anecdotes.game_enabled()`.

- **Modo historia** (`ANECDOTE_GAME=false`, por defecto). Una anécdota es una historia para **ver y escuchar**:
  - se cuenta en voz alta y tiene su vídeo ([anécdotas narradas](anecdote-videos.md)) con la voz, las fotos y los protagonistas tal cual;
  - **nada se tapa**: ni nombres en el texto, ni pitidos en la voz, ni caras difuminadas, ni pausa para adivinar;
  - la encabeza un **título** corto en forma de titular («La empanada que no llegó al día siguiente»), propuesto por la IA o escrito por el autor (ver «Título»);
  - el quiz **no** ofrece el tipo «Anécdotas», Inicio no las anuncia y las rutas `anecdote_guess`, `anecdote_reveal` y `anecdote_hide` responden 404. El worker no pide preguntas del juego; las que ya existen se conservan sin usarse.
- **Modo juego** (`ANECDOTE_GAME=true`). Todo como estaba: el tipo de quiz «Anécdotas», la pregunta del juego, los nombres ocultos, «Adivinar» y «Ver sin jugar», sacar del juego y el vídeo de adivinanza. Lo que en este documento va marcado con **(solo con `ANECDOTE_GAME=true`)** solo existe en este modo.

En los dos modos se mantienen la narración obligatoria, la transcripción con tiempos, el reconocimiento de personas al contar, un vídeo por anécdota, los avisos de protagonistas incorrectos, los vetos y los +15 puntos por contar una anécdota narrada.

### Título

| Campo | Descripción |
|---|---|
| `title` | Hasta 90 caracteres |
| `title_source` | `ai` o `author` |
| `title_status` | `none`, `pending`, `ready` o `failed` |
| `title_text_hash` | Como el de la pregunta: si el texto cambia y el título es de la IA, vuelve a `pending` |
| `title_prompt_version` | Versión de las instrucciones con que se generó (`TITLE_PROMPT_VERSION = 1`) |

- Lo genera el mismo bucle del worker que la pregunta ([dictado y pregunta](anecdote-voice-and-question.md)), con el mismo motor de texto, máximo diario por anécdota, registros y pausa: operación `anecdote_title` (`catalog/services/anecdote_title.py`). Se envía el texto con **todas las personas ocultas** (`mask_everyone`), por privacidad hacia el proveedor.
- Validación, con un reintento con corrección y `failed` si falla dos veces: de 3 a 90 caracteres en una línea, sin «¿» ni «?», sin nombres del catálogo ni de los protagonistas (con sus apodos), como mucho 12 palabras. Las comillas del principio y del final se quitan antes, y el punto final también.
- **Sin motor de texto o con `failed`**, se muestra el principio del texto, cortado en la última palabra completa antes de 60 caracteres y con «…». Ese título calculado no se guarda.
- El autor y los administradores lo cambian con **«Cambiar título»** (en «Editar», en la página de la anécdota y en el menú `⋮` del vídeo). Pasa a `author` y la IA ya no lo toca; dejar el campo vacío lo devuelve a la IA.
- `anecdote_questions --titles [--dry-run]` pone en `pending` las anécdotas sin título.
- Se ve en la tarjeta del vídeo y en la página de la anécdota, como su nombre, y en la portada del vídeo.

## Conceptos

- Una **anécdota** es un texto breve con **uno o más protagonistas** (personas del catálogo, sin máximo), su autor y, opcionalmente, una época y una foto relacionada.
- Las anécdotas **no se votan**: son el recuerdo de quien las cuenta. Pero cualquiera puede avisar de que los protagonistas no son correctos (ver «Avisos de error»).
- En el juego, los nombres de los protagonistas se **ocultan** en el texto.

## Modelo de datos (app `catalog`)

**`Anecdote`**:

| Campo | Descripción |
|---|---|
| `text` | La anécdota, de 40 a 1.500 caracteres |
| `protagonists` | Personas (M2M, al menos 1 y sin máximo; las fusionadas se resuelven y las provisionales se descartan) |
| `author` | Usuario que la escribió (`SET_NULL`) |
| `told_by` | Persona que la contó, si no es el propio usuario (como en las historias; opcional) |
| `era_year`, `era_precision` | Época opcional: año (`year`, «Hacia 1988») o década (`decade`, «Años 80») |
| `photo` | Foto relacionada opcional (`SET_NULL`), que se enseña al resolverla |
| `question`, `question_source`, `question_status`, `question_text_hash`, `question_attempts` | Pregunta del juego, propuesta por la IA de Google o escrita por el autor ([dictado y pregunta del juego](anecdote-voice-and-question.md)) |
| `title`, `title_source`, `title_status`, `title_text_hash`, `title_prompt_version` | Título (modo historia, ver «Título») |
| `hidden_from_quiz` | Sacada del juego (ver «Privacidad») |
| `created_at`, `updated_at` | Fechas |

**`AnecdoteReport`**: anécdota, usuario, motivo (texto breve), estado (`open`, `resolved`, `dismissed`), fechas. Uno abierto por anécdota y usuario.

**`AnecdoteSeen`**: usuario, anécdota, fecha, origen (`quiz`, `page` —«Ver sin jugar»—, `person` —ficha de persona—) y si la resolvió acertando. Para no repetir anécdotas en el juego y para saber cuáles puede ver completas.

**`AnecdoteGuess`**: anécdota y usuario que la acertó en el juego (referencia del punto al autor).

Al fusionar personas, las anécdotas de la persona fusionada pasan a la otra.

## Escribir una anécdota

- Desde la **ficha de una persona**, sección **«Anécdotas»**, botón **«Contar una anécdota»** (esa persona ya viene como protagonista); desde la página **«Anécdotas»**; y desde una foto, con **«Contar una anécdota de esta foto»** en su sección de historias (la foto y las personas que salen en ella vienen puestas).
- Formulario en una hoja (hoja inferior en móvil, centrada en escritorio):
  1. **Protagonistas**: chips con el autocompletado de nombres de siempre; al menos uno, sin máximo.
  2. **La anécdota**: área de texto con contador. Consejo visible: en modo historia, «Cuéntala con sus nombres: se verá tal cual»; en modo juego, «Escríbela para que se pueda adivinar: no hace falta poner los nombres de los protagonistas; si los pones, se ocultarán en el juego».
  3. **Más detalles (opcional)**: época (año, «hacia ese año» o «esa década»), «¿Quién la cuenta?» (yo u otra persona) y **foto relacionada**: cuadrícula con las fotos en las que salen los protagonistas elegidos (se actualiza al cambiarlos), filtrable por tipo de evento, o «Ninguna».
- Junto al texto, **«Dictar»** graba y pasa a texto lo dicho con un modelo local, si el servicio `stt` está ([dictado y pregunta del juego](anecdote-voice-and-question.md)).
- En modo historia, «Ver cómo queda» muestra el **texto completo** con el título (o «La IA lo propondrá en un momento») y los protagonistas, y deja cambiar el título.
- En modo juego, «Ver cómo queda» muestra la **vista previa de cómo se verá en el juego**, con los nombres ya ocultos, la pregunta del juego (la propone la IA y el autor puede cambiarla) y la instrucción que se hará, para que el autor compruebe que no se escapa ninguna pista obvia. Puede volver a editar o publicar.
- El autor puede editarla o borrarla después; un administrador también.

## Ocultar los nombres (solo con `ANECDOTE_GAME=true`)

En el juego, y donde el usuario todavía no la ha visto, el texto se muestra con los protagonistas ocultos (servicio `catalog/services/anecdotes.py`, `mask`):

- Se sustituyen por **«███»** todas las apariciones (sin distinguir mayúsculas ni tildes, y como palabra completa) de su **nombre visible completo**, **cada palabra de ese nombre** (nombre de pila y apellidos: las personas solo tienen un nombre visible, así que se tapan todas sus palabras salvo las partículas «de», «del», «la»…), sus **apodos** (de una o varias palabras) y **tratamiento + nombre** («la Tita Pepa», «Pepi») ([personas](people.md)). Primero los términos más largos.
- Si el texto nombra a **otras personas** del catálogo que no son protagonistas, se dejan, porque son pistas legítimas (salvo que compartan una palabra del nombre con un protagonista, como un apellido).
- Los nombres que son también palabras comunes (lista `COMMON_WORDS`: «Rosa», «Pilar», «Luz», «Blanco», «Moreno»…) solo se ocultan con mayúscula inicial.

## La página «Anécdotas»

- Ruta `/anecdotes/`, enlazada desde el menú del usuario y desde la página de cada anécdota del quiz.
- Lista de anécdotas, de la más reciente a la más antigua, con sus protagonistas (chips con su cara), época, quién la contó y foto si la tiene.
- En modo historia, todas se muestran **completas**, con sus protagonistas. Lo que sigue es del modo juego.
- **Para no estropear el juego**, solo se muestran **completas** las anécdotas que el usuario ya ha visto (jugadas, reveladas o leídas en una ficha), las que ha escrito él y las que están fuera del juego; las demás aparecen **con los nombres ocultos y sin chips**, con el botón «Adivinar» (abre una pregunta suelta de ese tipo, sin puntos) y «Ver sin jugar» (la revela y cuenta como vista).
- Filtro por persona (solo con las anécdotas ya completas para el usuario).
- En la **ficha de una persona**, la sección «Anécdotas» las muestra completas (ya se sabe uno de los protagonistas), y esas anécdotas no se usan en el juego para ese usuario hasta pasados 30 días desde que las vio ahí.
- Nunca se muestran anécdotas con protagonistas vetados por el usuario ([vetar personas](vetoes.md)).

## El juego: tipo de quiz «Anécdotas» (solo con `ANECDOTE_GAME=true`)

Un tipo nuevo de [quiz](quiz.md), con su tarjeta (después de «Apodos»):

- **Pregunta**: si la anécdota tiene pregunta del juego, arriba como titular («¿Quiénes se comieron una empanada entera?»); después, el texto de la anécdota con los nombres ocultos y, si la tiene, la época («Hacia 1988»).
  - **Un protagonista**: «¿De quién es esta anécdota?», con 4 opciones (avatar y nombre).
  - **Varios**: «¿Quiénes son? Elige 2» (o las que sean), con 6 opciones para 2 o 3 protagonistas y, a partir de 4, los protagonistas más 4 incorrectas, para marcar. «Comprobar» se activa con exactamente N marcadas y es un acierto solo si coinciden todas.
- **Opciones incorrectas**: primero personas **cercanas a los protagonistas** según el [árbol](family-tree.md) (hermanos, primos, pareja y parientes deducidos) y de la **misma época** (año de nacimiento si se conoce de ambos; si no, año medio de sus fotos); nunca personas con el mismo nombre visible que un protagonista ni mascotas salvo que algún protagonista lo sea.
- **Al responder**: se marcan en verde los protagonistas y en rojo los fallos, y se muestra **la anécdota completa** con los nombres, quién la contó, la foto relacionada si la hay y enlaces a las fichas. El identificador de la anécdota nunca se envía al navegador antes de responder.
- **Selección**:
  - Nunca anécdotas escritas por el propio jugador ni sacadas del juego, ni con protagonistas vetados por él, ni con un aviso de error abierto.
  - Primero las que el jugador **no ha visto** nunca; después, las vistas hace más tiempo.
  - Las anécdotas donde el jugador **es protagonista** («Soy yo», [personas](people.md)) sí entran.
- **Cuándo se activa**: con al menos **10 anécdotas** jugables para ese usuario (`QUIZ_ANECDOTES_MIN`). Mientras tanto, la tarjeta dice cuántas faltan y anima a escribirlas: «Faltan anécdotas: hay 4 de 10. ¿Cuentas una?».
- **Puntos y logros**: como el resto de tipos (1 por acierto, +10 por pleno, 3 quizzes con puntos al día por tipo). Logro **«Confidente»** (3 plenos de Anécdotas).

## Puntos por escribir

- +10 por anécdota publicada con al menos 100 caracteres, como mucho 3 al día por usuario; se retiran si se borra o se acorta por debajo de 100.
- +1 al autor cada vez que alguien **acierta** su anécdota en el juego, como mucho 5 por anécdota.
- Logro **«Cuentacuentos de sobremesa»** (10 anécdotas publicadas con puntos).

## Avisos de error

- En la anécdota completa (página o ficha), **«Los protagonistas no son correctos»** pide un motivo breve y crea un `AnecdoteReport`. El autor no puede avisar de la suya: la corrige.
- Mientras tenga un aviso abierto, la anécdota no sale en el juego.
- El autor recibe un aviso push inmediato, sin nombres («Alguien cree que los protagonistas de tu anécdota no son correctos», preferencia «Anécdotas nuevas»), y en la anécdota ve los motivos con **«Corregir protagonistas»** (abre la edición; al guardar, los avisos se resuelven) o **«Mantenerlos»** (se descartan).
- Si el autor ya no está (o está desactivado) o no responde en 14 días, decide un administrador desde Administración → **«Anécdotas con avisos»**, que muestra un contador en su tarjeta.

## Privacidad

- Un usuario vinculado a una persona («Soy yo») puede **sacar del juego** cualquier anécdota en la que sea protagonista, con «No quiero que esté en el juego» (y volver a ponerla). Sigue visible en la página y en su ficha, completa, pero ya no se juega. Un administrador también puede hacerlo.
- Un administrador puede editar o borrar cualquier anécdota.
- Los **avisos push no revelan protagonistas**: preferencia «Anécdotas nuevas» (activada por defecto), resumen agrupado como el de preguntas: «Hay 3 anécdotas nuevas para adivinar» (solo las jugables para ese usuario, nunca las suyas), que abre el quiz.

## Auditoría

`anecdote.create`, `anecdote.edit`, `anecdote.delete`, `anecdote.hide_from_quiz`, `anecdote.report`, `anecdote.report_resolve`.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `ANECDOTE_GAME` | `false` | `true` activa el modo juego (quiz, pregunta, nombres ocultos y vídeo de adivinanza); `false`, el modo historia (web y worker) |
| `QUIZ_ANECDOTES_MIN` | `10` | Anécdotas jugables necesarias para activar el tipo (modo juego) |

## Tests

`tests/catalog/test_anecdote_story_mode.py` (modo historia): el interruptor (sin quiz ni anuncio en Inicio, rutas del juego con 404, nada oculto, el worker pide títulos y no preguntas); el título (respuesta válida guardada, rechazo con «?», con un nombre o con más de 12 palabras, comillas fuera, el del autor no se sobrescribe, vuelve a `pending` al cambiar el texto, título calculado sin motor, nada de nombres en lo enviado); el formulario, la vista previa y el guardado con título; la galería con título, protagonistas y «+N», el filtro «De…» y los vetos.

`tests/catalog/test_anecdotes.py` y `tests/gamification/test_quiz_anecdotes.py`, con `ANECDOTE_GAME=true` (fixture `anecdote_game`):

- Crear, editar y borrar; límites de protagonistas y de longitud; permisos.
- Ocultar los nombres: nombre completo, cada palabra, apodos de varias palabras, tratamiento + nombre, sin tildes ni mayúsculas, palabras comunes con y sin mayúscula, y nombres de otras personas que se conservan.
- Juego: pregunta de uno y de varios protagonistas; acierto exacto en selección múltiple; opciones incorrectas cercanas y sin homónimos; anécdota completa al responder.
- Selección: excluye las propias, las sacadas del juego, las de vetados y las que tienen avisos abiertos; prioriza las no vistas; incluye aquellas en las que el jugador es protagonista.
- Activación con `QUIZ_ANECDOTES_MIN` y mensaje de las que faltan.
- Página «Anécdotas» y ficha de persona.
- Puntos por escribir (límite diario), puntos al autor por aciertos (máximo 5) y logros.
- Avisos de error y decisión del administrador a los 14 días.
- Sacar del juego por el propio protagonista.
- Aviso push agrupado sin nombres.
- Revisión visual del formulario, la vista previa, la pregunta de selección múltiple y la página en 390 px y 1440 px.

## Criterios de aceptación

1. Desde la ficha de una persona se escribe una anécdota con uno o varios protagonistas y se ve cómo quedará en el juego.
2. En el juego, la anécdota aparece con los nombres ocultos y hay que acertar quiénes son; con varios protagonistas, hay que acertarlos todos.
3. Al responder se ve la anécdota completa, con quién la contó y su foto si la tiene.
4. Nadie juega con sus propias anécdotas, y lo que la página o las fichas enseñan no destripa el juego.
5. Quien sale en una anécdota puede sacarla del juego.
6. Los avisos de anécdotas nuevas no revelan de quién son.

## Fuera de alcance

- Guardar el audio de las anécdotas: se pueden dictar ([dictado](anecdote-voice-and-question.md)), pero solo queda el texto.
- Votar si una anécdota es verdad.
- Partidas en directo entre varios jugadores.
