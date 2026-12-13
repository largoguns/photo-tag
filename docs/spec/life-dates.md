# Fechas de vida: datación por personas y cumpleaños

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).

## Objetivo

Registrar la **fecha de nacimiento** de las personas del catálogo (y, si procede, la de **fallecimiento**) y aprovecharlas para:

1. **Datar fotos**: una foto no puede ser anterior al nacimiento de quien sale en ella, y la edad aparente de las personas da una pista de cuándo se hizo.
2. **Cumpleaños**: avisar a la familia el día del cumpleaños y prepararle un **vídeo con sus fotos** para ese día.
3. Mostrar **edades** en fichas, vídeos y quiz.

## Fechas de las personas

### Datos

`Person` añade `birth_date` / `birth_precision` y `death_date` / `death_precision`. La precisión es `day`, `month`, `year` o `decade` (`LifePrecision`), y la fecha se guarda normalizada al inicio del periodo, como `Photo.date_value`. Todas las comparaciones usan el **rango posible** del periodo (por ejemplo, «década de 1950» → 1950-01-01 a 1959-12-31; servicio `catalog/services/life_dates.py`).

### Propuesta y votación

- Tipos de propuesta **`person_birth`** y **`person_death`**, sobre una persona en lugar de una foto: `Proposal.photo` pasa a ser opcional y la persona va en `Proposal.person`. Mismas reglas que la fecha de una foto ([votación](voting.md)): voto +1 del autor, umbrales, la que gana sustituye a las que competían, lo que guarda un administrador se acepta al momento. Se puntúan como una fecha aceptada (10 puntos, [gamificación](gamification.md)).
- Se proponen desde la **ficha de la persona**, «Editar datos» → **«Fechas»** (nacimiento o fallecimiento; precisión día, mes, año o década), donde se ven también las propuestas abiertas con sus votos. La sección se abre sola si hay propuestas abiertas; si solo falta la fecha, se abre desde 600 px y en móvil queda plegada para no empujar la ficha hacia abajo. Votar o decidir sobre ellas vuelve a la ficha. En Inicio, en la auditoría y en la actividad de cada usuario, estas propuestas llevan a la ficha en lugar de a una foto.
- Validaciones: el fallecimiento no puede ser anterior al nacimiento (ni el nacimiento posterior al fallecimiento); ninguna fecha posterior a hoy. Si el nacimiento es posterior a la fecha aceptada más antigua de las fotos en que sale, **se avisa y se puede seguir** (puede ser la foto la que está mal datada).
- Las mascotas pueden tener fechas (el campo es el mismo).
- Vetos ([vetar personas](vetoes.md)): quien veta a una persona no ve su ficha ni recibe avisos de su cumpleaños.

### Dónde se ven

- **Ficha de persona**: bajo el nombre, «n. 12 jun 1950» o «1950 – 2010», y la edad actual («76 años») o la que tenía al fallecer («murió con 60 años»).
- **Árbol**: años de nacimiento y fallecimiento en cada nodo y en la vista de lista («1950–2010»).
- **Vista de foto**: en «Quién sale» (y en el panel de cada cara al editar), la **edad aproximada** de cada persona en esa foto si se conocen las dos fechas («Carmen, 29 años»; «unos 30 años» si las precisiones dejan margen; «meses» si no llega al año).
- **Relaciones**: al añadir un progenitor se avisa (sin bloquear) si tendría menos de 12 años al nacer su hijo.

## 1. Datación por personas

### Rango posible de una foto

Para cada foto con caras de persona aceptada y fechas conocidas:

- **No antes de**: el nacimiento más reciente entre quienes salen (el inicio de su rango de nacimiento).
- **No después de**: el fallecimiento más temprano entre quienes salen (el final de su rango).

Se calcula al vuelo en `life_dates.possible_range` (dos consultas ligeras por foto) en lugar de guardarse, para que nunca quede desfasado al cambiar caras o fechas.

### Edad aparente (opcional, modelo ligero)

