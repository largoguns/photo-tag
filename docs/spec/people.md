# Personas: «Soy yo», honorífico, apodos y mascotas

## Identificarse como persona

Un usuario puede decir «esta persona del álbum soy yo» con el botón **«Soy yo»** de la ficha de la persona (inmediato, queda en la auditoría; el superadmin puede deshacerlo desde la ficha del usuario). Una persona ya vinculada a otro usuario no se puede elegir. Vinculado, en «Mi perfil → Tú en el álbum» elige cualquiera de sus caras como **foto de perfil** (`User.avatar_face`), que solo cambia su avatar (menú, ranking, auditoría), no la foto principal de la persona. Si esa cara deja de ser suya, se usa la foto principal de la persona.

## Honorífico y apodos

Cada persona puede tener un **honorífico** y varios **apodos**. Cualquier colaborador los cambia directamente, sin votación, y todo queda en la auditoría.

- **Honorífico**: un tratamiento opcional que va delante del nombre («Tito», «Tita», «Abuela»). Hay uno como mucho. Se guarda con mayúscula inicial («tito» → «Tito»).
  - **El tratamiento no va en el nombre.** Estas palabras de tratamiento se reconocen sin tildes ni mayúsculas: abuela, abuelo, bisabuela, bisabuelo, tito, tita, tío, tía, yaya, yayo, padrino y madrina.
    - **Personas nuevas:** si un nombre escrito empieza por una de ellas, se separa al crear la persona («abuela ana» → honorífico «Abuela» + nombre «Ana»). Escribir el nombre visible («Abuela Ana») encuentra a esa persona.
    - **Personas que ya existen:** Administración → **Tratamientos en el nombre** lista las que lo llevan metido y las separa una a una o todas a la vez, con auditoría. Si ya tenían ese mismo honorífico («Abuela Abuela Ana»), solo se limpia el nombre. Las que tienen otro honorífico distinto se dejan para revisarlas a mano. La portada de Administración muestra cuántas quedan.
    - No se separa si no queda nombre («Abuela» a secas).
- **Apodos**: una lista, que puede estar vacía, de motes («Pico pata», «Pico Paco»). Se recortan y se guardan tal cual. No hay dos apodos iguales en la misma persona (sin distinguir tildes ni mayúsculas), pero sí pueden repetirse entre personas distintas.
  - **Emoji del apodo:** cada apodo puede llevar de 1 a 3 emojis que lo recuerden («Pico pata» → 🐦🦶). Se escriben con el teclado de emojis del sistema, sin selector propio. Se quitan los espacios y se rechaza todo lo que no sean emojis; cuenta como uno lo que se ve como uno («👨‍👩‍👧», «👍🏽», «🇪🇸»). Vacío lo quita. Se usan en el quiz «Emojis» ([quiz familiar](quiz.md)).
- **Nombre visible**: honorífico + nombre a mostrar («Tito» + «Paco» = «Tito Paco»), o solo el nombre a mostrar si no hay honorífico. Se usa en toda la interfaz: recuadros y sugerencias de cara, chips, listado y ficha de personas, árbol, ranking y auditoría. Cambiar el nombre a mostrar ([pantallas](screens.md)) sigue siendo cosa de administradores y no pasa por votación.
- **Fuera de PhotoTag**: los apodos y el honorífico **nunca** salen en las [webs para la familia](family-sites.md), que usan solo el nombre a mostrar.
- **Búsqueda**: la [búsqueda laxa](screens.md) también busca por el honorífico y los apodos. «tito paco» y «pico pata» encuentran a la misma persona. Si el resultado aparece por un apodo, la sugerencia lo indica («Tito Paco · Pico pata»).

