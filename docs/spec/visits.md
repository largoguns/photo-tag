# Visitas: entrevistas guiadas con el móvil

Ir a ver a alguien de la familia, enseñarle fotos en el móvil y grabar lo que cuenta. La app sabe qué foto estaba en pantalla, así que corta el audio por foto, lo transcribe en el NAS y lo convierte en historias de voz «contada por …» ([voice-stories.md](voice-stories.md)) y en propuestas normales ([voting.md](voting.md)).

Está pensado para un solo móvil, con mala conexión o ninguna, y para alguien que ve mal: se puede ampliar cada cara. No hay vídeo, ni sesiones en directo entre dos aparatos, ni enlaces para invitados.

Código: `catalog/services/visits.py` (preparar, permisos, subida), `visit_processing.py` y `visit_extraction.py` (worker), `name_mask.py` (nombres), `visit_review.py` (revisión), `visit_storage.py` (ficheros), `catalog/visit_views.py`, `static/js/visit.js` y `templates/pwa/sw.js`.

## 1. Modelo

- **Visit**: `interviewee` (persona; queda vacío si se borra), `created_by`, `status` (`draft`, `ready`, `recording`, `uploaded`, `processing`, `review`, `done`, `failed`), `started_at`, `ended_at`, `audio_key` (`visits/<uuid>.m4a`, en el archivo), `duration_seconds`, `error`. Además: `priorities`, `upload_info` (sesión del móvil, trozos y tomas), `retry_at` y `attempts` (esperas del worker) y `notified_at`.
- **VisitPhoto**: `visit`, `photo`, `order`, `questions`, `gaps` (lo que le faltaba), `segments` (`[[inicio, fin], …]` en segundos grabados), `transcript`, `speech_seconds`, `story`, `save_story`, `extraction` (`pending`, `done`, `off`, `blocked`, `failed`), `shown_kind` (la versión que se veía al terminar con la foto) y `mask_map`.
- **VisitMark**: `visit`, `at_seconds`, `photo`, `face`, `kind`, `shown_kind`: «Momento importante», una cara ampliada o un cambio de versión.
- **VisitSuggestion**: `visit_photo`, `kind` (`face_name`, `relationship`, `date`, `place`, `event`, `new_person`), `payload`, `quote`, `status` (`pending`, `accepted`, `rejected`, `sent`), `proposal` y `error` (por qué no se pudo enviar).
- **PhotoStory** tiene el estado `draft`: un corte de una visita sin aceptar. No sale en ninguna lista, ni para su autor; solo en la revisión.

El audio se guarda a propósito: es el sentido de la funcionalidad.

## 2. Preparar (`visits/new/`)

1. «Visitar a»: personas vivas con sitio en el árbol, primero las más visitadas y luego las mayores.
2. «Priorizar»: «Caras sin nombre», «Sin fecha», «De joven» (menos de 30 años, por [life-dates.md](life-dates.md)) y «Sin anécdotas».
3. `suggest_photos(person, priorities, n=8)`: fotos donde sale, o donde salen sus padres, hermanos o pareja si ya había nacido. Puntúan lo que falta en la foto (más si está priorizado) y cuánto puede aportar (sale en ella, o es de su juventud). No se repite una foto ya comentada en otra visita suya, salvo que le siga faltando lo mismo.
4. Se pueden añadir («Añadir foto»), quitar, ordenar y cambiar sus preguntas.
5. Cada foto lleva 2 o 3 preguntas de plantilla según lo que le falta. No las hace una IA. Hablan de tú y concuerdan con quien responde.
6. «8 fotos · unos 24 minutos» (`VISIT_MINUTES_PER_PHOTO`) y «Llevar al móvil»: la visita queda `ready`. En un ordenador se ve un QR (hecho en el NAS con OpenCV); en el móvil se sigue directamente.

Hay un solo borrador por usuario: empezar otro lo sustituye.

## 3. Antes de salir (`visits/<id>/`)

Tres comprobaciones: «Fotos descargadas en el móvil», «Funciona sin conexión» y «Micrófono permitido». El service worker guarda la página, su CSS y JS, las fotos a 1600 px (todas sus versiones) y las caras en la caché `visit-<id>`. Esa caché se borra al terminar la subida o al cerrar sesión. Sin conexión, la página «Sin conexión» ofrece abrir las visitas guardadas.

