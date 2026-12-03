# Varios eventos por foto

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).

## Objetivo

Una foto puede pertenecer a varios eventos a la vez: un cumpleaños celebrado durante unas vacaciones es **Vacaciones** («Vacaciones en Benidorm») y **Cumpleaños** («Cumpleaños de Ana»).

Una foto puede tener **varios eventos aceptados**, cada uno con su tipo, su descripción y, en los eventos de personas, sus protagonistas ([eventos](events.md)), con el mismo mecanismo de propuesta y votación ([votación](voting.md)).

## Reglas

- Una foto tiene **de 0 a `PHOTO_MAX_EVENTS`** eventos aceptados (por defecto 3).
- **Un evento de cada tipo**, salvo en los tipos con protagonistas: una foto puede ser a la vez «Cumpleaños de Ana» y «Cumpleaños de Luis» (una fiesta conjunta), pero no dos «Vacaciones» distintas. En los tipos con protagonistas, dos eventos de la foto no pueden tener los mismos protagonistas.
- Un evento se identifica por tipo + descripción, sin distinguir mayúsculas ni espacios en los extremos. No puede repetirse en la misma foto.
- Una foto pasa a `cataloged` cuando todas sus caras tienen persona aceptada y tiene **al menos un evento** aceptado. La fecha y la ubicación siguen siendo opcionales.
- Los eventos de una foto se muestran ordenados por el orden del tipo (`EventType.order`) y, a igualdad, por fecha de aceptación.

## Modelo de datos

- **`PhotoEvent`**: foto, tipo de evento (`PROTECT`), descripción, descripción normalizada (sin espacios en los extremos y en minúsculas; es la clave de igualdad), propuesta que lo aceptó (nullable), fecha de aceptación. Único por (foto, tipo, descripción normalizada).
- **`PhotoEventPerson`**: cuelga de `PhotoEvent` (`photo_event`, persona, posición). Único por (`photo_event`, posición).
- **`Proposal`** de tipo `event` añade:
  - `event_action`: `add` (añadir un evento), `replace` (cambiar un evento aceptado por otro) o `remove` (quitar un evento aceptado). Por defecto `add`.
  - `target_event`: el `PhotoEvent` al que se refieren `replace` y `remove` (nullable, `SET_NULL`).
  - En `remove`, el tipo, la descripción y los protagonistas de la propuesta son los del evento que se quita, para que se siga leyendo bien aunque el evento desaparezca.
- `Photo` ya no tiene `event_type` ni `event_description`. El manager de `Photo` ofrece filtros: con un evento (tipo + descripción), con un tipo de evento y con todos los tipos de una lista.

### Migración de datos

1. Por cada foto con evento aceptado se crea su `PhotoEvent` con el tipo y la descripción, enlazado a la última propuesta de evento aceptada de la foto con ese mismo valor, si existe.
2. Sus `PhotoEventPerson` pasan al `PhotoEvent` nuevo.
3. Las propuestas de evento **abiertas**: si la foto ya tiene evento, pasan a `replace` con ese evento como objetivo (es lo que significaban hasta ahora); si no, a `add`.
4. Las propuestas cerradas quedan como `add`, sin objetivo.
5. Se eliminan los campos antiguos de `Photo`.

La migración es reversible solo mientras cada foto tenga un único evento.

## Propuesta y votación

Mismas reglas que siempre ([votación](voting.md)): crear la propuesta cuenta como voto +1 del autor, se aplican `VOTE_MIN_APPROVALS` y `VOTE_APPROVAL_RATIO`, los tipos escritos con «Otro…» van a la revisión del administrador y lo que guarda un administrador se acepta al momento.

**Qué compite con qué** (al aceptarse una, las demás pasan a `superseded`):

- Las `replace` y `remove` con el **mismo evento objetivo** compiten entre sí.
- Las `add` de un **tipo sin protagonistas** compiten con las demás `add` abiertas de ese tipo en la misma foto.
- Las `add` de tipos con protagonistas no compiten entre sí: se votan por separado.

**Al crear la propuesta:**

