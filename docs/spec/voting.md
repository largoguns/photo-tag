# Reglas de votación

- Crear una propuesta cuenta como un voto +1 del autor.
- Una propuesta se **acepta** cuando los votos a favor son ≥ `VOTE_MIN_APPROVALS` (por defecto 2) **y** la proporción a favor es ≥ `VOTE_APPROVAL_RATIO` (por defecto 0.66).
- Se **rechaza** cuando los votos en contra son ≥ `VOTE_MIN_APPROVALS` y superan a los votos a favor.
- Pueden coexistir varias propuestas para el mismo campo (por ejemplo, dos nombres distintos para la misma cara). Al aceptarse una, el resto pasan a `superseded`.
- Un valor aceptado puede reabrirse con una nueva propuesta; el anterior sigue vigente hasta que la nueva se acepte.
- Un administrador puede aceptar o rechazar directamente cualquier propuesta (queda registrado).
- Los umbrales son configurables desde la administración.
- **Tipos de evento estándar**: el tipo de evento se elige de una lista estándar (vacaciones, Navidad, cumpleaños, bautizo, comunión…). Si no está, se elige **«Otro…»** y se escribe («Graduación»). Si el texto coincide con un tipo existente (sin distinguir tildes ni mayúsculas, en los dos idiomas) se usa ese; si no, se crea un tipo **provisional** y la propuesta queda **«En revisión»**. Los lugares van en Ubicación. En los tipos **de personas** (cumpleaños, bautizo, comunión, boda) no se escribe la descripción: se eligen sus protagonistas y la descripción se forma con ellos ([eventos de personas](events.md)).
- **Revisión del administrador** (Administración → Tipos de evento y Ubicaciones, sección «Pendientes de revisión»; la portada de Administración muestra cuántos hay): los eventos escritos con «Otro…» y los lugares nuevos **no se votan**; solo los decide un administrador. Mientras tanto la propuesta se ve en la foto con la insignia «En revisión» y sin botones de voto, no cuenta como «pendiente de mi voto» y la entrada no se ofrece al proponer. Por cada entrada, el administrador puede:
  - **aceptarla** tal cual o **con un texto más adecuado**: se renombra y, si el texto coincide con una entrada existente, se fusiona con ella (fotos y propuestas pasan a la existente). Sus propuestas abiertas se aceptan;
  - **rechazarla**: sus propuestas se rechazan, las fotos que la tuvieran la pierden y la entrada se borra;
  - en eventos, **«Es un lugar»**: pasa a ser una ubicación aceptada; sus fotos la toman si no tenían otra y sus propuestas pasan a ser de ubicación, aceptadas.
  Todo queda en la auditoría. Lo que escribe un administrador se acepta al momento y entra directamente en la lista. Al estrenar la revisión, los tipos que la familia había añadido antes quedan pendientes de revisión (sus fotos los conservan hasta que se decida) y «Otro» deja de ofrecerse.
- **Los administradores no proponen**: lo que guarda un administrador o el superadmin en una foto (nombre de una cara, evento, fecha, ubicación, cara dibujada o «no es una cara») se acepta al momento, como propuesta decidida por él; los botones dicen «Guardar».
- En la vista de foto, los paneles de Evento, Fecha y Ubicación empiezan **plegados**; el que se acaba de usar queda abierto para ver su resultado o su error.
- **Ubicaciones nuevas**: si el texto coincide con una `Location` existente (sin distinguir tildes ni mayúsculas), se usa esa y la propuesta se vota; si no, se crea una **provisional** con el texto recortado y las mayúsculas tal como se escribieron, y va a la revisión del administrador, igual que los eventos nuevos. Al proponer se puede añadir una **localidad** opcional («Sevilla»): se guarda en la ubicación nueva, o en una existente que no la tuviera, y el administrador la revisa al aceptarla ([mapa](map.md)).
- Una foto pasa a `cataloged` cuando todas sus caras tienen persona aceptada y tiene evento aceptado. La fecha y la ubicación no son obligatorias.
