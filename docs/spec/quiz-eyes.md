# Minijuegos de ojos: «¿De quién son estos ojos?» y «De pequeño a mayor»

**Amplía:** [quiz](quiz.md) y [color de ojos](eye-color.md), por la malla y el iris.
**Afecta a:**
- `gamification/models.py` (`QuizAttempt.Kind`) y `gamification/services/quiz.py`;
- `templates/gamification/quiz_play.html` (y `_quiz_eyes_stage.html`);
- un servicio nuevo, `scanner/services/eye_crops.py`, con su modelo `EyeCrop` en `catalog`;
- el worker: cada noche y cada hora.

## Objetivo

Dos tipos nuevos de quiz con las mismas reglas generales que los demás: 3 quizzes con puntos al día por tipo y bonificación por quiz perfecto.

1. **«¿De quién son estos ojos?»** (`Kind.EYES`): se ve una franja con **los dos ojos y las cejas** de alguien y hay que elegir **el nombre** entre 4. Las opciones van **sin cara**, porque con cara bastaría con comparar.
2. **«De pequeño a mayor»** (`Kind.EYES_GROWN`): se ven los ojos de **3 personas de pequeñas** y hay que **emparejarlos** con sus ojos **de mayores**, entre 4 franjas de adulto.

En el primero salen mezclados ojos de adulto y de niño, y **los de niño valen más**.

---

## 1. Franjas de ojos (`scanner/services/eye_crops.py`)

### Modelo `EyeCrop`

| Campo | Descripción |
|---|---|
| `face` | `OneToOne` a `Face`, CASCADE |
| `person` | Copia de la persona, para consultar rápido |
| `box` | JSON: las 4 esquinas del recorte (puede ir girado) en píxeles de la foto original |
| `image_key` | Nombre de la franja ya recortada en `THUMBS_DIR/eyes/` (local, como las caras) |
| `width_px` | Ancho de la franja en la foto original |
| `openness` | Apertura media de los dos ojos (apertura / diámetro del iris) |
| `sharpness` | Nitidez de la franja (varianza del laplaciano a 720 px); pesa al sortear qué franja sale |
| `age` | Años de la persona en esa foto, si se saben las dos fechas con 4 años de duda como mucho |
| `is_child` | `age < 12` |
| `usable` | Si vale para el juego |
| `rejected_reason` | Motivo si no vale |
| `version` | Versión del recorte (`eye_crops.VERSION`), para rehacerlas si cambian las reglas |
| `image_version` | `image_version` de la foto cuando se recortó |
| `created_at` | Fecha |

Hay una por cara activa con persona, sea válida o no, para no volver a medir.

### Cómo se recorta

- Con `face_mesh.points_for_face(image, face)` (478 puntos) se toman las **cejas**, el **contorno de los ojos** y el **iris**.
- La franja va **girada** para que los dos ojos queden en horizontal. La línea entre los centros de los iris da el ángulo.
- **Tamaño**, siendo `d` la distancia entre los centros de los iris:
  - de ancho, desde el extremo exterior del ojo izquierdo menos `0,35·d` hasta el del derecho más `0,35·d`;
  - de alto, desde lo más alto de las cejas menos `0,15·d` hasta el párpado inferior más `0,30·d`.
  - Se ajusta a una proporción entre **2,8:1 y 3,4:1**, ampliando por arriba y por abajo o por los lados según haga falta. Si se sale de la foto, se desplaza hacia dentro sin girarla; solo si es más grande que la foto se repite el borde.
- Se guarda a **720 px de ancho** (el alto que dé la proporción), en JPEG de calidad 85, **de la foto original**, nunca de una versión coloreada, porque el color de los ojos podría ser inventado. Si hay una versión **restaurada sin color** del mismo tamaño, se usa esa: la de la IA local (`ai`) y, si no, la clásica (`classic`). Las restauradas con la IA de Google o hechas fuera no se usan, porque pueden haber cambiado los colores.

### Cuándo **no** vale

`usable = False`, con su motivo:

- no hay malla, o se sale de la cara ampliada un 15 % (`no_mesh`);
- cara de perfil: la distancia entre los iris es menor que el 70 % de la esperada, que es el 40 % del ancho de la caja de YuNet (`profile`);
- ancho de la franja en la original **menor de 120 px** (`too_small`);
- algún ojo cerrado o casi cerrado: apertura menor que el 25 % del diámetro del iris, el mismo criterio que en [color de ojos](eye-color.md) (`closed`);
- **gafas de sol u ojos tapados**: la zona del iris es muy oscura y uniforme en los dos ojos (L media < 18 y desviación < 6) o el iris visible de algún ojo ocupa menos del 40 % del círculo (`covered`);
- poco nítida: la nitidez de la cara (`Face.sharpness`) es menor que el percentil 25 de las caras activas del catálogo (`blurry`);
- foto descartada o fuera del catálogo (`discarded`). Si la foto vuelve al catálogo, se recorta otra vez;
- mascotas: **fuera** de estos juegos (`pet`);
- falta el fichero de la foto (`no_image`).