Siempre aparece «Avisa a {nombre} de que vas a grabar».

## 4. La visita (móvil, pantalla completa)

- La foto entera sobre negro. Arriba a la izquierda, un punto rojo, «1 de 8» y el tiempo; al tocarlo, el menú con «Pausar la grabación» y «Terminar» (con confirmación).
- Abajo, la foto entera y un círculo por cara (con borde si se conoce, discontinuo si no). Tocar una cara la acerca (hasta 3×, 0,4 s; sin animación con movimiento reducido) y deja una marca con esa cara. Pellizcar, doble toque y arrastrar también funcionan, siempre dentro de la foto.
- Deslizar, o tocar el 22 % de cada lado, cambia de foto: cierra un segmento y abre otro.
- «?» a la derecha: «Si te quedas en blanco», con las preguntas de la foto.
- Mantener pulsado 600 ms: «Marcado».
- Si la foto tiene más de una versión, una pastilla dice cuál se ve; tocarla pasa a la siguiente sin perder el zoom y deja una marca ([display.md](display.md)).

**Grabación.** `MediaRecorder` en Opus (AAC en iPhone), mono, `VISIT_AUDIO_BITRATE`, en trozos de 10 s que van a IndexedDB (`visit-<id>-audio`) según llegan, con los segmentos y las marcas. La pantalla no se apaga (Wake Lock). Salir de la app, una llamada o una pausa cierran una **toma**; al volver empieza otra y un aviso lo dice. El reloj solo cuenta lo grabado. Si la app se cierra a mitad, la página ofrece seguir o «Terminar y subir».

## 5. Subida

- `POST visits/<id>/audio/<n>/?take=&session=` por trozo. Repetir uno no lo duplica.
- `POST visits/<id>/finish/` con los segmentos, las marcas y las tomas. Si falta algún trozo responde 409 y dice cuáles.
- `GET visits/<id>/state/`: qué trozos hay y un token CSRF válido, porque la página pudo quedarse días en el móvil.
- `session` identifica una grabación de un móvil: la de otro móvil se rechaza (423) y nunca se mezclan. Su audio se puede guardar como fichero.
- Espera a tener conexión y reintenta. Del móvil no se borra nada hasta que el servidor confirma que lo tiene todo.

El worker une los trozos de cada toma y las tomas entre sí con ffmpeg (AAC mono, `VISIT_STORED_BITRATE`) y pasa los tiempos del móvil a los del fichero real.

## 6. Procesado (worker)

Cada paso guarda lo que hace: una visita que espera sigue donde se quedó.

1. **Cortes.** Los segmentos de cada foto, unidos, son una historia en `draft` contada por la persona visitada.
2. **Transcripción** con el servicio local de voz a texto, en ventanas de 200 s como mucho con 5 s de solape; lo repetido en el solape se quita comparando palabras. Si el servicio está ocupado, se reintenta a los 10 minutos.
3. **Sugerencias**, si hay motor (abajo).
4. `status=review` y aviso a quien la creó, fuera de las horas de silencio: «La visita a Papá está lista para revisar».

Si algo falla, `status=failed` y un administrador puede reintentar. El audio nunca se borra por un fallo.

### Los nombres no salen del NAS

`name_mask.py` cambia cada nombre por una marca antes de enviar nada:

1. **Conocidos**: todos los nombres y motes de todas las personas → `[P<id>]`, los más largos primero, sin importar acentos ni mayúsculas. Quien habla es siempre `[YO]`. Un nombre que tienen varias personas es el de quien sale en la foto o, si no se sabe, desconocido.
2. **Desconocidos**: las personas que encuentra spaCy (`VISIT_NER_MODEL`, en la imagen de Docker) → `[N<k>]`, el mismo para el mismo nombre. «La tía Encarna» → «la tía [N8]».
3. **Red de seguridad**: cualquier otra palabra con mayúscula que no se explique (principio de frase, sitio, evento o palabra corriente) → `[N<k>]`. Es preferible ocultar un sitio a que salga un nombre.
4. No se ocultan sitios, fechas, edades, eventos ni parentescos.
5. La correspondencia se queda en `VisitPhoto.mask_map`: nunca va a un prompt, un log ni un error.
6. **Última comprobación** sobre el mensaje entero: si queda un nombre, no se envía, se anota `event=visit_mask_leak` solo con el id de la visita y la foto queda sin sugerencias.

