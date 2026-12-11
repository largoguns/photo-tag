# PhotoTag — Pantalla «Eventos»

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).

## Objetivo

Llegar a cualquier evento o tipo de evento sin pasar por una de sus fotos, para ver sus fotos y sus vídeos y crear uno nuevo ([vídeos de recuerdos](videos.md)).

## Qué es un evento

No hay una entidad «Evento»: un evento es la combinación del **tipo de evento** y la **descripción libre** aceptados en la foto (por ejemplo Boda — «Boda de Luis y Ana»), sin distinguir mayúsculas ni espacios en los extremos. Una foto puede tener varios eventos (`PhotoEvent`) y cuenta en cada uno de ellos ([varios eventos por foto](multiple-events.md)). Solo hay evento si la descripción no está vacía; las fotos de un tipo sin descripción forman parte de su **temática** (el tipo de evento a lo largo de los años). Solo cuentan las fotos visibles (no descartadas) y los valores aceptados por votación ([votación](voting.md)).

## Eventos de personas

Algunos tipos de evento son **de alguien**: cumpleaños, bautizos, comuniones (una persona) y bodas (dos personas). En ellos la descripción no se escribe: se forma con las personas elegidas, para que todas las fotos del mismo evento queden escritas igual y unidas a sus protagonistas.

- **Tipos**: cada tipo de evento tiene el ajuste **«Protagonistas»**: ninguna (descripción libre), una persona o dos personas. Se edita en Administración → Tipos de evento. Por defecto, Cumpleaños, Bautizo y Comunión tienen una y Boda dos.
- **Vídeos automáticos de la temática**: la casilla «Hacer vídeos automáticos de este tipo» (`auto_theme_videos`, marcada por defecto; desmarcada en «Misceláneo», «Otros», «Varios» y «Sin clasificar»). Sin ella no se hacen vídeos automáticos de la temática ([vídeos](videos.md), 9.1); a mano sí, y los de sus eventos siguen igual.
- **Formulario**: al elegir uno de esos tipos (panel Evento de la foto, etiquetar en lote, «Cambiar nombre» del evento), la caja de descripción se cambia por una caja de persona («¿De quién es?») o dos («Primera persona», «Segunda persona»). Usan el mismo autocompletado de nombres que las caras: se elige de la lista, o se escribe un nombre nuevo, que crea una persona provisional como al identificar una cara. Debajo se ve cómo quedará: «Boda de Luis y Ana».
- **Descripción**: el nombre del tipo y los nombres de las personas (sin honorífico): «Cumpleaños de Carmen», «Boda de Luis y Ana». El nombre del tipo va en español, como el resto de datos del catálogo. Un cumpleaños es **uno por persona**: «Cumpleaños de Carmen» agrupa todas sus fiestas; los años se ven en las fotos y en el vídeo «Carmen + Cumpleaños».
- **Protagonistas guardados**: el evento aceptado de cada foto guarda quiénes son, en orden.
  - Al **renombrar** a una persona, sus eventos se vuelven a escribir: fotos, propuestas abiertas y vídeos del evento.
  - Al **fusionar** dos personas, los protagonistas pasan a la persona que queda.
- **Sugerencias y eventos conocidos**: si llega solo la descripción de un evento de personas que ya existe (una sugerencia por fotos parecidas), se usan sus protagonistas.
- **Páginas**:
  - la página del evento muestra a sus protagonistas como chips enlazados a sus fichas, sin las personas vetadas por quien mira ([vetar personas](vetoes.md));
  - la ficha de la persona tiene la sección **«Sus eventos»**.