- Una `add` de un tipo sin protagonistas que la foto **ya tiene** se convierte en `replace` de ese evento; el formulario lo avisa al elegir el tipo («Cambiará el evento «Vacaciones en Benidorm»»).
- Una `add` de un evento que la foto ya tiene (mismo tipo y descripción) con **otros protagonistas** se convierte en `replace` de ese evento: así se enlazan sus personas a un evento antiguo escrito a mano. Con los mismos protagonistas, no se puede: «Ese evento ya está aceptado.».
- No se puede añadir uno igual a una propuesta abierta: se vota la existente.
- No se puede añadir si la foto ya tiene `PHOTO_MAX_EVENTS` eventos aceptados: el mensaje propone cambiar o quitar uno.
- En un tipo con protagonistas, no se puede añadir un evento con los mismos protagonistas que otro que la foto ya tiene de ese tipo.
- Un `replace` no puede dejar el evento igual que estaba ni chocar con otro evento de la foto (el mismo evento, u otro del mismo tipo sin protagonistas).

**Al aceptarse:**

- `add`: se crea el `PhotoEvent`, con sus protagonistas.
- `replace`: el evento objetivo pasa a tener el valor nuevo; la propuesta que lo había creado pasa a `superseded`.
- `remove`: el evento objetivo se borra y la propuesta que lo creó pasa a `superseded`.
- Las propuestas abiertas que tenían como objetivo un evento que cambia o desaparece pasan a `superseded`.
- Se limpian los tipos de evento y las personas provisionales que se quedan sin referencias.
- La foto se marca para volver a exportarse y se recalcula su estado (quitar el único evento la devuelve a «En curso»).

**Concurrencia:** aceptar bloquea la foto y vuelve a comprobar las reglas. Si dejaron de cumplirse (otra propuesta llenó el último hueco, añadió ese tipo o su evento ya no está), la propuesta pasa a `superseded` en lugar de aceptarse.

## Interfaz

### Vista de foto: panel «Evento»

Se llama **«Eventos»** cuando hay más de uno.

- **Eventos aceptados**: uno por fila, con su tipo y descripción, un enlace a su página y otro a la de su tipo. Cada fila tiene **«Cambiar»** y **«Quitar»**:
  - «Cambiar» abre el formulario de evento de siempre, ya rellenado, y crea una propuesta `replace`.
  - «Quitar» pide confirmación y crea una propuesta `remove`.
  - Las propuestas abiertas sobre ese evento se muestran debajo de él, con 👍 / 👎 («Cambiar el evento por …», «Quitar el evento …»).
- **«Añadir evento»**: botón bajo la lista, que abre el formulario de siempre (tipo, «Otro…», descripción o protagonistas) y crea una propuesta `add`. Las propuestas `add` abiertas se muestran con sus votos. Con el máximo de eventos, en su lugar se explica que hay que cambiar o quitar uno.
- Sin eventos aceptados, el panel se ve como siempre: las propuestas abiertas, las sugerencias y el formulario.
- Los administradores ven los mismos controles, con «Guardar» en lugar de «Proponer».
- Las [sugerencias por parecido](photo-suggestions.md) siguen apareciendo mientras la foto tenga hueco.
- Los formularios de «Cambiar» y «Añadir evento» se abren en una **hoja** (inferior en móvil, ventana centrada en escritorio, como las demás hojas) y la confirmación de «Quitar» es el diálogo de siempre. Cumple [diseño responsive](ui.md).

### Modo vista (foto completa)

La ficha de solo lectura muestra todos los eventos, uno por línea, cada uno enlazado a su página.

### Galería

- El chip **Evento** permite elegir **varios tipos de evento** a la vez, como el de personas: muestra las fotos que tienen **todos** los elegidos («Vacaciones +1»). La URL repite el parámetro (`?event=3&event=7`) y se puede compartir.
- Con un solo tipo, aparecen todas las fotos que lo tengan, junto a otros eventos o no.

### Pantalla «Eventos» y páginas de evento y de tipo

- Una foto con dos eventos cuenta en los dos: en sus tarjetas, en sus números de fotos y en sus años. En la tarjeta de un tipo, una foto con dos eventos de ese tipo cuenta una vez.
- La portada de cada evento puede repetirse entre eventos distintos.
- **Renombrar un evento** ([eventos](events.md)) cambia solo ese evento de cada foto. Si una foto ya tenía el evento de destino, los dos se unen en uno (se conservan los protagonistas del destino). Si no admite el nombre nuevo (ya tiene otro evento de ese tipo sin protagonistas), se salta y se avisa.