- Interfaz preparada en `catalog/services/apparent_age.py`: un clasificador de edad por rangos (como el de Levi y Hassner, 8 rangos) en ONNX, ejecutado con OpenCV, en `AGE_MODEL_PATH`. **No se incluye ningún modelo** hasta comprobar su licencia y tamaño (anotarlo en `models/NOTICE.md`); sin modelo no se estima nada y la datación usa solo el rango anterior.
- Para cada cara con persona aceptada y nacimiento conocido, el `worker` guarda una vez su edad aparente (`FaceAge`: rango, confianza y versión del modelo; se repite solo si cambia el modelo), cada `EMBEDDING_POLL_SECONDS`, y `python manage.py estimate_ages` lo hace para lo existente.
- Año estimado de la foto = año de nacimiento + rango de edad aparente; las estimaciones de todas las personas se intersecan o, si no se solapan, se toma la mediana ponderada por la confianza y el tamaño de la cara.

### En la interfaz

- **Panel de fecha** de la vista de foto, si no hay fecha aceptada: una sugerencia con su motivo, «Hacia 1985–1987, por la edad de Sonia (4–6 años) y Pedro (30–36 años)» o «Entre 1980 y 1994, por quién sale». Si el rango cabe en un año o en una década, un botón la convierte en propuesta de ese año («Proponer 1985») o década («Proponer los años 1980»), que se vota como siempre.
- Al **proponer una fecha** fuera del rango posible, aviso sin bloquear: «Sonia nació en 1980: ¿seguro que es de 1975?».
- **Administración → «Fechas incoherentes»** (tarjeta con el número pendiente): fotos cuya fecha aceptada queda fuera de su rango posible, con el motivo («Sale María (nacimiento: 1980) en una foto de 1975») y un enlace al panel de fecha. Cada una se puede marcar como **revisada** (`LifeDateReview`, auditoría `photo.dates_reviewed`).
- **Galería**: con el filtro de década activo, «Puede que también sean de esta década: 12 fotos sin fecha», que abre la galería con esas fotos (`?maybe_decade=1980`): fotos sin fecha cuyo rango posible cae entero en esa década.

## 2. Cumpleaños

Solo para personas con nacimiento de precisión **día** (el 29 de febrero se celebra el 28 en los años no bisiestos).

### Aviso

- Preferencia **«Cumpleaños»** (activada por defecto): el día del cumpleaños, una vez y al terminar las horas de silencio, aviso **«Hoy es el cumpleaños de Carmen: 85 años 🎂»**, que abre su vídeo de cumpleaños (si ya está) o su ficha. Si hay varios ese día, un único aviso que los agrupa («Hoy es el cumpleaños de Carmen y Luis 🎂», que abre Inicio).
- **Personas fallecidas**: preferencia separada **«Cumpleaños de quienes ya no están»**, **desactivada por defecto**. Texto: «Hoy Carmen habría cumplido 90 años».
- Quien es esa persona en PhotoTag («Soy yo», [personas](people.md)) no recibe el aviso de su propio cumpleaños; los demás sí.
- Nunca de personas vetadas por el usuario, ni de mascotas salvo con «Incluir mascotas en los cumpleaños».

### Inicio

Tarjeta **«Cumpleaños de hoy»** con la cara de la persona, su edad, tres fotos suyas y el acceso a su vídeo, y **«Próximos cumpleaños»** plegada (los de los `BIRTHDAY_UPCOMING_DAYS` siguientes). Con las mismas preferencias que el aviso.

### Vídeo de cumpleaños

- En la ventana de vídeos automáticos ([vídeos](videos.md)) de la noche anterior (la que termina el día del cumpleaños), el `worker` genera para cada persona que cumple años un vídeo de **paso de los años** con **prioridad** sobre los demás vídeos automáticos de esa noche (cuenta para el máximo por noche):
  - portada «¡Feliz cumpleaños, Carmen!» (o «En recuerdo de Carmen», si ha fallecido);
  - en cada fotograma, la **edad** en lugar del año: «Tenía 2 años», «Tenía unos 30 años» si las precisiones dejan margen, «Tenía meses» si no llega al año (`age_caption`; la vista de foto usa `age_text`, sin el «Tenía»);
  - música de las etiquetas **Alegre** y **Festivo** ([música etiquetada](music-tags.md)), o **Emotivo** en las personas fallecidas; sin canciones con esas etiquetas, la música automática de siempre.