### Cuándo se calculan

- **Por la noche** (4:20), en el worker: las caras activas con persona que no tienen `EyeCrop`, la tienen de una `version` antigua o de otra `image_version` de la foto, como mucho `EYE_CROPS_PER_NIGHT` (500). Cada foto se lee una vez. Las franjas de caras que ya no están activas o se quedaron sin persona se borran.
- **Cambio de persona**: cada hora (sin leer imágenes) la franja toma la persona nueva de su cara y su edad. Si la cara pasa a ser de una mascota, o deja de serlo, la franja se borra y se vuelve a recortar por la noche. Mientras tanto el juego solo usa franjas cuya persona coincide con la de su cara, así que nunca pregunta por la persona antigua.
- **Cambio de recorte** de la foto: sube su `image_version`, así que la franja deja de usarse en el momento y se vuelve a recortar por la noche (el fichero anterior se borra).
- Comando: `python manage.py eye_crops [--all] [--limit N]`.

### Cómo se sirven

**La franja nunca se sirve por un id de cara ni de foto**, porque el id llevaría a la cara completa y destriparía la respuesta.

- La ruta es `/ranking/quiz/<intento>/<pregunta>/eyes/<n>.jpg` (`quiz_eye_strip`): 404 si el intento no es del usuario o la pregunta no ha llegado todavía.
- Lo que hay que servir sale de los datos privados de la pregunta (`crops`).
- Con sesión, como cualquier imagen, y con `Cache-Control: private`.

---

## 2. «¿De quién son estos ojos?» (`Kind.EYES`)

### Fondo de preguntas

- Las `EyeCrop` **válidas** de personas visibles para quien juega: sin vetos (`hiding(user)`), personas activas, no provisionales y que no sean mascotas, con la cara activa y la foto en el catálogo tal como se recortó.
- Se quitan las franjas que **ese usuario ha visto en los últimos `QUIZ_EYES_SEEN_DAYS` días** (60). Se miran los intentos de tipo `eyes` y `eyes_grown` de ese plazo, cuyos datos privados guardan el id de cada franja (`crops`).
- **Disponible** con al menos **8 personas distintas**, con franja válida. Si no llega, la tarjeta muestra «Faltan ojos bien visibles: hay %(have)s personas de %(need)s».

### Preguntas (`_eyes_questions`)

- **10 preguntas, de 10 personas distintas** si las hay. Con 8 o 9 personas, alguna vuelve a salir con otra franja si tiene.
- **Mezcla de edades**: **3 de cada 10** son de niño (`is_child`), si hay. Si hay menos, se rellena con adultas.
- Para cada persona se elige su franja con un sorteo ponderado por nitidez y ancho, para que se vean distintas fotos de la misma persona en otros intentos.
- **Opciones**: 4 **nombres sin cara**, sin nombres repetidos (`_distinct_names`). Las trampas van en este orden:
  1. **familia cercana** de la persona (`kinship.relations_for`): hermanos, padres, hijos, primos, abuelos y nietos, con **franja de ojos válida** (para que sea gente «con ojos en el juego»). El catálogo no guarda el sexo de las personas, así que no se filtra por sexo;
  2. si no llegan a 3, personas de **la misma época**, como `_face_distractors`;
  3. nunca mascotas.
- **Texto**: «¿De quién son estos ojos?». Si es de niño, debajo y en pequeño: «De pequeño».
- **Datos privados** de la pregunta: `answer`, `eye_crop_id`, `crops`, `photo_id` y `reveal` (nombre, edades y fecha para el pie). Están en `PRIVATE_KEYS` y nunca se mandan al navegador antes de responder.

### Puntos

- Cada pregunta guarda `"points"`: **1 de adulto y 2 de niño**.
- `answer()` usa `question.get("points", 1)` en los tipos sin tiempo (los demás tipos siguen dando 1).
- La bonificación por quiz perfecto, la de siempre.

### Al responder: «de los ojos a la foto»

- Al contestar, la franja **se abre** hasta la **foto completa**:
  - una animación de 600 ms que pasa del recorte de los ojos (escalado, girado y recortado a su franja) al encuadre de toda la foto;
  - con `prefers-reduced-motion`, un fundido.
- La foto completa se sirve **solo después de responder** esa pregunta, por una ruta del intento: `/ranking/quiz/<intento>/<pregunta>/photo.jpg` (`quiz_eye_photo`), que da 403 antes. Las caras vetadas por quien juega salen difuminadas, como en el resto del quiz. La ruta de imágenes del quiz (`quiz_image`) no sirve nunca las fotos de estos tipos.
- Debajo, el pie: nombre, «Tenía 7 años» (o «Tenía unos 30 años», con las reglas de edad de siempre) y el año o la década.
- Después, «Siguiente», como en los demás.

---

## 3. «De pequeño a mayor» (`Kind.EYES_GROWN`)

### Fondo