## Etiquetar en lote

La sección Evento **añade** el evento a las fotos seleccionadas. Por cada foto:

- si ya lo tiene, se salta («ya lo tenían»);
- si tiene otro evento del mismo tipo (sin protagonistas), se salta salvo que se marque «Cambiarlo también en las que ya tienen uno», en cuyo caso se sustituye;
- si ya tiene el máximo de eventos, se salta («sin hueco»).

El resumen al volver lo cuenta por separado («Evento: añadido en 8, 3 ya lo tenían, 1 tenía otro de ese tipo, 2 sin hueco»). Cada foto recibe una propuesta decidida por el administrador.

## Impacto en el resto de la aplicación

| Área | Cambio |
|---|---|
| [Votación](voting.md) | Reglas de este documento; `cataloged` con al menos un evento |
| [Sugerencias por parecido](photo-suggestions.md) | Se sugieren eventos mientras la foto tenga hueco, también si ya tiene alguno; nunca los que ya tiene ni tipos sin protagonistas que ya tiene. Una foto de referencia aporta todos sus eventos |
| [Exportación](exporter.md) | Todas las etiquetas `Eventos/<tipo>` y sus descripciones en `dc:subject` y `digiKam:TagsList`. `dc:Description` une las descripciones con « · ». Añadir, cambiar o quitar un evento cuenta como cambio de catalogación |
| [Vídeos](videos.md) | Las fuentes evento, temática y combinada seleccionan por `PhotoEvent`: una foto entra en los vídeos de cada uno de sus eventos y tipos. La huella de desactualización sale de las fotos elegidas. En los rótulos por año, el evento del tipo del vídeo o, si no hay, el primero |
| [Gamificación](gamification.md) | Añadir o cambiar un evento aceptado: 10 puntos. Quitar uno: 5. Si el evento creado por una propuesta se cambia o se quita después, sus puntos se retiran (la propuesta pasa a `superseded`). `rebuild_scores` lo incluye |
| [Auditoría](administration.md) | Las propuestas de evento registran la acción y el evento objetivo |
| [Eventos de personas](events.md) | «Sus eventos» de la ficha y los protagonistas leen de `PhotoEvent`. Renombrar o fusionar personas reescribe sus `PhotoEvent` |
| Tipos de evento | Fusionar un tipo mueve sus `PhotoEvent` (si una foto ya tenía ese evento en el destino, queda uno). «Es un lugar» y rechazar un tipo quitan sus `PhotoEvent` con sus protagonistas |
| Borrado de fotos | Los `PhotoEvent` se borran en cascada; se limpian tipos y personas provisionales sin referencias |

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `PHOTO_MAX_EVENTS` | `3` | Eventos aceptados como máximo por foto (`web` y `worker`) |

## Implementación

- La lógica de los eventos de la foto va en `catalog/services/photo_events.py` (reglas al proponer y al aceptar, aplicar `add`/`replace`/`remove`, competencia). `voting.py` la llama al crear y aceptar propuestas de evento, y `batch_tagging.py` y `events.py` pasan por propuestas.
- Sin dependencias nuevas.

## Criterios de aceptación

1. A una foto con «Vacaciones en Benidorm» aceptado se le puede añadir «Cumpleaños de Ana», y tras la votación tiene los dos.
2. Proponer otras «Vacaciones» en esa foto se presenta como cambio del evento de vacaciones, no como un tercer evento.
3. Una foto puede tener a la vez «Cumpleaños de Ana» y «Cumpleaños de Luis».
4. Quitar un evento pasa por votación; quitar el último devuelve la foto a «En curso».
5. Con el chip Evento en «Vacaciones» y «Cumpleaños», la galería muestra solo las fotos que tienen los dos.
6. La foto aparece en la página de cada uno de sus eventos, en sus vídeos y, exportada, en Immich con las etiquetas de ambos.
7. Las fotos y propuestas existentes siguen funcionando tras la migración, sin perder eventos, protagonistas ni votos.
8. El panel de eventos es cómodo en móvil (390 px) y en escritorio (1440 px).

## Fuera de alcance

- Quitar un evento a varias fotos a la vez en el etiquetado en lote.
- Elegir un evento «principal» de la foto.
- Varios eventos del mismo tipo sin protagonistas en una misma foto.
