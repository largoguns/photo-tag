# Árbol genealógico y relaciones

Las personas del álbum se relacionan entre sí con el mismo mecanismo de propuesta y votación que los nombres. Con esas relaciones se dibujan dos árboles: el **familiar** y el de **relaciones** (todo lo que no es familia).

**Tipos de relación.** Es un catálogo fijo en el código y no se edita desde la administración. Las etiquetas concuerdan con el **sexo** de la persona que describen ([personas](people.md#sexo)); sin sexo se usa el genérico (ver «Etiquetas con género», más abajo).

| Árbol | Tipo (directo ↔ inverso) | Simétrica |
|---|---|---|
| Familiar | Progenitor ↔ Hijo | no |
| Familiar | Abuelo ↔ Nieto | no |
| Familiar | Tío ↔ Sobrino | no |
| Familiar | Suegro ↔ Hijo político | no |
| Familiar | Hermano, Primo, Cuñado | sí |
| Familiar | Pareja, Expareja | sí |
| Familiar | Padrastro ↔ Hijastro | no |
| Familiar, añadida | Lo crio ↔ Criado por | no |
| Relaciones | Padrino ↔ Ahijado | no |
| Relaciones | Dueño ↔ Mascota (solo con mascotas, [mascotas](people.md#mascotas)) | no |
| Relaciones | Amigo, Compadre, Vecino, Compañero de trabajo, Compañero de clase | sí |
| Relaciones | Compañero de actividad (con la actividad como texto libre: «fútbol», «coro») | sí |

**Reciprocidad.** Cada relación se guarda una sola vez, en **forma canónica**:
- Las asimétricas van en sentido descendente: progenitor→hijo, abuelo→nieto, tío→sobrino, suegro→hijo político, padrino→ahijado, padrastro→hijastro, quien lo crio→criado. Proponer «X es hijo de Y» guarda `parent(Y→X)`.
- Las simétricas van con `person_from.id < person_to.id`.

Desde cada persona se muestra con la etiqueta que le corresponde: si A es progenitor de B, la ficha de B dice «A · Progenitor» y la de A, «B · Hijo». La forma canónica se garantiza con restricciones de base de datos.

**Propuesta y votación** (mismas reglas que la [votación](voting.md)):
- Crear una propuesta cuenta como voto +1 del autor. Se aplican los umbrales `VOTE_MIN_APPROVALS` y `VOTE_APPROVAL_RATIO` y la decisión directa del administrador.
- Por cada par de personas hay como mucho **una relación familiar** aceptada. Las propuestas familiares abiertas para el mismo par compiten entre sí; al aceptarse una, el resto pasan a `superseded`. Una relación familiar aceptada se **reabre** con una propuesta de otro tipo y sigue vigente hasta que esa nueva se acepta. Por ejemplo, Pareja → Expareja.
- Las relaciones sociales se suman: un par puede ser primo, compañero de trabajo y vecino a la vez, con una relación de cada tipo como mucho.
- **«Lo crio» se suma también**: es familiar (se dibuja en el árbol familiar) pero no ocupa la relación familiar del par ni compite con ella; la tía abuela que crio a un sobrino sigue siendo «Tía» y además «Lo crio». Se valida como las sociales: una por par.
- Una relación aceptada se elimina con una propuesta de **«Quitar relación»**, que también se vota.
- Si la otra persona no existe, se crea como `Person` provisional, igual que al proponer un nombre. Así entran familiares sin fotos, como los bisabuelos. Si la propuesta se rechaza y la persona no tiene otras referencias (caras, propuestas o relaciones), se elimina.

**Validaciones al proponer**, con mensajes comprensibles:
- No se puede relacionar a una persona consigo misma.
- No se puede duplicar una relación aceptada ni una propuesta abierta igual.
- Una persona no puede tener más de dos progenitores aceptados.
- No se pueden crear ciclos de ascendencia (progenitor y abuelo cuentan como ascendencia).
- «Padrastro» no se admite si el par ya es progenitor e hijo («Ya es su progenitor») ni si el hijastro es antepasado del padrastro (para esta comprobación el padrastro cuenta como una generación). «Lo crio» no se admite para el propio progenitor («Ya es su progenitor»).
- Ni «Padrastro» ni «Lo crio» cuentan como ascendencia ni ocupan uno de los dos progenitores: no dan hermanos, primos ni tíos.
- No se puede contradecir una relación familiar deducida, como proponer «Primo» cuando ya se deduce «Hermano».

**Relaciones deducidas.** Las relaciones primarias son Progenitor/Hijo y Pareja. A partir de ellas, y de los hermanos, primos y tíos explícitos, se deducen sin votación hermanos, abuelos, tíos, sobrinos, primos, suegros y cuñados. Se muestran como «deducida». Si alguien propone una relación que ya se deduce, no se crea y se le avisa. Reglas:
- Hermanos: progenitor común o relación explícita, de forma transitiva entre los explícitos (A hermano de B y B de C ⇒ A de C); los medios hermanos no se encadenan.
- Los hermanos comparten tíos y primos: A hermano de B y A primo de C ⇒ B y C primos; un tío explícito de A lo es también de B.
- Tíos: los hermanos de mis progenitores y los **progenitores de mis primos** (C hijo de D y C primo de A ⇒ D tío de A y de sus hermanos). Primos: los hijos de mis tíos y los hermanos de mis primos. Sobrinos, el inverso de tíos.
- No existen «primo segundo» ni «tío abuelo»: el primo de mi primo no es mi primo (salvo que sea su hermano) y nada se deduce más allá.
- **Padrastro / Hijastro**: la pareja **actual** (`partner`) de mi progenitor que no es mi progenitor es mi padrastro, deducido. Con una expareja no se deduce; si aplica se añade explícita, y la explícita se mantiene aunque se separen. Un padrastro, explícito o deducido, no impide añadir «Progenitor» al mismo par (una adopción), que sustituye al explícito y quita la deducción.
- **Hermanastro**: los hijos de mi padrastro (explícito o deducido) que no son mis hermanos. Simétrico y solo deducido; si hay que guardarlo sin el eslabón se usa «Hermano». Los medios hermanos siguen siendo «Hermano». De los padrastros no se deduce nada más: ni primastros, ni tíos ni abuelos.
- **Lo crio / Criado por**: alguien que crio o tuvo a su cargo a una persona sin ser su progenitor, sea o no de la familia (una tía abuela soltera que cuida a un primo, una abuela que cría a un nieto, la amiga de la abuela que crio a una tía). Siempre explícito; no se deduce nada. En la ficha de quien fue criado se lee «Carmen · Lo crio» y en la de quien lo crio, «Luis · Criado por».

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
  - **Los co-progenitores van siempre juntos**, con cualquier filtro: dos personas que son progenitoras de un mismo hijo del árbol forman una unidad, una al lado de la otra y unidas por la línea de pareja, aunque no tengan relación de pareja (línea continua) o sean expareja (discontinua). El filtro «Parejas sin hijos» no mueve a nadie.
  - **Los hermanos se agrupan por sus progenitores**: los hijos de la misma pareja van juntos y los de un solo progenitor, juntos; dentro de cada grupo, el orden de siempre. Bajo una persona con varias uniones, sus hijos sin la pareja van de su lado, lejos de la pareja; los de la pareja, en medio, bajo la línea de la pareja; los de otra pareja o expareja, del lado en que esa se dibuja (los de la abuela sola, a la izquierda de los de la abuela y el abuelo). El árbol no suple un progenitor que falta en los datos.
  - Cuando los dos miembros de una pareja tienen padres en el árbol, cada uno va del lado de su familia y sus hermanos quedan a ese lado: nadie queda entre una persona y sus hermanos. Las líneas horizontales de dos familias nunca se solapan; si coincidirían, van a distinta altura.
  - **Líneas que no se pisan**: la línea horizontal de una familia cubre solo a sus hijos, sin la bajada ni el hijo de otra familia entre sus extremos. Dos familias nunca comparten un tramo (misma altura y rangos solapados). Si la disposición no puede evitar que se crucen, la horizontal deja un pequeño hueco (puente) donde la cruza otra línea, nunca encima. Las líneas de «Lo crio» siguen la misma regla: por encima de las de las familias de su hueco, con un hueco de 4 px en la de puntos donde cruza una línea de familia, y llegan al nodo a un lado de su centro, fuera de la línea de su familia.
  - **Bajadas**: cada familia tiene su propia bajada y su propia horizontal. La de una pareja sale del centro de la línea de pareja; la de un progenitor solo, de debajo de su nodo, nunca de cerca del centro de la pareja.
  - **Separación**: dos líneas de familia a la misma altura dejan al menos 24 px entre sus extremos; si no puede ser, la segunda va 14 px más abajo (la que cubre menos, más cerca de los hijos). Nunca van en paralelo a menos de 14 px.
  - **Esquinas**: las líneas ortogonales llevan esquinas redondeadas (radio 6 px), con el mismo color y grosor para todas las familias; la de un progenitor solo es igual de continua y solo cambia de dónde sale.
  - **Orden de dibujo**: primero las líneas de familia, luego las de pareja, luego las de puntos («amiga», «la crio») y los nodos encima.

  - Cada nodo muestra el avatar de la persona y su nombre, y sus años de nacimiento y fallecimiento si se conocen ([fechas de vida](life-dates.md)).
  - Filtros en chips:
    - Persona central: por defecto la vinculada con «Soy yo» ([identificarse como persona](people.md#identificarse-como-persona)); si no hay ninguna, se pide elegir.
    - Generaciones hacia arriba y hacia abajo: de 1 a 5, por defecto 3.
    - Tipos («Parejas sin hijos», con la ayuda «Muestra también las parejas que no tienen hijos en el árbol»: solo oculta las parejas y exparejas que no comparten ningún hijo del árbol, como el marido sin hijos de una prima o la expareja de un tío; familia política, enlaces directos, «Hijastros y quien los crio», activado por defecto).
  - **Hijastros**: el hijo de la pareja cuelga **solo de su progenitor**, no de la línea de la pareja, así se ve que no es hijo de los dos; la pareja sigue al lado. Con un «Padrastro» explícito sin pareja de por medio, una línea fina de puntos une a padrastro e hijastro, y bajo el nombre se lee «hijastro» si no está en la línea de la persona central.
  - **Lo crio**: una línea de puntos con un pequeño corazón (`favorite`) en medio, de quien lo crio a quien fue criado. No cambia la fila de nadie. Quien lo crio sin otro parentesco con nadie del árbol se coloca junto a su **ancla**, por este orden: alguien del árbol con quien tiene una relación social (amistad, compadrazgo, vecindad, padrinazgo…; si hay varias, la que es progenitora de quien crio y, si no, la más cercana a esa persona); si no, el progenitor más cercano de quien crio; si no, en la fila de encima de quien crio, sobre esa persona. Va en la fila del ancla, pegada a ella por el lado de fuera (lejos de su pareja; con pareja a los dos lados, del lado de quien crio), como una unidad que la compactación no aleja. Con un ancla social, una línea corta de puntos sin corazón las une, con la relación en medio y con género («amiga»); solo se dibuja para estas personas y no trae otras relaciones sociales al árbol. Un ancla fuera de las generaciones visibles no cuenta. Bajo el nombre se lee «lo crio» con el género de quien fue criado («la crio»; con varias, «los crio» / «las crio», o «crio a 2» si son de distinto sexo). La línea de «Lo crio» va por el camino más corto, detrás de las de parentesco, por los huecos entre filas, y nunca cruza un nodo: si hay filas en medio, baja por una columna libre. La de quien está junto a su ancla (en la fila de los progenitores de quien crio) baja **por su lado de fuera**, por una columna sin bajadas de familia, cruza por debajo de las líneas de las familias y entra a quien crio por un lado, sin pasar por la bajada del ancla ni por el cruce de las líneas. La leyenda muestra «Hijastro» y «Lo crio» cuando aparecen.
    - «Mostrar propuestas abiertas», que se dibujan atenuadas y discontinuas.
- **Relaciones**: red centrada en una persona, con las relaciones directas en un primer anillo y, opcionalmente, las de segundo grado en un segundo anillo. Las líneas se distinguen por tipo. Filtros: tipo de relación, actividad concreta y profundidad (1 o 2).
- Al tocar un nodo se abre una hoja inferior (panel lateral desde 840 px) con «Centrar aquí», «Ver ficha» y «Añadir relación».
- El lienzo se mueve y se amplía con arrastre, pellizco, rueda y botones (Pointer Events), y tiene un botón «Centrar». Tiene su propio desplazamiento, así que la página nunca hace scroll horizontal, ni siquiera a 360 px.
- Hay una alternativa accesible, «Ver como lista»: la misma información en una lista indentada que se recorre con el teclado.

**Integración con el resto de la aplicación:**
- Las propuestas de relación cuentan como «pendientes de mi voto» en Inicio, que enlaza a la ficha de la persona, y en los avisos push ([notificaciones push](notifications.md)). Si solo hay propuestas de relación pendientes, el aviso abre Inicio. Los textos siguen sin nombres de personas.
- Se auditan la creación, el voto, la decisión y el borrado de relaciones, con eventos en la categoría «Personas».
- [Gamificación](gamification.md): las relaciones aceptadas puntúan, cuenta el voto que coincide con el resultado y hay un logro nuevo, Genealogista. Si una relación aceptada se sustituye o se quita, sus puntos se retiran. `rebuild_scores` las incluye.
- **Fusionar personas** pasa las relaciones a la persona destino. Se descartan las relaciones de la persona consigo misma, se juntan los duplicados (también dos «Lo crio» del mismo par) y las propuestas que entren en conflicto pasan a `superseded`. Un «Padrastro» que coincide con un «Progenitor» del mismo par desaparece: gana el progenitor.

**Implementación:**
- Toda la lógica va en servicios testeables:
  - `catalog/services/relationships.py`: proponer, validar, votar y aceptar. Reutiliza `tally`/`outcome` de la votación y bloquea las dos personas con `select_for_update`.
  - `catalog/services/kinship.py`: deducciones, etiquetas y detección de ciclos. Carga el grafo en memoria con pocas consultas.
  - `catalog/services/tree_layout.py`: coordenadas de nodos y aristas. El árbol familiar se dispone en reloj de arena por generaciones, compactando los subárboles para que no se solapen. La red de relaciones es radial, por anillos y sin simulación de fuerzas.
- Solo la tabla `Relationship` alimenta el árbol, la ficha y las deducciones.
- **Sin dependencias nuevas**: el servidor dibuja el árbol como SVG en línea desde una plantilla, con los avatares que sirven las vistas autenticadas de siempre. Los filtros recargan el SVG con HTMX y el movimiento y el zoom reutilizan el JS propio del visor a pantalla completa.
- Límites: 5 generaciones en cada sentido y profundidad 2 en la red. Objetivo: menos de 300 ms en el servidor con 1 000 personas.
- `scripts/agents/seed_demo.py` genera una familia de demo de 3–4 generaciones con parejas, una expareja, un hijastro (la nueva pareja de Lola tiene un hijo de antes), una tía abuela soltera que crio a un sobrino, una amiga de la abuela que crio a una de sus hijas y relaciones sociales. Añade además una familia anónima («Árbol P1»…«Árbol P40», centrada en P14) con la forma del árbol real que comprueba `tests/catalog/test_tree_golden.py`, para revisarla con `ui_check.mjs` con y sin «Parejas sin hijos».

## Etiquetas con género

`kinship.role_label(role, sex)` da la forma que concuerda con el sexo de **la persona que describe la etiqueta**: «<otra> · <rol>» en la ficha de alguien concuerda con <otra>. **Excepción, «Lo crio»:** el pronombre es la persona criada, así que concuerda con ella («Carmen · La crio» en la ficha de Lola); «Criado por» / «Criada por» concuerda con quien fue criado (`kinship.label_sex`). Una persona sin sexo, o con solo una propuesta de la IA, usa el genérico. El dato guardado no cambia: el tipo sigue siendo `parent`, no madre ni padre.

| rol | femenino | masculino | sin sexo |
|---|---|---|---|
| parent / child | Madre / Hija | Padre / Hijo | Progenitor / Hijo |
| grandparent / grandchild | Abuela / Nieta | Abuelo / Nieto | Abuelo / Nieto |
| uncle / nephew | Tía / Sobrina | Tío / Sobrino | Tío / Sobrino |
| parent_in_law / child_in_law | Suegra / Nuera | Suegro / Yerno | Suegro / Hijo político |
| sibling, cousin, sibling_in_law | Hermana, Prima, Cuñada | Hermano, Primo, Cuñado | Hermano, Primo, Cuñado |
| partner, ex_partner | Pareja, Expareja | Pareja, Expareja | Pareja, Expareja |
| godparent / godchild | Madrina / Ahijada | Padrino / Ahijado | Padrino / Ahijado |
| step_parent / step_child / step_sibling | Madrastra / Hijastra / Hermanastra | Padrastro / Hijastro / Hermanastro | Padrastro / Hijastro / Hermanastro |
| guardian (concuerda con la persona criada) / ward | La crio / Criada por | Lo crio / Criado por | Lo crio / Criado por |
| friend, compadre, neighbor | Amiga, Comadre, Vecina | Amigo, Compadre, Vecino | Amigo, Compadre, Vecino |
| coworker, classmate, activity_mate | Compañera de… | Compañero de… | Compañero de… |
| owner | Dueña | Dueño | Dueño |

Se aplican en la ficha de la persona, el árbol, su «Ver como lista» y las etiquetas bajo los nodos (una persona que solo aparece por «lo crio» a otra del árbol concuerda con quien crio: «la crio», «los crio», «crio a 2»), «Es tu tía» de la cabecera, el texto de una relación («Ana, madre de Luis»), las anécdotas y el juego de parentescos. En inglés son `pgettext` con el contexto `female` / `male`. El selector de «Añadir relación» enseña el genérico y, al elegir a una persona con sexo, su forma (la de «Lo crio», según el sexo de la ficha). Las webs para la familia agrupan por «Padres», «Hijos»…, sin etiquetas por persona, así que no cambian.

## En las webs para la familia

El mismo diseño (`tree_layout.py`) dibuja el árbol de las [webs para la familia](family-sites.md), pero **limitado al círculo** de sus personas semilla: el grafo solo tiene las relaciones familiares entre dos personas del círculo (las exparejas, solo si la web las incluye), con «Lo crio» y los hijastros como en la aplicación, centrado en la primera semilla, como SVG estático con su propio movimiento y zoom y la alternativa «Ver como lista». Nunca aparece nadie de fuera ni ninguna propuesta.

## Personas vetadas

Quien ha vetado a una persona ([vetar personas](vetoes.md)) no la ve en el árbol ni en las relaciones de las fichas: se dibuja sin ella ni sus relaciones, y no se deduce nada a través de ella (los hijos en común cuelgan solo del otro progenitor). Las validaciones al añadir relaciones sí la tienen en cuenta.
