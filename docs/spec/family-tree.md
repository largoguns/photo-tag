# Árbol genealógico y relaciones

Las personas del álbum se relacionan entre sí con el mismo mecanismo de propuesta y votación que los nombres. Con esas relaciones se dibujan dos árboles: el **familiar** y el de **relaciones** (todo lo que no es familia).

**Tipos de relación.** Es un catálogo fijo en el código y no se edita desde la administración. Las etiquetas son **neutras**: no hay género en las personas y se usa el genérico.

| Árbol | Tipo (directo ↔ inverso) | Simétrica |
|---|---|---|
| Familiar | Progenitor ↔ Hijo | no |
| Familiar | Abuelo ↔ Nieto | no |
| Familiar | Tío ↔ Sobrino | no |
| Familiar | Suegro ↔ Hijo político | no |
| Familiar | Hermano, Primo, Cuñado | sí |
| Familiar | Pareja, Expareja | sí |
| Relaciones | Padrino ↔ Ahijado | no |
| Relaciones | Dueño ↔ Mascota (solo con mascotas, [mascotas](people.md#mascotas)) | no |
| Relaciones | Amigo, Compadre, Vecino, Compañero de trabajo, Compañero de clase | sí |
| Relaciones | Compañero de actividad (con la actividad como texto libre: «fútbol», «coro») | sí |

**Reciprocidad.** Cada relación se guarda una sola vez, en **forma canónica**:
- Las asimétricas van en sentido descendente: progenitor→hijo, abuelo→nieto, tío→sobrino, suegro→hijo político, padrino→ahijado. Proponer «X es hijo de Y» guarda `parent(Y→X)`.
- Las simétricas van con `person_from.id < person_to.id`.

Desde cada persona se muestra con la etiqueta que le corresponde: si A es progenitor de B, la ficha de B dice «A · Progenitor» y la de A, «B · Hijo». La forma canónica se garantiza con restricciones de base de datos.

**Propuesta y votación** (mismas reglas que la [votación](voting.md)):
- Crear una propuesta cuenta como voto +1 del autor. Se aplican los umbrales `VOTE_MIN_APPROVALS` y `VOTE_APPROVAL_RATIO` y la decisión directa del administrador.
- Por cada par de personas hay como mucho **una relación familiar** aceptada. Las propuestas familiares abiertas para el mismo par compiten entre sí; al aceptarse una, el resto pasan a `superseded`. Una relación familiar aceptada se **reabre** con una propuesta de otro tipo y sigue vigente hasta que esa nueva se acepta. Por ejemplo, Pareja → Expareja.
- Las relaciones sociales se suman: un par puede ser primo, compañero de trabajo y vecino a la vez, con una relación de cada tipo como mucho.
- Una relación aceptada se elimina con una propuesta de **«Quitar relación»**, que también se vota.
- Si la otra persona no existe, se crea como `Person` provisional, igual que al proponer un nombre. Así entran familiares sin fotos, como los bisabuelos. Si la propuesta se rechaza y la persona no tiene otras referencias (caras, propuestas o relaciones), se elimina.

**Validaciones al proponer**, con mensajes comprensibles:
- No se puede relacionar a una persona consigo misma.
- No se puede duplicar una relación aceptada ni una propuesta abierta igual.
- Una persona no puede tener más de dos progenitores aceptados.
- No se pueden crear ciclos de ascendencia (progenitor y abuelo cuentan como ascendencia).
- No se puede contradecir una relación familiar deducida, como proponer «Primo» cuando ya se deduce «Hermano».

**Relaciones deducidas.** Las relaciones primarias son Progenitor/Hijo y Pareja. A partir de ellas, y de los hermanos, primos y tíos explícitos, se deducen sin votación hermanos, abuelos, tíos, sobrinos, primos, suegros y cuñados. Se muestran como «deducida». Si alguien propone una relación que ya se deduce, no se crea y se le avisa. Reglas:
- Hermanos: progenitor común o relación explícita, de forma transitiva entre los explícitos (A hermano de B y B de C ⇒ A de C); los medios hermanos no se encadenan.
- Los hermanos comparten tíos y primos: A hermano de B y A primo de C ⇒ B y C primos; un tío explícito de A lo es también de B.
- Tíos: los hermanos de mis progenitores y los **progenitores de mis primos** (C hijo de D y C primo de A ⇒ D tío de A y de sus hermanos). Primos: los hijos de mis tíos y los hermanos de mis primos. Sobrinos, el inverso de tíos.
- No existen «primo segundo» ni «tío abuelo»: el primo de mi primo no es mi primo (salvo que sea su hermano) y nada se deduce más allá.

Todos los tipos se pueden proponer de forma explícita aunque falte el eslabón intermedio, por ejemplo un suegro sin fotos de la pareja. En el árbol no se unen con ninguna línea: mientras falte el eslabón, la persona aparece en su fila, junto a las demás, con su parentesco respecto a la persona central bajo el nombre («primo»). Cuando el eslabón se añade, cuelga de él y la etiqueta desaparece. Con esa persona entran también sus **hermanos**, que son parientes deducidos del mismo tipo (los hermanos de una prima son primos), en la misma fila y seguidos, y sus **descendientes** y parejas, dentro del límite de generaciones.

**Ficha de persona.** Sección «Familia y relaciones». Siempre **arriba**, los botones «Añadir relación» (su formulario se despliega justo debajo) y «Ver árbol»; debajo, la lista con:
- Las relaciones aceptadas, agrupadas por árbol.
- Las deducidas.
- Las propuestas abiertas, con 👍 / 👎.
- El botón «Añadir relación». Abre una hoja inferior para elegir el tipo y buscar a la persona con sus caras, usando la [búsqueda laxa](screens.md). En «Compañero de actividad» se pide además la actividad.
- El botón **«Ver árbol»**, que abre el árbol centrado en esa persona.

**Pantalla «Árbol genealógico»** (`/tree/`). Es un destino propio en la barra de navegación y el rail, con el icono `family_history` en el sprite. Arriba tiene un selector segmentado **Familiar | Relaciones**.
- **Familiar**: árbol generacional centrado en una persona, con los antepasados arriba y los descendientes abajo.
  - Los hermanos van en la misma fila y las parejas, una al lado de la otra: la pareja con línea continua y la expareja con línea discontinua gris.
  - Los hijos cuelgan de la línea que une a sus dos progenitores, con soporte para varias parejas y medio hermanos.
  - Cuando los dos miembros de una pareja tienen padres en el árbol, cada uno va del lado de su familia y sus hermanos quedan a ese lado: nadie queda entre una persona y sus hermanos. Las líneas horizontales de dos familias nunca se solapan; si coincidirían, van a distinta altura.
  - Cada nodo muestra el avatar de la persona y su nombre, y sus años de nacimiento y fallecimiento si se conocen ([fechas de vida](life-dates.md)).
  - Filtros en chips:
    - Persona central: por defecto la vinculada con «Soy yo» ([identificarse como persona](people.md#identificarse-como-persona)); si no hay ninguna, se pide elegir.
    - Generaciones hacia arriba y hacia abajo: de 1 a 5, por defecto 3.
    - Tipos (parejas y exparejas, familia política, enlaces directos).
    - «Mostrar propuestas abiertas», que se dibujan atenuadas y discontinuas.
- **Relaciones**: red centrada en una persona, con las relaciones directas en un primer anillo y, opcionalmente, las de segundo grado en un segundo anillo. Las líneas se distinguen por tipo. Filtros: tipo de relación, actividad concreta y profundidad (1 o 2).
- Al tocar un nodo se abre una hoja inferior (panel lateral desde 840 px) con «Centrar aquí», «Ver ficha» y «Añadir relación».
- El lienzo se mueve y se amplía con arrastre, pellizco, rueda y botones (Pointer Events), y tiene un botón «Centrar». Tiene su propio desplazamiento, así que la página nunca hace scroll horizontal, ni siquiera a 360 px.
- Hay una alternativa accesible, «Ver como lista»: la misma información en una lista indentada que se recorre con el teclado.

**Integración con el resto de la aplicación:**
- Las propuestas de relación cuentan como «pendientes de mi voto» en Inicio, que enlaza a la ficha de la persona, y en los avisos push ([notificaciones push](notifications.md)). Si solo hay propuestas de relación pendientes, el aviso abre Inicio. Los textos siguen sin nombres de personas.
- Se auditan la creación, el voto, la decisión y el borrado de relaciones, con eventos en la categoría «Personas».
- [Gamificación](gamification.md): las relaciones aceptadas puntúan, cuenta el voto que coincide con el resultado y hay un logro nuevo, Genealogista. Si una relación aceptada se sustituye o se quita, sus puntos se retiran. `rebuild_scores` las incluye.
- **Fusionar personas** pasa las relaciones a la persona destino. Se descartan las relaciones de la persona consigo misma, se juntan los duplicados y las propuestas que entren en conflicto pasan a `superseded`.
- Las relaciones no se exportan a Immich (ver [fuera de alcance](README.md#fuera-de-alcance)).

**Implementación:**
- Toda la lógica va en servicios testeables:
  - `catalog/services/relationships.py`: proponer, validar, votar y aceptar. Reutiliza `tally`/`outcome` de la votación y bloquea las dos personas con `select_for_update`.
  - `catalog/services/kinship.py`: deducciones, etiquetas y detección de ciclos. Carga el grafo en memoria con pocas consultas.
  - `catalog/services/tree_layout.py`: coordenadas de nodos y aristas. El árbol familiar se dispone en reloj de arena por generaciones, compactando los subárboles para que no se solapen. La red de relaciones es radial, por anillos y sin simulación de fuerzas.
- Solo la tabla `Relationship` alimenta el árbol, la ficha y las deducciones.
- **Sin dependencias nuevas**: el servidor dibuja el árbol como SVG en línea desde una plantilla, con los avatares que sirven las vistas autenticadas de siempre. Los filtros recargan el SVG con HTMX y el movimiento y el zoom reutilizan el JS propio del visor a pantalla completa.
- Límites: 5 generaciones en cada sentido y profundidad 2 en la red. Objetivo: menos de 300 ms en el servidor con 1 000 personas.
- `scripts/agents/seed_demo.py` genera una familia de demo de 3–4 generaciones con parejas, una expareja y relaciones sociales.

## En las webs para la familia

El mismo diseño (`tree_layout.py`) dibuja el árbol de las [webs para la familia](family-sites.md), pero **limitado al círculo** de sus personas semilla: el grafo solo tiene las relaciones familiares entre dos personas del círculo (las exparejas, solo si la web las incluye), centrado en la primera semilla, como SVG estático con su propio movimiento y zoom y la alternativa «Ver como lista». Nunca aparece nadie de fuera ni ninguna propuesta.

## Personas vetadas

Quien ha vetado a una persona ([vetar personas](vetoes.md)) no la ve en el árbol ni en las relaciones de las fichas: se dibuja sin ella ni sus relaciones, y no se deduce nada a través de ella (los hijos en común cuelgan solo del otro progenitor). Las validaciones al añadir relaciones sí la tienen en cuenta.