**Ficha de persona.** El nombre visible va como título. Bajo el nombre, los **apodos** aparecen como chips de solo lectura (con su emoji delante, si lo tienen); tocar uno abre «Editar datos» en «Apodos», que muestra cada apodo con su campo de emoji (✓ para guardarlo) y «Quitar», y el campo «Añadir apodo» con un emoji opcional. El honorífico se cambia o se quita en «Editar datos» → «Nombre y tratamiento». Los apodos solo se ven en la ficha. Cómo es la ficha, en [la ficha de persona](#la-ficha-de-persona).

**Edición directa.** Cualquier colaborador pone, cambia o quita el honorífico, los apodos y sus emojis, solo de personas activas (ni provisionales ni fusionadas). Cada cambio se audita en la categoría «Personas» (`person.honorific`, `person.nickname_add`, `person.nickname_remove`, `person.nickname_emoji`).

**Integración con el resto de la aplicación:**
- **Fusionar personas**: se conserva el honorífico de la persona destino (o el de la absorbida si la destino no tiene) y se juntan los apodos de las dos sin duplicados. Si los dos tienen el mismo apodo, se queda el emoji de la persona destino o, si no tiene, el de la absorbida.

**Implementación:**
- La lógica va en `catalog/services/person_details.py` (normalizar, validar, guardar y auditar). Bloquea la persona con `select_for_update`.
- El nombre visible se calcula en un único sitio del modelo (`Person.shown_name`) y lo usan todas las plantillas, los presentadores, las notificaciones y la auditoría.
- Sin dependencias nuevas.

## Sexo

Cada persona tiene un **sexo**: Femenino, Masculino o «Sin indicar» (vacío). Sirve para que las relaciones se lean con naturalidad («Madre», «Tía», «Nuera», «La crio»; ver [árbol](family-tree.md#etiquetas-con-género)); sin él se usan las etiquetas genéricas.

- **Modelo:** `Person.sex` (`female` / `male` / vacío) y `Person.sex_source`, de dónde salió: `manual`, `honorific` (el tratamiento), `names` (el nombre) o `ai` (una propuesta de la IA, que **nunca se aplica**: `Person.known_sex` la ignora hasta que alguien la confirma).
- **Ficha de persona**: se ve en la línea de datos de la cabecera («Masculino · n. 21 abr 1982 · 44 años»; en una mascota, «Macho», «Hembra») y se cambia en «Editar datos» con un control segmentado «Sexo» Femenino | Masculino | Sin indicar (en una mascota, Hembra | Macho | Sin indicar) que se guarda al tocarlo. Nunca está en «Línea de tiempo». Si se dedujo, una nota: «Deducido por el nombre · cámbialo si no es correcto» o «por el tratamiento».
- **Edición directa:** cualquier colaborador lo cambia sin votación; queda `manual`, se audita (`person.sex`, con el valor anterior y el nuevo) y la deducción ya no lo toca.
- **Administración → Limpiar personas → «Sin sexo»:** las personas sin sexo y las propuestas de la IA, con su cara o avatar, el nombre y botones de un toque Femenino / Masculino / Saltar (este último, solo durante la sesión). En el móvil los botones ocupan el ancho.
- **Fusionar personas:** se conserva el sexo de la destino o, si no tiene, el de la absorbida; uno puesto a mano gana a uno deducido.
- Nunca se deduce de las caras: no se analiza ninguna imagen para esto. Se ve donde se ve la persona, con los mismos vetos.

**Deducirlo del nombre** (`catalog/services/person_sex.py`, sin IA por defecto y sin enviar nombres a nadie). `guess(person) → (sex, source, confidence)`; gana la primera regla que responde:
1. **Tratamiento** (en el honorífico o al principio del nombre): «Tía», «Tita», «Abuela», «Yaya», «Mamá», «Doña», «Sor» → femenino; «Tío», «Tito», «Abuelo», «Yayo», «Papá», «Don», «Fray» → masculino (`honorific`).
2. **Nombre de pila**: la primera palabra tras el tratamiento («María José» → femenino, «José María» → masculino), sin tildes ni mayúsculas (la «ñ» se conserva: «Toñi» no es «Toni»). Se busca en una lista de diminutivos que el INE no tiene (Toñi, Charo, Lola, Merche… / Paco, Pepe, Manolo, Quique…) y si no en `catalog/data/first_names_es.csv`, que cuenta solo si el **95 %** o más de quienes lo llevan son de ese sexo (`names`). Trinidad, Reyes, Rosario, Amparo, Cruz y Guadalupe se dejan siempre «Sin indicar».
3. Si nada responde, queda vacío.

- **Datos:** `first_names_es.csv` (`name,female,male`, primera palabra del nombre) sale de «Nombres de los residentes en España» del **Instituto Nacional de Estadística (INE)**, hojas «Hombres» y «Mujeres» (nombres con frecuencia 20 o más), con `scripts/agents/build_first_names.py <xlsx>`. La atribución va en la cabecera del fichero.
- **Personas nuevas:** al crearse, si no tienen sexo ni uno puesto a mano, se deduce al guardarlas.
- **Personas que ya existen:** no lo hace ninguna migración. `python manage.py person_sex_guess` dice cuántas se deducirían y por qué regla y lista las que quedan sin decidir; con `--apply` lo guarda. Nunca toca un sexo `manual`; una regla gana a una propuesta de la IA.
- **IA opcional** (`PERSON_SEX_AI=gemini`, apagada por defecto): con `--apply`, pregunta a Gemini (el motor de texto de pago, nunca OmniRoute ni proveedores gratuitos; cualquier otro valor da error) solo por las **primeras palabras** de los nombres que siguen sin decidir, en lotes, sin apellidos ni nada más. Las respuestas se guardan como propuestas (`ai`), que no se aplican hasta confirmarlas en «Sin sexo».

## Mascotas

Las mascotas se etiquetan como cualquier persona del álbum, pero marcadas como **mascota** (`Person.is_pet`).

**Por qué hace falta:** las sugerencias de caras ([sugerencias de identidad](scanner.md#sugerencias-de-identidad)) usan un modelo de reconocimiento facial **humano**. Con la cara de un animal su huella no significa nada y puede parecerse por casualidad a la de una persona.

- **Marcar:**
  - cualquier colaborador lo hace desde «Editar datos» en la ficha, con el interruptor «Es una mascota» (apagarlo la vuelve persona), con confirmación, sin votación y con auditoría (`person.pet`);
  - no se puede marcar a quien tiene relaciones de persona o un usuario vinculado («Soy yo»), ni desmarcar a quien tiene relaciones «Mascota de»; el mensaje dice qué quitar antes.
- **Sugerencias de caras:** las caras de mascotas quedan fuera del índice. Nunca se sugiere una mascota para una cara y una mascota no recibe «Puede que aparezca en».
  - **Límite conocido:** a la cara de una mascota que aún no tiene nombre todavía se le pueden sugerir personas, porque no hay detector de animales; es solo una sugerencia.
- **Ficha:**
  - el chip «🐾 Mascota»;
  - sin «Crear vídeo», y «Ver relaciones» (el árbol en modo social) en lugar de «Ver árbol»;
  - sin «Soy yo» (tampoco se puede vincular por otra vía);
  - sin «Puede que aparezca en».
- **Relaciones:** una mascota solo tiene **«Mascota de»** (Dueño ↔ Mascota, en la red de relaciones). Nunca tiene parentescos, así que no aparece en el árbol familiar. En su ficha la hoja «Añadir relación» solo ofrece «Dueño»; en la de una persona se ofrece «Mascota».
- **Listas:**
  - Personas tiene las pestañas **Personas | 🐾 Mascotas**, en cuanto hay alguna;
  - el autocompletado de nombres y la hoja de personas de la galería marcan las mascotas con 🐾.
- **[Quiz](quiz.md):** en «¿Quién es?» las mascotas solo se preguntan entre mascotas (y las personas entre personas); un grupo de menos de 4 no se pregunta.

## La ficha de persona

Prototipo aceptado: «PhotoTag · Ficha de persona» (https://claude.ai/artifact/7c5Qq4cmJSzQB164y2Wexa), con los tableros Escritorio, Móvil y «Editar datos» (móvil). No hay menú ⋮: cada acción es un botón visible.

**Cabecera** (la misma en todos los anchos):
- **Retrato** con una insignia de cámara: es la única entrada a «Cambiar foto principal». Sin retrato, la inicial también abre la hoja si hay caras para elegir.
- **Nombre** como título, sin lápiz: se cambia en «Editar datos».
- **Línea de datos**: el sexo, si se sabe, las fechas y la edad («Masculino · n. 21 abr 1982 · 44 años»). En escritorio empieza por «Es tu tío» (el parentesco contigo).
- **Chips** en una fila que salta de línea: los apodos (abren «Editar datos» en «Apodos»), «Es tu cuenta» o «🐾 Mascota» y, si hay fechas propuestas abiertas, «Fecha propuesta · vota», que abre «Editar datos» en «Fechas». En escritorio, también los contadores (fotos, que abre la galería, eventos y años); en el móvil van en una línea gris de texto bajo los chips («53 fotos · 2 eventos · 1982–2026»).
- **«Soy yo»**, cuando procede.
- **Acciones**, en una fila bajo los chips: **«Crear vídeo»** (principal; no en mascotas), **«Ver árbol»** (tonal; en una mascota «Ver relaciones») y **«Editar datos»** (con borde). En el móvil, «Crear vídeo» ocupa el ancho y debajo van las otras dos en dos columnas iguales, de 44 px de alto como mínimo.

**«Editar datos»** (`sheet-person-data`): una hoja inferior en el móvil y un panel lateral desde 840 px. Junta, por este orden:
1. **Nombre y tratamiento**: el honorífico y, para administradores, el nombre a mostrar.
2. **Sexo**: se guarda al tocarlo.
3. **Fechas**: proponer una fecha y votar las propuestas abiertas, como en [fechas de vida](life-dates.md).
4. **Apodos**: la lista con sus emojis, añadir y quitar.
5. **«Es una mascota»**: el interruptor, con su confirmación.

Cada bloque se guarda por su cuenta, con su formulario de siempre; no hay un «Guardar» común y el pie solo tiene **«Hecho»**, que cierra. Tras guardar, la página se recarga con la hoja abierta en el mismo bloque (`?sheet=data&section=…`), y la cabecera ya muestra el cambio. Cada bloque tiene los permisos de siempre.

**Pestañas:**
- **Escritorio (≥ 1200 px):** Fotos · Vídeos · Anécdotas · Línea de tiempo, y una columna lateral con **Familia** (hasta 6 parientes con cara, nombre y parentesco, «Ver las N», que abre la hoja de familia, y «Añadir relación», que la abre en el formulario), **Sale a menudo con** y **Color de ojos** (administradores).
- **Móvil y tableta (< 1200 px):** Fotos · Familia · Vídeos · Anécdotas · Línea de tiempo, que se desplazan de lado sin barra. «Familia» muestra dentro de la pestaña la lista de relaciones y «Añadir relación»; la columna lateral no se ve.
- «Línea de tiempo» tiene solo los eventos y las historias, y solo sale si hay alguno. «Vídeos» no sale en una mascota sin vídeos.
- La pestaña elegida se recuerda en la sesión del navegador; si ya no existe, se vuelve a «Fotos».

**«Más opciones»**, al final de la página, fuera de las pestañas: una tarjeta con borde con **«Vetar · solo para ti»** (no en tu propia persona) y, bajo «Administración», **«Fusionar con otra persona»** y **«Eliminar persona»** (en rojo), solo para administradores. En escritorio son botones en una fila; en el móvil, filas de 52 px con icono, y «Vetar» con la nota «Solo para ti: deja de salirte». Si no hay ninguna opción (tu propia persona sin ser administrador), la tarjeta no sale. «No soy yo» está en Mi perfil.

## Color de ojos

Solo para administradores, y no en las mascotas: la ficha tiene la sección «Color de ojos», con el color medido en sus fotos en color (o elegido a mano), los recortes usados y la casilla «No corregir el color de ojos de esta persona». Se usa para corregir los ojos de las versiones coloreadas. Detalle en [color de ojos](eye-color.md).

## Vetar a una persona

Desde «Más opciones», al final de su ficha, cualquier usuario puede vetar a una persona solo para sí: deja de verla en toda la app y sus caras se le difuminan. Los vetos se quitan en Mi perfil → «Personas vetadas». Detalle en [vetar personas](vetoes.md).

## Eliminar a una persona

Los administradores pueden **eliminar** a una persona dada de alta por error o que no aporta nada (el vecino que salió en una foto) desde «Más opciones» → «Administración», al final de su ficha, **«Eliminar persona»**. Antes de confirmar se ve qué se toca (caras, relaciones, eventos, propuestas abiertas…) y no se puede eliminar a quien es la persona de un usuario, la única protagonista de una anécdota o la única semilla de una web para la familia. Sus caras se quedan en las fotos sin nombre y, por defecto, se **descartan**: no vuelven a sugerirse en «¿Sabes quién es?», en los grupos de caras sin nombre ni en los juegos, y cuentan como resueltas en el progreso del catálogo.

Las eliminadas pasan **30 días** en la **papelera** (pestaña de Administración → «Limpiar personas»), desde donde se pueden **«Recuperar»** con lo que siga existiendo. Detalle, «Limpiar personas» y caras descartadas en [eliminar personas](delete-persons.md).