Sin el reconocedor no se envía nada: la visita falla y se puede reintentar.

### La petición

Va el texto enmascarado y lo que la foto ya tiene (caras por posición, fecha, lugar, eventos), las caras ampliadas, las versiones que se vieron, el año de nacimiento de quien habla y las listas de tipos de evento y parentescos. Vuelve una lista JSON `{kind, payload, quote, confidence}` que se valida; se descarta lo que no cuadra, lo que ya se sabe y lo que use marcas inexistentes. Las marcas se deshacen en el NAS: `[P12]` es esa persona y `[N7]` una sugerencia «persona nueva». Las edades se pasan a años (17 años, nacida en 1952 → 1969). Un evento que ya existe se escribe como ya estaba.

`VISIT_EXTRACTION_ENGINE`: `free` (por defecto, el motor compatible con OpenAI de `TEXT_AI_*`), `gemini` (de pago, con el mismo enmascarado) u `off`. Si el motor está en pausa o ha llegado a su límite, la visita espera a la noche siguiente. **Nunca** se usa otro motor en su lugar.

## 7. Revisión (`visits/<id>/review/`)

Un bloque por foto, que se abre en la versión que se vio en la visita: su corte con el texto (que se puede corregir), «Guardar como anécdota «contada por …»» (sí por defecto con más de `VISIT_STORY_MIN_SECONDS` de habla) y las sugerencias con ✓ y ✕. De un nombre nuevo se dice si es alguien nuevo o una persona que ya existe; si en el álbum hay alguien que se llama así, es obligatorio decirlo.

«Enviar a votación»:

- lo aceptado entra como propuesta con el voto de quien revisa, por los mismos caminos que la página de la foto. Un nombre repetido en varias fotos crea una sola persona;
- los parentescos se guardan directamente, porque no se votan ([family-tree.md](family-tree.md));
- los cortes aceptados se publican;
- lo que no se aceptó queda como descartado y la visita pasa a `done`. Si algo no se pudo enviar, se dice por qué a su lado y la visita sigue en revisión.

## 8. Dónde y quién

- Menú «Visitas» (en «Para ti» y en el menú del avatar): las anteriores y «Nueva visita».
- En la foto: «Contada por Papá · Visita del 23 de diciembre». En la ficha de la persona: «Voces», con todo lo que ha contado.
- Cualquier colaborador prepara y hace visitas a cualquier persona. Editar, revisar, enviar y borrar: quien la creó y los administradores.
- Vetos ([vetoes.md](vetoes.md)): no se proponen ni se ven fotos con una persona vetada, ni las visitas a ella.

## 9. Privacidad

- La grabación se puede pausar en cualquier momento.
- «Borrar la grabación completa» (tras la revisión) deja solo los cortes aceptados. «Borrar la visita» borra la grabación y los cortes sin aceptar; lo ya enviado sigue en el álbum. Ambas borran los ficheros del archivo.
- El audio nunca va a una IA: solo al servicio local de voz a texto. La grabación completa solo la oyen quien la creó y los administradores.

## 10. Ajustes

| Variable | Por defecto | |
|---|---|---|
| `VISIT_DEFAULT_PHOTOS` | 8 | Fotos propuestas |
| `VISIT_MINUTES_PER_PHOTO` | 3 | Para calcular la duración |
| `VISIT_AUDIO_BITRATE` | 32 | kbps en el móvil |
| `VISIT_STORED_BITRATE` | 48 | kbps en el archivo |
| `VISIT_STORY_MIN_SECONDS` | 20 | Habla mínima para guardarla por defecto |
| `VISIT_EXTRACTION_ENGINE` | `free` | `free`, `gemini` u `off` |
| `VISIT_NER_MODEL` | `es_core_news_md` | Reconocedor de nombres |