- Requisitos: caras válidas en al menos 3 años distintos, como el resto de vídeos de persona. Sin mascotas.
- Es un vídeo automático más: cuenta para su límite de espacio, sale en «Vídeos nuevos» y en la ficha de la persona. Se **regenera cada año** (las opciones guardan el año) y sustituye al del año anterior; los vídeos automáticos normales de la persona van aparte.
- Se desactivan en Administración → Vídeos («Cumpleaños (la noche anterior)») o con `VIDEO_BIRTHDAY_ENABLED=false`.

### Edades en el resto de vídeos

En los vídeos de persona, opción **«Mostrar la edad»** (activada por defecto, visible si se conoce el nacimiento; también en los automáticos): el rótulo de cada fotograma muestra la edad en lugar del año.

## 3. Quiz

Tipo de pregunta **«Edades»** ([quiz](quiz.md)): «¿Cuántos años tenía Carmen en esta foto?», con 4 opciones de rangos de 5 años («25–29 años»), solo con fotos de fecha de precisión año o mejor, personas con nacimiento de precisión año o mejor y edad conocida dentro de un rango; una pregunta por foto. Mismos puntos que el resto y pleno «Edades».

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `LIFE_DATES_AGE_MODEL` | `true` | Usar el modelo de edad aparente si está disponible |
| `AGE_MODEL_PATH` | `models/age_buckets.onnx` | Modelo de edad aparente (no incluido) |
| `VIDEO_BIRTHDAY_ENABLED` | `true` | Generar vídeos de cumpleaños |
| `BIRTHDAY_UPCOMING_DAYS` | `7` | Días que abarca «Próximos cumpleaños» en Inicio |

## Tests

- Propuestas `person_birth` y `person_death`: creación, votación, aceptación, competencia, administrador, validaciones (fallecimiento antes del nacimiento, fechas futuras, fechas imposibles) y aviso con fotos anteriores al nacimiento; votar desde la ficha y listarlas en Inicio.
- Rango posible de una foto con varias personas y distintas precisiones.
- Edad aparente (con un modelo simulado): estimación combinada, mediana ponderada y una sola vez por cara.
- Sugerencia en el panel de fecha (con y sin edad aparente) y aviso al proponer una fecha incoherente.
- «Fechas incoherentes» en Administración; pista de la galería por década; aviso de progenitor demasiado joven.
- Etiquetas de fechas, edad en la ficha y en «Quién sale».
- Cumpleaños: aviso del día una sola vez tras las horas de silencio, agrupado, sin aviso para uno mismo, vetados ni fallecidos sin su preferencia; tarjeta de Inicio.
- Vídeo de cumpleaños: generado la noche anterior y antes que los demás, con edades y música por etiqueta, una vez al año, desactivable; sin él con menos de 3 años de caras; edades en los rótulos.
- Pregunta de edad en el quiz (diez preguntas con cuatro opciones distintas).
- Revisión visual de la sección «Fechas» de la ficha y de la tarjeta de cumpleaños en 390 px y 1440 px.

## Criterios de aceptación

1. Se puede proponer y votar la fecha de nacimiento de una persona, con día, solo año o década.
2. En una foto sin fecha donde salen personas con nacimiento conocido, el panel de fecha sugiere un año o un rango, con su explicación.
3. Proponer una fecha anterior al nacimiento de alguien que sale en la foto muestra un aviso.
4. El día del cumpleaños de una persona, la familia recibe un aviso y tiene listo un vídeo con sus fotos mostrando su edad en cada una.
5. Los cumpleaños de personas fallecidas solo se avisan a quien lo ha activado.
6. Administración lista las fotos cuya fecha no encaja con las personas que salen.

## Fuera de alcance

- Otras fechas de la vida (bodas, aniversarios) como datos de la persona.
- Felicitar por mensaje o correo fuera de los avisos de PhotoTag.
- Estimar la edad de caras sin persona aceptada.