- **Lo ya catalogado** con descripción libre («Cumpleaños de María» escrito a mano) no se enlaza solo; se ve y se enlaza así:
  - **En la foto**: el panel de evento (y la ficha del modo vista) muestra bajo cada evento de un tipo con protagonistas sus chips (cara y nombre, enlazados a su ficha, sin las personas vetadas). Si no tiene ninguno, un aviso discreto «Sin enlazar a sus personas» con el botón **«Enlazar»**, que abre el formulario del evento con el tipo elegido y las personas **sugeridas** a partir de la descripción. Es una propuesta normal (cambiar ese evento por el mismo con sus protagonistas; un administrador la guarda al momento) y, al aceptarse, la descripción pasa a formarse con sus nombres.
  - **Sugerencia** (nunca asigna nada): se quita del principio el nombre del tipo y el conector («Cumpleaños de », «Birthday of »), sin distinguir tildes ni mayúsculas; se separan los nombres por « y », « e », « & » o coma (dos en las bodas, uno en el resto); cada nombre, sin artículo inicial («la Tita Pepa»), se busca como en el campo de nombre: nombre, nombre con honorífico o apodo. Con una sola coincidencia se sugiere; con varias, la persona con cara aceptada en esa foto; si siguen siendo varias o ninguna, ese hueco queda vacío. Si la descripción no se puede interpretar, no se sugiere nada.
  - **Duplicados**: proponer el evento exacto que la foto ya tiene, con los mismos protagonistas, dice quién está enlazado («La foto ya tiene «Cumpleaños de María», con María.»). Con otra persona del mismo nombre se crea la propuesta, y la vista previa del formulario muestra el número de fotos de cada homónimo («María · 12 fotos»).
  - **Administración → «Eventos sin protagonistas»** (con su contador en la portada): cada evento de un tipo con protagonistas que tiene fotos sin enlazar, con su número de fotos y la sugerencia («Cumpleaños de María · 14 fotos · ¿María López?»). Por cada uno: **«Enlazar»** con la sugerencia o **«Elegir personas»** (mismos controles que el formulario de evento), que se aplica a todas las fotos del evento sin protagonistas con una propuesta decidida por el administrador por foto, aceptada al momento; si la descripción cambia («Maria» → «María»), sus vídeos pasan al nombre nuevo, como en «Cambiar nombre». **«Enlazar todos los sugeridos»** aplica de golpe las sugerencias sin ambigüedad, con una confirmación que dice cuántos eventos y fotos se tocan. **«Dejar así»** lo marca como revisado (`EventLinkSkip`: tipo y descripción normalizada) y deja de contar; se puede deshacer. Queda en la auditoría (`event.link_protagonists`, `event.link_protagonists_skip`). En móvil, una tarjeta por evento; en escritorio, una tabla con las acciones en línea.
- **Límites**:
  - la descripción incluye los nombres, así que el nombre de una persona vetada se ve en el título del evento;
  - dos personas distintas con el mismo nombre darían el mismo texto y, por tanto, el mismo evento.

## Tipos de evento: sugerencias de la IA de texto

En el formulario de un tipo de evento (Administración → Tipos de evento, «Nuevo tipo» y «Editar»), el botón **«Sugerir con IA»** propone a partir del **nombre** el **nombre en inglés**, las **etiquetas de música** (de 1 a 3, por preferencia, solo entre las que existen) y los **protagonistas** (ninguna, una o dos personas). **Nada se guarda solo**: las propuestas rellenan el formulario y se guardan con «Guardar». Solo se envía el nombre del tipo (con `anecdotes.mask_everyone`, por si alguien escribió un nombre de persona) y los nombres de las etiquetas «Disponibles», en su orden. Usa el [motor de texto](anecdote-voice-and-question.md) de las anécdotas (OmniRoute con el combo `phototag`).

