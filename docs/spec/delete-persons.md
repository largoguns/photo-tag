# Eliminar personas

> Especificación de funcionalidad. Completa [personas](people.md) y la [fusión de personas](administration.md): permite **eliminar** una persona dada de alta por error o que no aporta nada (el vecino que salió en un cumpleaños y nunca más), con papelera de 30 días, y una pantalla para **limpiar** las que sobran.

## Objetivo

Con el tiempo se acumulan personas que estorban:

- **Creadas por error**: un nombre mal escrito, una cara que no era una cara, un «Señor del fondo».
- **Sin interés**: gente que sale de casualidad en una o dos fotos y que nadie va a catalogar (vecinos, camareros, desconocidos).
- **Duplicadas**: para esas ya existe **fusionar**, y la pantalla de eliminar lo sugiere.

Eliminar una persona la quita de todas partes: listas, buscador, árbol, juegos, sugerencias, cumpleaños y vídeos. Sus caras se quedan en las fotos, sin nombre, y se pueden marcar para que **no vuelvan a salir** como «¿Sabes quién es?».

## Principios

- **Solo administradores.**
- **Antes de eliminar, se ve el impacto**: cuántas caras, relaciones, eventos, anécdotas, historias y vídeos tocan.
- **Bloqueos** para no romper nada importante: no se elimina a quien es la persona de un usuario («Soy yo»), ni a quien es la única protagonista de una anécdota, ni a la única persona semilla de una web para la familia, hasta resolverlo.
- **Se puede deshacer durante 30 días** desde la papelera. Después se borra del todo.
- **Los puntos ya ganados no se tocan**: quien identificó sus caras o votó sus propuestas conserva sus puntos.
- Todo queda en la auditoría.

## Dónde

- **Ficha de la persona** → «Más opciones», al final → **«Eliminar persona»** (solo administradores).
- **Administración → Catálogo → «Limpiar personas»** (`/admin/people/cleanup/`), con tres pestañas: **Candidatas** (ver abajo, eliminación de una en una o en lote), **Provisionales** y **Papelera**.

## Qué pasa al eliminar

| Qué | Qué se hace |
|---|---|
| **Caras** asignadas a la persona | Quedan **sin persona**. Opción en la confirmación (por defecto activada): **«No volver a sugerir estas caras»**, que las marca como **descartadas** (ver abajo). |
| **Propuestas abiertas** sobre la persona (nombre de una cara, fechas de vida, relaciones, honorífico…) | Se **anulan** (nuevo estado `cancelled`, «Anulada»). Sus votos se conservan como historia; quien las propuso recibe un aviso en su resumen de propuestas resueltas, sin nombres, como todo el resumen («N propuestas tuyas anuladas: se eliminó la persona»). |
| **Propuestas ya resueltas** | Se conservan con la persona a `NULL` (ya ocurre: `SET_NULL`) y el nombre guardado en la auditoría. |
| **Relaciones** (árbol genealógico) | Se borran. Si tenía alguna, la confirmación lo destaca: probablemente no es alguien prescindible. |
| **Protagonista de eventos** | Se quita de los eventos; el evento sigue. |
| **Anécdotas** | Se quita de sus protagonistas. **Bloquea** si es la única protagonista de alguna (se listan: hay que cambiar los protagonistas o borrar la anécdota antes). |
| **Historias de voz** | Se quita de las personas mencionadas y de «contada por» (ya `SET_NULL`). |
| **Vídeos de la persona** (cumpleaños, recuerdos) | Se borran sus registros y sus ficheros pasan a la cola de limpieza (`FileCleanup`). |
| **Apodos, honorífico, fechas de vida, vetos** | Se borran con ella. |
| **Personas fusionadas en ella** | Se eliminan con ella (son su historia). |
| **Usuario vinculado** («Soy yo») | **Bloquea**: «Es la persona de Laura. Desvincúlala primero desde Usuarios». |
| **Webs para la familia** | Se quita de las semillas; **bloquea** si es la única semilla de alguna web. Las exclusiones de persona que la nombren se borran. |
| **Precálculos** (recuerdo del día, grupos de caras sin nombre, ranking) | Se recalculan en la siguiente pasada nocturna; el recuerdo del día de hoy no muestra su nombre. |

## Caras descartadas

Nuevo campo en `Face`: **`ignored`** (booleano, con quién y cuándo).

- Una cara descartada **no aparece** en «¿Sabes quién es?», en los grupos de caras sin nombre ([nuevo Inicio](home.md)), en la cola de caras por identificar ni en los juegos.
- **Cuenta como resuelta** en el progreso del catálogo («Entre todos»): no tiene sentido que el vecino deje el porcentaje al 99 %.
- En la vista de foto, al pulsar «Mostrar caras», se ve con borde discontinuo y el texto **«Sin identificar»**; un colaborador puede **«Ponerle nombre»** igualmente (propuesta normal), y si se acepta deja de estar descartada.
- Los administradores pueden **descartar** cualquier cara sin nombre desde la vista de foto («No sugerir esta cara») y **volver a activarla**. En la edición, una cara descartada no se dibuja ni sale en los paneles: se recupera desde Actividad → **«Caras quitadas»**.
- **«Limpiar caras»** ([pantallas](screens.md), vista de foto) usa este mismo campo para quitar de golpe todas las caras sin nombre de una foto menos las que se elijan: no hay datos nuevos.
- Las caras descartadas siguen teniendo su embedding: si alguien identifica a esa persona en otra foto, la sugerencia de parecido puede proponerla (no se borra información).

## Confirmación

Hoja **«Eliminar a <nombre>»**:

1. Resumen del impacto, con números: «Sale en 2 fotos · 0 relaciones · 1 evento · 0 anécdotas · 3 propuestas abiertas (se anularán)». Los conceptos con 0 no se muestran.
2. Si hay **bloqueos**, se listan con su enlace y el botón de eliminar queda desactivado.
3. Si hay una persona con nombre parecido (búsqueda laxa, la misma de fusionar): «¿Es la misma que **Carmen López**? → **Fusionar**».
4. Casilla **«No volver a sugerir sus caras»** (activada).
5. Botón **«Eliminar»** (rojo) con el texto «Podrás recuperarla durante 30 días desde la papelera».

## Papelera y deshacer

- Al eliminar se guarda una **instantánea** (`DeletedPerson`): nombre, honorífico, apodos, fechas de vida, avatar, ids de sus caras, relaciones (con las otras personas y su tipo), eventos en los que era protagonista, anécdotas, historias, webs, si sus caras se descartaron, quién la eliminó y cuándo. La persona y sus relaciones se borran de verdad; las caras quedan sin persona.
- **Papelera** (pestaña de «Limpiar personas»): lista de eliminadas con fecha, quién y el resumen; **«Recuperar»** vuelve a crear la persona con su id nuevo y vuelve a enlazar lo que **siga existiendo** (caras que sigan sin persona; relaciones con personas que existan; eventos, anécdotas, historias y webs que existan), y quita el descarte de sus caras. Lo que ya no se pueda enlazar (por ejemplo, una cara que entretanto se asignó a otra persona) se informa en un resumen.
- Las propuestas anuladas **no** se reabren (se informa: «Las propuestas anuladas no se recuperan»).
- Los vídeos borrados no se recuperan (se regeneran solos cuando toque).
- Pasados **30 días** (`DELETED_PERSON_KEEP_DAYS`), una tarea nocturna borra la instantánea.

## Limpiar personas

**Administración → Catálogo → «Limpiar personas»**: candidatas a eliminar, de más a menos prescindible:

- con **1 o 2 fotos** (activas), **sin relaciones**, **sin usuario vinculado**, sin fechas de vida, sin anécdotas ni historias;
- ordenadas por número de fotos y antigüedad;
- cada fila: avatar, nombre, número de fotos (con miniaturas al pulsar), fecha de alta y quién la dio de alta.

Acciones:

- **Eliminar** (con la misma confirmación).
- **Mantener**: la quita de la lista de candidatas para siempre (campo `Person.keep`, con quién y cuándo).
- **Selección múltiple → «Eliminar N personas»**, con una confirmación que suma el impacto de todas, la casilla de descartar caras y la lista de las que se saltan por bloqueos.

La pestaña **Provisionales** lista las **personas provisionales sin votar desde hace más de 90 días**, que a menudo son altas erróneas.

## Datos

- `Face.ignored` (bool), `Face.ignored_by` (usuario), `Face.ignored_at`.
- `Proposal.Status.CANCELLED` («Anulada»).
- `Person.keep` (bool), `Person.keep_by`, `Person.keep_at`.
- `DeletedPerson`: `name`, `snapshot` (JSON), `deleted_by`, `deleted_at`, `restored_at`, `restored_person` (FK nula).
- Auditoría: `person.delete` (con el resumen del impacto), `person.restore`, `person.keep`, `face.ignore`, `face.unignore`.

## Tests

- Eliminar una persona con caras, propuesta abierta, evento, apodo, historia y vídeo: caras sin persona (y descartadas si se marcó), propuesta anulada con aviso a su autor, evento sin ella, apodo borrado, historia sin ella, vídeo y fichero a la cola de limpieza, auditoría con el resumen.
- Bloqueos: usuario vinculado, única protagonista de una anécdota, única semilla de una web; el botón queda desactivado y la vista rechaza el `POST`.
- Relaciones: se borran al eliminar y vuelven al recuperar si la otra persona existe.
- Recuperar: recrea la persona y vuelve a enlazar lo que sigue existiendo; informa de lo que no; las caras pierden el descarte.
- La instantánea se borra a los 30 días.
- Caras descartadas: fuera de «¿Sabes quién es?», de los grupos sin nombre y de los juegos; cuentan como resueltas en el progreso; ponerles nombre con una propuesta aceptada les quita el descarte.
- «Limpiar personas» lista solo las candidatas según los criterios y no muestra las marcadas «Mantener».
- Lote: suma el impacto, se salta las bloqueadas y las informa.
- Puntos: eliminar no cambia los puntos de nadie.
- Solo administradores ven y usan todo lo anterior.
- Revisión visual de la hoja de confirmación, la papelera y «Limpiar personas» en 390 px y 1440 px.

## Criterios de aceptación

1. Un administrador elimina al vecino que salió en una foto: desaparece de todo PhotoTag y su cara deja de salir en «¿Sabes quién es?».
2. Antes de eliminar ve exactamente qué se va a tocar, y no puede eliminar a quien es la persona de un usuario.
3. Si se equivoca, la recupera desde la papelera con sus caras y relaciones.
4. En «Limpiar personas» encuentra de un vistazo las personas con una o dos fotos y sin relaciones, y las elimina en lote.

## Fuera de alcance

- Que los colaboradores propongan eliminar personas con votación (se puede añadir después).
- Borrar fotos al eliminar una persona.

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `people.md`: eliminar, papelera y caras descartadas.
- `administration.md`: «Limpiar personas» (con su papelera) en el bloque Catálogo.
- `home.md` y `gamification.md`: las caras descartadas no se sugieren y cuentan como resueltas.
- `family-sites.md`: el bloqueo por semilla única.
