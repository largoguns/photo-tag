# Modelo de datos

| Entidad | Campos principales |
|---|---|
| `Scan` | hash, fichero, fecha de procesado, needs_review, reviewed, subido_por (nullable), ancho y alto del original, reprocesado pedido |
| `FileCleanup` | tipo (`photo`, `preview`, `original`, `video`, `story`, `now`), nombre o ruta, fecha. Tareas de ficheros pendientes tras un borrado |
| `Upload` | usuario, nombre original, nombre guardado, tipo (`scan`/`single`), sha256, tamaño, estado (`pending`, `processed`, `duplicate`, `failed`), scan (nullable) |
| `Photo` | scan, fichero, índice, ancho, alto, ángulo, estado (`pending` «Por catalogar», `cataloged` «Catalogada»; el antiguo `in_progress` se fundió en `pending`, migración 0065), último cambio de catalogación, giro aplicado, giro pendiente, rectángulo de recorte, cuadrilátero de perspectiva (nullable), recorte pendiente (nullable), recorte manual, versión de imagen, versión que se ve (`display_kind`, `display_variant`, `display_stamp`, [display.md](display.md)), phash, posible_duplicado_de (nullable), ubicación aceptada (nullable), huella de escena y rasgos de la copia (nullable, [huella de escena](scanner.md#huella-de-escena-y-rasgos-de-la-copia)) |
| `Person` | nombre a mostrar, honorífico (opcional), es_mascota ([mascotas](people.md#mascotas)), notas, creada_por, merged_into (nullable), user vinculado (nullable), fechas de nacimiento y fallecimiento con su precisión ([fechas de vida](life-dates.md)) |
| `PersonNickname` | person, texto, texto normalizado, fecha. Único por (person, texto normalizado). Ver [honorífico y apodos](people.md#honorífico-y-apodos) |
| `PersonDetailProposal` | person, campo (`honorific`/`nickname`), acción (`set`/`add`/`remove`), texto, nickname (nullable, para `remove`), autor, fecha, estado (`open`, `accepted`, `rejected`, `superseded`), decidida_en, decidida_por. Ver [honorífico y apodos](people.md#honorífico-y-apodos) |
| `PersonDetailVote` | proposal, usuario, valor (+1 / −1), fecha. Único por (proposal, usuario) |
| `Location` | nombre, nombre normalizado (único), activa, provisional, propuesta_por (nullable), merged_into (nullable), fecha, localidad (texto libre opcional), latitud y longitud (opcionales; las pone un administrador, [mapa](map.md)). Catálogo de lugares en texto («Casa de Los Tarantos») |
| `Face` | photo, x, y, w, h, score, source (`auto`/`manual`), creada_por, person aceptada (nullable), embedding (huella SFace, nullable) |
| `EventType` | nombre, nombre en inglés, activo, orden, provisional, propuesto_por (nullable), protagonistas (0, 1 o 2: eventos de personas, ver [eventos](events.md)). Lista estándar editable por los administradores: Cumpleaños, Boda, Comunión, Bautizo, Navidad, Vacaciones… `provisional` marca los escritos con «Otro…» por la familia, pendientes de revisión del administrador ([pantallas](screens.md)) |
| `Proposal` | photo, face (nullable), kind, valor, autor, fecha, estado (`open`, `accepted`, `rejected`, `superseded`) |
| `Vote` | proposal, usuario, valor (+1 / −1), fecha. Único por (proposal, usuario) |
| `ScoreEvent` | usuario, motivo, puntos, objeto (tipo e id), fecha. Único por (usuario, motivo, objeto) |
| `Achievement` | usuario, código del logro, fecha. Único por (usuario, código) |
| `Relationship` | person_from, person_to, kind, actividad (texto, opcional), propuesta aceptada, fecha. Única por (person_from, person_to, kind). Ver [árbol genealógico](family-tree.md) |
| `RelationshipProposal` | person_from, person_to, kind, actividad, acción (`add`/`remove`), relationship (nullable, para `remove`), autor, fecha, estado (`open`, `accepted`, `rejected`, `superseded`), decidida_en, decidida_por |
| `RelationshipVote` | proposal, usuario, valor (+1 / −1), fecha. Único por (proposal, usuario) |

Coordenadas de las caras en píxeles de la foto recortada (esquina superior izquierda + ancho y alto).

Tipos de propuesta (`kind`):

- `face_identity`: asigna una `Person` (existente o nueva) a una `Face`.
- `event`: tipo de evento + descripción libre opcional («Boda de Luis y Ana»), con una acción: **añadir** un evento, **cambiar** o **quitar** uno de los eventos aceptados de la foto (`event_action`: `add`/`replace`/`remove`, y `target_event` en las dos últimas). Una foto tiene de 0 a `PHOTO_MAX_EVENTS` eventos aceptados (`PhotoEvent`: foto, tipo, descripción, descripción normalizada, propuesta que lo aceptó, fecha de aceptación), ver [varios eventos por foto](multiple-events.md). En los tipos con protagonistas, la descripción se forma con las personas elegidas, que la propuesta guarda en orden; al aceptarse quedan en `PhotoEventPerson` (evento de la foto, persona, posición) ([eventos](events.md)).
- `date`: fecha aproximada con precisión variable (año, década o fecha exacta).
- `location`: ubicación de la foto, una `Location` existente o nueva.
- `add_face`: nueva cara dibujada manualmente (el detector no la encontró).
- `remove_face`: la cara detectada es un falso positivo.
- `person_birth` / `person_death`: fecha de nacimiento o fallecimiento de una persona (`person`), sin foto ([fechas de vida](life-dates.md)).

Al proponer un nombre que no existe, se crea una `Person` provisional; si la propuesta se rechaza y la persona no tiene otras referencias, se elimina.