- Personas con **al menos una franja válida de niño** (`age < 12`) **y otra de adulto** (`age ≥ 18`) **de fotos distintas**, separadas por al menos 10 años.
  - Sin fecha de nacimiento no se sabe la edad, así que esas personas no entran. **Este juego anima a completar fechas de nacimiento**, y el mensaje de «Faltan…» lo dice.
- **Disponible** con al menos **6 personas** que cumplan. Si no llega: «Faltan personas con ojos de pequeño y de mayor (y fecha de nacimiento): hay %(have)s de %(need)s».
- Mismo tratamiento de vetos y de franjas vistas hace menos de 60 días.

### Preguntas

- **5 preguntas por quiz** (`QUESTIONS_GROWN = 5`), porque cada una tiene 3 parejas.
- Cada pregunta tiene **3 personas** distintas; entre preguntas del mismo quiz no se repite nadie hasta que han salido todas:
  - **arriba**, sus 3 franjas **de pequeño**, numeradas 1, 2 y 3;
  - **abajo**, **4 franjas de mayor**, con letras A–D: las 3 buenas y **1 trampa** de otra persona con franja de mayor. Si hay más de 12 personas, la trampa se busca primero en la familia cercana de alguna de las tres.
  - Las franjas de mayor van **barajadas** y sin nombre.
- **Mecánica**: la de emparejar del quiz de emojis. El jugador asigna a cada franja de pequeño (1, 2, 3) una de las de mayor, y `answer` es la lista de índices correctos:
  - se toca una franja de pequeño y luego una de mayor, que se marca con el mismo número (la siguiente de pequeño sin pareja queda elegida, así que bastan tres toques);
  - en escritorio, también se puede arrastrar una de pequeño sobre una de mayor;
  - debajo, un `<select>` por cada franja de pequeño («De mayor A…D») guarda las parejas y sirve también por sí solo (teclado y lectores de pantalla).
  
  Se reutiliza la validación (`_checked_option` con lista) del tipo `emojis`. Las opciones, en vez de nombres, son **imágenes**: un campo `image` con el número de la franja, servido por la ruta del intento.
- **Texto**: «Relaciona cada mirada de pequeño con la de mayor».
- **Puntos**: **1 por pareja acertada** (hasta 3 por pregunta), aunque otras fallen. La pregunta cuenta como acertada solo con las 3, y el quiz es **perfecto** si se aciertan todas las parejas de todas las preguntas.
- **Al responder**: cada pareja con su franja de pequeño y la de mayor buena, el nombre y las dos edades («María · 6 años → 34 años»), en verde si se acertó y en rojo con «Elegiste la B; era la C» si no.

---

## 4. Página del quiz

- Dos tarjetas nuevas en `ORDER`, después de `Kind.HIDDEN` y antes de `Kind.NICKNAMES`:

  | Tipo | Etiqueta | Pista | Icono |
  |---|---|---|---|
  | `EYES` | «¿De quién son estos ojos?» | «Solo se ven los ojos. Los de pequeño valen el doble.» | `visibility` |
  | `EYES_GROWN` | «De pequeño a mayor» | «Empareja cada mirada de pequeño con la de mayor.» | `compare` |

- Las franjas se muestran a todo el ancho disponible, como mucho 720 px, con esquinas de 16 px y sin recortar la proporción.
- En «De pequeño a mayor», en móvil, las 3 de pequeño van apiladas arriba y las 4 de mayor debajo, con números grandes y fáciles de tocar (≥ 44 px). En escritorio, las franjas a la izquierda (las de mayor en dos columnas) y los emparejamientos a la derecha.

## 5. Variables

| Variable | Servicio | Por defecto |
|---|---|---|
| `EYE_CROPS_PER_NIGHT` | worker | `500` |
| `QUIZ_EYES_SEEN_DAYS` | web | `60` |

## Textos

| Español | Inglés |
|---|---|
| ¿De quién son estos ojos? | Whose eyes are these? |
| De pequeño a mayor | From little to grown-up |
| De pequeño | As a child |
| Relaciona cada mirada de pequeño con la de mayor | Match each child's eyes with the grown-up's |

Y los mensajes de «Faltan…».

## Pruebas

- `tests/scanner/test_eye_crops.py`, con imágenes sintéticas y la malla simulada: franja girada a horizontal y con la proporción, desplazada dentro de la foto; ojos cerrados, gafas de sol, franjas pequeñas, borrosas, perfiles y mascotas; la original o una restaurada sin color, nunca una coloreada; un cambio de persona actualiza la franja y un cambio de recorte la rehace.
- `tests/gamification/test_quiz_eyes.py`: rutas de la franja y de la foto (dueño, 403 antes de responder), nada privado en la página, 10 personas con 3 de niño, trampas de la familia, 2 y 1 puntos, vetos y franjas vistas; en «De pequeño a mayor», el fondo de 10 años y fotos distintas, 5 preguntas de 3 parejas y 1 trampa, puntos por pareja y perfecto solo con todo, y el mensaje que habla de las fechas de nacimiento.