- **Petición al worker** (`TextAiRequest`: `kind`, `payload` con `name` y `tags`, `status` `pending`/`done`/`failed`, `result`, `error`, `requested_by`, `created_at`, `finished_at`). La web la deja y el worker, que tiene la clave, la atiende cada `TEXT_AI_POLL_SECONDS` (5 s), como mucho 5 por vuelta, con `text_ai.ask(..., "event_type_suggest")`: cuenta en `TEXT_AI_DAILY_MAX`, respeta la pausa (con el motor en pausa no hace nada) y deja la línea `event=event_type_suggest` del registro. Las peticiones de más de 24 h se borran por la noche. Como mucho **10 por usuario y hora** («Has pedido muchas sugerencias; prueba dentro de un rato»).
- **Instrucciones** (`catalog/services/event_type_ai.py`, `SYSTEM`): responder solo con `{"name_en": "…", "music_tags": ["…"], "subjects": 0|1|2}`, con ejemplos de nombre en inglés («Aniversario de boda» → «Wedding anniversary») y de protagonistas (1: cumpleaños, bautizo, comunión, graduación, jubilación, despedida; 2: boda, aniversario de boda, pedida de mano, viaje de novios, luna de miel; 0: Navidad, vacaciones, feria, excursión, comida familiar). Usuario: `Tipo de evento: <nombre>` y `Etiquetas disponibles: <lista>`.
- **Validación**: se quita un bloque de código (```json) antes de leer el JSON. `name_en`: de 1 a 100 caracteres, una línea, sin comillas alrededor, y se rechaza si es igual al nombre en español y lleva letras propias del español (ñ, tildes). `music_tags`: comparadas con `name_key` con las disponibles y sustituidas por su nombre exacto; las que no existen se descartan, sin repetidas y como mucho 3 (puede quedar vacía). `subjects`: entero 0, 1 o 2. Un JSON ilegible o un `name_en`/`subjects` incorrecto se repite **una vez** con «Responde solo con el JSON, con el formato indicado»; si vuelve a fallar, `failed`.
- **En el formulario**: el botón tonal (icono `auto_awesome`) va junto a «Nombre», solo con el motor disponible (`text_ai.available()`), desactivado con el nombre vacío, y usa el nombre escrito en ese momento. Al pulsarlo aparece una franja «Pidiendo sugerencias…» que se refresca cada 2 s (como mucho 60 s) y luego **«Sugerencias de la IA»** con tres filas (nombre en inglés, etiquetas de música, protagonistas), cada una con su valor y **«Usar»**, y debajo **«Usar todas»** y **«Descartar»**. «Usar» rellena el campo en el navegador (las etiquetas separadas por comas). Si el campo tiene otro valor, la fila lo dice («(ahora: Festivo)») y «Usar todas» lo sustituye igual; si coincide, «✓ Igual que ahora», sin botón. Si el tipo ya tiene eventos y la propuesta de protagonistas es distinta: «Este tipo ya tiene N eventos: cambiarlo afecta a cómo se nombran» (al guardar, las validaciones de siempre). Errores: «La IA de texto no está disponible ahora», «No se han podido obtener sugerencias. Vuelve a intentarlo» (fallo o tiempo agotado) y «Se ha llegado al máximo de peticiones de IA de hoy». Solo administradores.
- **En bloque** (`python manage.py event_types_ai`, en el worker): `--english [--dry-run]` pide y rellena el nombre en inglés de los tipos activos que no lo tienen (con `--dry-run` solo lista lo que pondría); `--report` pide las tres sugerencias de todos los tipos activos y las lista junto a lo actual, con las diferencias marcadas, sin cambiar nada. Cada tipo es una petición; al llegar al máximo diario se para y dice cuántos quedan.
- **Tipos nuevos sin inglés**: cuando un tipo pasa de provisional a definitivo (votación o aceptación en Administración) o se crea a mano sin nombre en inglés, el worker lo pide en segundo plano y aplica solo `name_en`, y solo si sigue vacío. Queda en la auditoría como `event_type.name_en_ai`.

## Acceso

Dentro de **Galería**, con un selector **«Fotos | Eventos»** arriba (como «Personas | Mascotas» en Personas). La navegación conserva sus cinco destinos ([diseño responsive](ui.md)): en «Eventos» y en las páginas de un evento y de un tipo queda marcado el destino Galería. La flecha «Volver» de esas páginas lleva a «Eventos» (la de un evento abierto desde el [recuerdo del día](home.md), a Inicio).

## Pantalla `/events/`

- **Buscador** laxo (sin acentos ni mayúsculas) por descripción y por nombre del tipo, también en inglés.
- **Tipos de evento**: tarjetas con portada, nombre, nº de fotos, años y la marca «Con vídeo» si tienen algún vídeo temático o combinado terminado. Llevan a la página del tipo (`/events/types/<id>/`). En móvil forman una tira con desplazamiento horizontal propio.
- **Eventos**: chips para filtrar por tipo («Todos», «Boda», «Navidad»…) y tarjetas con portada, descripción (como la escriben la mayoría de sus fotos), tipo, años, nº de fotos y la marca «Con vídeo» si tienen algún vídeo de evento terminado. Llevan a la página del evento (`/events/<tipo>/?d=<descripción>`).
- **Portada**: la foto más nítida (la primera si aún no se ha calculado la nitidez).
- **Orden**: los eventos más recientes primero (año más reciente de sus fotos), después por nombre; los que no tienen fecha, al final. Los tipos, de más a menos fotos. Paginación de 60 eventos.
- Mensajes vacíos: sin eventos todavía (explica cuándo aparece uno) y sin resultados de la búsqueda.
- Responsive: dos columnas de tarjetas en móvil (el nombre del evento ocupa hasta dos líneas) y rejilla de columnas de al menos 14 rem desde 600 px.

## Renombrar un evento

Solo **administradores**. En la página del evento, junto a sus datos, el botón **«Cambiar nombre»** abre una hoja (inferior en móvil, ventana centrada en escritorio, como las demás hojas) con el nombre (la descripción) y el tipo de evento, ya rellenos.

- Al guardar, ese evento de cada foto visible recibe el nuevo tipo y descripción (los demás eventos de la foto no cambian) con una propuesta de cambio decidida por el administrador en cada foto ([votación](voting.md)), aceptada al momento. Si una foto no admite el nombre nuevo (ya tiene otro evento de ese tipo sin protagonistas), se salta y se avisa de cuántas.
- Los vídeos del evento pasan al nombre nuevo (tipo y descripción de la tarea), para seguir apareciendo en su página y para que la generación automática no lo trate como un evento nuevo. El vídeo ya generado conserva el título con el que se hizo.
- Si ya existe un evento con el nombre nuevo, los dos se unen y se avisa («ahora son uno solo, con N fotos»). Una foto que ya tenía los dos se queda con el de destino (y sus protagonistas).
- Se registra en la auditoría como «Evento renombrado» (`event.rename`), con el nombre anterior, el nuevo, el nº de fotos y de vídeos.
- Al terminar, se vuelve a la página del evento con su nombre nuevo. Un nombre vacío no se acepta.
