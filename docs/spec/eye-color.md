# Color de ojos fiel en las versiones coloreadas

**Amplía:** [coloreado](colorize.md), [IA de Google](ai-editing-gemini.md), [versiones externas](external-versions.md), [personas](people.md)
**Solo administradores** en todo lo que se ve (ficha, herramienta, módulo). Todas las vistas llevan `@admin_required` y todas las imágenes se sirven con sesión, como siempre.

## Problema

Al colorear una foto en blanco y negro o sepia, el motor **se inventa el color de los ojos**: le pone ojos azules a quien los tiene marrones, o al revés. El blanco y negro no guarda el color. Lo que sí sabemos es **cómo tiene los ojos cada persona** gracias a sus fotos en color, sobre todo las más recientes.

## Idea

1. **Una referencia de color de ojos por persona**, medida automáticamente en sus fotos originales **en color**, con prioridad para las más recientes. También se puede fijar a mano.
2. **Una corrección local y gratuita, solo cuando un administrador la pide** (con la herramienta «Ojos» de una foto o con un lote del módulo): en cada cara con persona asignada se localiza el iris y se le pone el color de la referencia y, si es más claro que ella, se **oscurece hacia su luminosidad**. Se escala, no se pinta plano, así que la textura y los brillos del iris se conservan; y nunca se aclara.
3. Sirve para **cualquier** versión coloreada, sea cual sea el motor: Gemini, los motores locales y las versiones subidas desde fuera. No depende de las instrucciones que se le den al modelo, por lo que **las instrucciones de Gemini no cambian**. **Nunca se aplica sola**: al guardar una versión coloreada, los ojos quedan como los dejó el motor, y ninguna tarea nocturna los corrige.
4. **Una herramienta «Ojos» en la foto** para corregir a mano cada cara, y un **módulo en Administración** para las referencias y las correcciones por lotes (apartados 6 y 7).

Todo se hace en el worker, con CPU y con modelos que ya tenemos. **No cuesta nada.**

---

## 1. Localizar el iris

Ya tenemos **MediaPipe Face Mesh V2** (`face_landmarks.onnx`, 478 puntos). Sus puntos **468–477 son los dos iris**: el centro y cuatro puntos del borde de cada uno. También incluye el contorno de los párpados.

- El modelo vive en un servicio común, **`scanner/services/face_mesh.py`**, que usan los vídeos (`videos/services/mesh.py`, con fotogramas ya alineados a la plantilla) y las fotos. `points_for_face(image, face)` construye el recorte de 256×256 a partir de los **dos ojos de YuNet** (`Face.landmarks`), con el criterio de `CROP_EYES` y `CROP_DOWN` y **girado con la línea de los ojos** (una cabeza inclinada se ve recta), y devuelve los 478 puntos en píxeles de la foto, o `None`.
- La misma malla recorta cada noche las franjas de ojos de los [minijuegos de ojos](quiz-eyes.md) (`scanner/services/eye_crops.py`), con el mismo criterio de ojo cerrado (apertura menor que el 25 % del diámetro del iris).
- El modelo solo está en el `worker` (carpeta de modelos del NAS): `web` nunca ejecuta la malla. Los recortes de ojos que sirve `web` se encuadran con los dos ojos de YuNet.
- **Máscara del iris de cada ojo**:
  - un círculo con el centro y el radio medio de sus 4 puntos de borde;
  - intersectado con el **polígono de la apertura del ojo** (contorno de los párpados), para no teñir párpado ni pestañas;
  - quitando la **pupila** (círculo de 0,3 del radio);
  - quitando los **brillos**: píxeles con L por encima del percentil 95 del iris;
  - con un difuminado de 1 px en el borde.
- **Se descarta el ojo** si:
  - el radio del iris es menor de `EYE_MIN_IRIS_PX` (3 px), porque ahí no se aprecia el color;
  - la apertura del ojo es menor que el 25 % del diámetro del iris (ojo cerrado o guiñado);
  - el iris visible ocupa menos del 40 % del círculo;
  - la malla no aparece, o se sale de la caja de la cara (ampliada un 15 %).

## 2. Referencia de cada persona

### Modelo de datos

**`PersonEyeColor`** (uno por persona):

| Campo | Descripción |
|---|---|
| `person` | OneToOne |
| `l`, `a`, `b` | Color de referencia en Lab de OpenCV (0–255) |
| `label` | Nombre aproximado: `dark_brown` «Marrón oscuro», `brown` «Marrón», `hazel` «Avellana», `green` «Verde», `blue` «Azul», `gray` «Gris» |
| `source` | `auto` o `manual` |
| `samples` | Cuántas caras se usaron (en `auto`) |
| `spread` | Dispersión del color de las muestras (en `auto`) |
| `confident` | Si es fiable para corregir (ver abajo) |
| `disabled` | «No corregir los ojos de esta persona» |
| `auto` | El último cálculo automático, guardado también mientras se usa uno `manual` («Volver al automático») |
| `updated_at` | Última actualización |

**`EyeSample`** (una por cara medida, también si se descarta, para no volver a medirla):

| Campo | Descripción |
|---|---|
| `face` | La cara medida (OneToOne, CASCADE) |
| `person` | La persona de la cara al medirla: si la cara pasa a otra persona, se mide de nuevo y se recalculan las dos |
| `l`, `a`, `b` | Color medido, ya corregido de dominante |
| `weight` | Peso de la muestra |
| `radius` | Radio del iris (el mayor de los dos ojos), en píxeles |
| `taken_on` | Fecha de la foto, si se conoce |
| `eyes_box` | Recuadro de los dos ojos en la foto, para los recortes de la ficha |
| `image_version` | La de la foto al medirla: si la foto se gira o recorta, se mide de nuevo |
| `rejected_reason` | Motivo de descarte, para depurar |
| `note` | `eyes_differ` si los dos ojos eran muy distintos |

### Qué fotos sirven de muestra

- Solo caras con estado `active`, persona asignada (no mascotas) y foto visible con **`color_mode = color`**. Siempre **el original** de la foto, nunca una versión coloreada: si no, la IA acabaría enseñándose a sí misma.
- Con la apertura del ojo y el tamaño de iris suficientes: radio de al menos **`EYE_SAMPLE_MIN_IRIS_PX` (6 px)**, más exigente que para corregir.
- **No de bebés**: si la persona tiene fecha de nacimiento y la foto tiene fecha, nada de menos de 3 años, porque los ojos de los bebés todavía cambian de color.

### Cómo se mide una cara

1. **Corrección de dominante con el blanco del ojo.** Dentro de la apertura del ojo y fuera del iris, los píxeles de la esclerótica, quitando el 20 % más oscuro (sombra de párpados) y los brillos, deberían ser neutros; la **pupila** (su mitad más oscura) debería ser negra. Con esos dos puntos se calcula, por canal, la corrección que los deja neutros, y se aplica a los píxeles del iris antes de medirlos. Así se quitan tanto las dominantes que tiñen por igual (las de los carretes de los 70 y 80) como las de las copias desvaídas, que escalan cada canal. Si la pupila no sirve (ojos rojos, reflejos), solo con el blanco. Si hay menos de 15 píxeles de esclerótica, se usa la dominante de toda la foto (gris medio) con la mitad de peso.
2. **Color del iris**: la mediana de L, a y b de los dos ojos (máscara del apartado 1), sin la dominante. Si los dos ojos difieren mucho (ΔE > 15), se queda el de mayor iris y se anota.
3. **Ojos rojos**: si la pupila tiene a > 165, el flash los ha puesto rojos. Se amplía la máscara de la pupila a 0,45 del radio y, si aun así el iris tiene a > 160, la muestra se descarta.

Las distancias de color (ΔE) usan L en unidades CIE (L·100/255) y a y b tal cual.

### Cómo se calcula la referencia

- **Peso de cada muestra** = radio del iris × nitidez de la cara (`Face.sharpness` / 300, entre 0,2 y 1; 0,5 si no se conoce) × **recencia** × peso de la dominante. La recencia es 1 para fotos de los últimos 15 años y baja de forma lineal hasta 0,3 en las de hace 50 o más. Sin fecha, 0,5. Las fotos recientes mandan, pero no son las únicas.
- **Referencia** = mediana ponderada de L, a y b de las muestras válidas, quitando antes las que se alejan de la mediana más de 2,5 desviaciones (ΔE, estimadas de forma robusta con la mediana de las distancias) y nunca las que están a menos de ΔE 6.
- **`confident`** si hay **≥ 3 muestras** válidas con `spread` (ΔE medio a la referencia) **≤ 8**, o **1–2 muestras** con iris de radio ≥ 10 px y fotos de los últimos 15 años.
- `label` se elige por el tono y la luminosidad, con umbrales en un único sitio (`EYE_LABELS`), y solo sirve para mostrarlo.
- **Cuándo se recalcula**: por la noche, en el worker, para las personas con caras nuevas o reasignadas en fotos en color desde la última vez, y con el comando del apartado 5. Las de `source = manual` no se recalculan (solo su valor `auto`), pero sus muestras se siguen midiendo.

### Fijarla a mano (administradores)

En la ficha de la persona, sección **«Color de ojos»**, solo para administradores (no en las mascotas):

- Se muestra una muestra de color redonda, la etiqueta («Marrón») y «Calculado con 7 fotos» (o «Elegido a mano»). Debajo, los **recortes de los ojos** usados (como mucho 8, los de más peso), servidos con sesión como cualquier imagen. Al tocar uno se va a su foto.
- **«Cambiar»** abre seis colores predefinidos, uno por etiqueta, con su Lab en `EYE_PRESETS`. Al elegir uno se guarda como `manual` y siempre `confident`. Con **«Volver al automático»** se recupera el cálculo.
- Una casilla **«No corregir el color de ojos de esta persona»** (`disabled`), que se guarda al marcarla.
- Sin referencia: «Aún no hay fotos en color donde se le vean bien los ojos», con «Elegir a mano».

## 3. Cómo se corrige una versión

`scanner/services/eye_color.py`, función `fix(image, targets) -> (image, report)`; `catalog/services/eye_colors.py` prepara qué poner en cada cara (`targets`) con la base de datos:

- Por cada cara `active` de la foto con persona que tenga referencia `confident` y no esté `disabled`, y que **no sea un bebé** (menos de 2 años en esa foto, si se sabe):
  - Las coordenadas de las caras se refieren al original. La versión coloreada ya está alineada y tiene su mismo tamaño (`framing.align`), así que valen tal cual (si no, se escalan).
  - Se localiza el iris **en la versión coloreada** y se calcula la máscara (apartado 1).
  - En Lab, dentro de la máscara:
    - **L se acerca a la de la referencia** si el iris es más claro que ella: cada píxel se multiplica por `g = max(L_ref / L_mediana, 0,35)`, así que se conserva la textura y como mucho se oscurece un 65 %. Con una intensidad menor del 100 %, solo parte del camino: `1 − intensidad × (1 − g)`. **Nunca se aclara**: un iris más oscuro que la referencia conserva su L. Los brillos y la pupila conservan su luz.
    - a y b pasan a ser los de la referencia, **escalados según la luminosidad** (ya corregida) de cada píxel: `croma = croma_ref × clamp(L / L_ref, 0.4, 1.2)`. Las zonas oscuras del iris quedan menos saturadas, como en la realidad.
    - **Dónde se aplica**: el círculo del iris menos lo que conserva su luz. Lo «claro» es lo que tiene L más de 35 por encima de la mediana del iris. Conservan su luz:
      - el blanco del ojo cuando el círculo se sale del iris: las zonas claras que tocan el borde del círculo;
      - los brillos reales: zonas claras del interior que llegan a L 140 (en 8 bits). Una mota algo más clara del iris no es un brillo y se oscurece con el resto, conservando su textura;
      - la pupila, solo donde es más oscura que el iris, porque es el negro con el que se mide la dominante. Si la malla la coloca algo desplazada, el iris que cae debajo se cambia igualmente.

      Dentro, el cambio es completo, así que no queda un anillo más claro en el borde ni motas claras; hacia fuera se difumina en proporción al tamaño del iris (σ = 0,12 × radio, mínimo 0,8 px), para que el borde no quede escalonado. Lo protegido no se difumina: su propio borde ya está en la foto.
  - Si en un ojo el iris que dejó el motor ya está a menos de ΔE 6 de lo que se pondría (contando L, a y b), no se toca.

Por qué L también: lo que hace que unos ojos se vean claros u oscuros es sobre todo la luminosidad. Con solo a y b, unos ojos marrón oscuro que el motor dejó claros seguían viéndose gris azulado (comprobado en el NAS con `eye_colors --debug`).
- Las caras sin persona, sin referencia fiable o descartadas **se dejan como las dejó el motor**.
- `report` es una lista por cara: `face_id`, `person_id`, `applied` (`true`/`false`), `reason` (`no_reference`, `not_confident`, `disabled`, `baby`, `too_small`, `closed`, `no_mesh`, `already_close`, y de la herramienta `skipped`), el ΔE corregido, `mode` (`reference`, `color` o `skip`), `lab` (el color que se usó), `manual` y, si se marcaron, `intensity` y `circles`.

### Cuándo se aplica

- **Solo a mano**: con la herramienta «Ojos» de la foto (apartado 6), con un lote lanzado desde el módulo de Administración (apartado 7) o con `eye_colors --fix-existing` (apartado 5). Siempre lo hace el worker, con un `EyeFixJob`.
- **Nunca al guardar** una versión coloreada (`colorize_jobs._save_variant`), ni las de los motores ni las guardadas desde `web` (subidas desde fuera, pruebas de Gemini guardadas como versión): se guardan tal como llegan. Se quitó la corrección automática porque en algunas fotos hacía cosas raras; ahora el administrador decide en qué fotos se usa.
- **No** en las versiones restauradas (siguen en blanco y negro o sepia).
- Si la corrección falla por cualquier excepción, la versión se queda como estaba y el error queda en el trabajo (`EyeFixJob.error`) y en el log.

### Guardar el original del motor

- `PhotoVariant.raw_key`: la imagen **tal como la dio el motor**, antes de corregir los ojos. Solo se guarda si se aplicó alguna corrección. Se almacena con `variant_storage`, como las demás, y se borra con la versión.
- `options["eye_fix"] = report` y `options["eye_fix_version"] = 3` (la versión 2 oscurece también el iris; la 3 respeta el blanco del ojo, los brillos y la pupila, y difumina el borde hacia fuera; la 4 oscurece también las motas claras del iris). Las versiones corregidas con un método anterior cuentan como «por corregir» (salvo las caras ajustadas a mano) y se vuelven a corregir desde `raw_key`, solo si se lanza un lote o se usa la herramienta.
- Si la referencia de una persona cambia (ΔE > 5 respecto a la que se usó, que va en `report`), las versiones afectadas cuentan como «por corregir» en el módulo, pero **no se corrigen solas**: se vuelven a corregir **desde `raw_key`** solo si se lanza un lote o se usa la herramienta. Nunca se corrige sobre algo ya corregido.
- La tarea nocturna solo **mide** las caras nuevas y recalcula las referencias (apartado 2), y limpia las vistas previas; no cambia ninguna imagen.

### En la vista de la foto

En la información de la versión coloreada (donde ya salen el motor y la fecha), solo para administradores: «Ojos ajustados: Mamá, Aly» (nombres visibles) y un botón **«Ver sin ajustar»**, que alterna en el visor entre la versión corregida y `raw_key` («Ver ajustada» para volver). El resto de usuarios ven simplemente la versión corregida.

## 4. Variables

| Variable | Servicio | Por defecto | Qué es |
|---|---|---|---|
| `EYE_MIN_IRIS_PX` | worker | `3` | Radio mínimo del iris para corregir |
| `EYE_SAMPLE_MIN_IRIS_PX` | worker | `6` | Radio mínimo del iris para medir |
| `EYE_FIX_POLL_SECONDS` | worker | `5` | Cada cuánto mira el worker los trabajos de la herramienta |
| `EYE_FIX_BATCH_CHUNK` | worker | `20` | Versiones de un lote por vuelta |

## 5. Las que ya tienes coloreadas

Comando `python manage.py eye_colors` en el `worker`:

- `--measure`: mide todas las caras válidas que faltan y recalcula las referencias. Saca un resumen por persona: etiqueta, muestras, `confident`.
- `--fix-existing [--dry-run] [--person ID] [--limit N]`: vuelve a corregir las versiones coloreadas por corregir. Como no tienen `raw_key`, la primera vez se guarda la imagen actual como `raw_key` y se corrige a partir de ella. `--dry-run` solo cuenta cuántas versiones y caras se cambiarían, y cuántas se saltan y por qué.
- `--report PERSONA ruta.jpg` (id o nombre): hoja de contacto con los recortes de ojos medidos, su color corregido de dominante y la referencia final. Sirve para revisar a ojo antes de corregir en masa.
- `--debug VERSIÓN ruta.png`: lo que la corrección haría en los ojos de una versión, sin guardar nada. Imagen con cada ojo antes, después y su máscara (círculo del iris en rojo, más verde cuanto más cambia el píxel), y por cada ojo su radio, los píxeles que cambian (y cuántos caen fuera del círculo), los que conservan su luz y el Lab de antes y de después de los que cambian.

- `--undo-all [--dry-run]`: **quita todas las correcciones de ojos hechas hasta ahora**. Primero descarta los trabajos abiertos de la herramienta y cancela los lotes en marcha; después devuelve cada versión con `raw_key` a la imagen del motor, igual que «Quitar ajustes» (la marca `eye_fix_removed`, así que no vuelve a salir como «por corregir»). `--dry-run` solo dice cuántas versiones se devolverían.

Orden recomendado: `--measure`, después `--report` de 2 o 3 personas que conozcas bien, después `--fix-existing --dry-run` y, por último, `--fix-existing`. Lo mismo se puede hacer desde el módulo de Administración (apartado 7).

---

## 6. Herramienta «Ojos» en la foto

### Dónde

- En «Editar», si la foto tiene **versión coloreada**, los administradores la abren desde **«Mejorar ▾» → «Ajustar el color de los ojos»** (icono `visibility`), en escritorio y en móvil. Viendo la versión coloreada en la edición, también con «Ojos» en su panel. La barra de «Ver» ya no lo tiene.
- Si la foto no tiene caras con ojos localizables, el botón aparece igualmente. Al abrirlo, lo explica y ofrece el modo manual (ver «Si no se encuentra el ojo»).

### La hoja

Se abre en un `<dialog>`: hoja inferior en móvil y centrada y ancha en escritorio, que es donde se usará sobre todo. Una **fila por cara** con persona o sin ella, ordenadas de izquierda a derecha en la foto. Cada fila tiene:

- **Recorte ampliado de los ojos**, a 3× y con ancho mínimo de 240 px, en dos versiones: **«Antes»** (`raw_key`, o la versión actual si nunca se corrigió) y **«Después»** (la vista previa, o la versión actual).
- **Nombre** de la persona, o «Sin identificar» con el enlace «Asignar persona», que abre lo de siempre.
- **El color**, con una de estas opciones:
  - **«Su color»**, solo si la persona tiene referencia `confident`. Muestra la muestra de color redonda, la etiqueta («Marrón») y «Calculado con 7 fotos», con enlace a la sección «Color de ojos» de su ficha. **Es la opción marcada por defecto** cuando existe.
  - **«Elegir color»**, siempre disponible:
    - seis colores predefinidos (`EYE_PRESETS`);
    - un `<input type="color">` para cualquier otro;
    - en navegadores que lo permitan (Chrome y Edge de escritorio), **«Cuentagotas»** con la API `EyeDropper`, para coger el color de cualquier sitio de la pantalla, por ejemplo de otra foto abierta en otra pestaña. Donde no existe, el botón no aparece.
    
    Solo cuentan el tono y la saturación del color elegido: la luminosidad la sigue poniendo la foto (ver «Cómo se aplica un color elegido»).
  - **«No tocar»**: esa cara se queda como esté.
- Con «Elegir color» en una cara **con persona**, aparece la casilla **«Guardar como color de ojos de <nombre>»**:
  - si la persona **no tiene** referencia, va marcada por defecto;
  - si **la tiene**, va desmarcada (corregir esta foto no cambia lo que se midió en las demás).
  
  Si se guarda, la referencia pasa a `manual`, igual que desde la ficha.
- Una caja de **intensidad** (deslizador del 50 % al 120 %, por defecto 100 %) multiplica la saturación aplicada. Sirve para fotos muy apagadas o muy saturadas.

Pie de la hoja:

- **«Ver cómo queda»**: encarga la vista previa.
- **«Aplicar»**: solo se activa cuando hay vista previa y no ha cambiado nada desde entonces.
- **«Quitar ajustes»**: vuelve a `raw_key` y borra `eye_fix`. Solo aparece si la versión tiene alguna corrección.
- **«Cerrar»**: si hay una vista previa sin aplicar, pide confirmación.

### Cómo se aplica un color elegido

El color del selector (sRGB) se pasa a Lab de OpenCV. a y b se usan **como referencia** de esa cara, con el mismo escalado por luminosidad del documento base (`croma = croma_ref × clamp(L / L_ref, 0.4, 1.2)`). `L_ref` es la L del color elegido, limitada a 30–70 para que un color casi negro o casi blanco no deje el iris gris. **L de la foto no se toca nunca.**

### Si no se encuentra el ojo

Si la malla no localiza el iris (cara pequeña, borrosa o de perfil), la fila lo dice («No se localizan los ojos automáticamente») y ofrece **«Marcar a mano»**:

- en el recorte ampliado se toca o se hace clic en el centro de cada iris;
- un círculo de radio ajustable (deslizador, con valor inicial 0,2 × la distancia entre los ojos de YuNet) marca el iris;
- se puede marcar uno o los dos.

La máscara es ese círculo, sin la pupila y sin los brillos, como en el documento base, pero **sin recortar por los párpados**, porque no hay malla. Las coordenadas se guardan en píxeles de la foto. Esto también sirve en una cara cuya malla salió mal: en cualquier fila hay un enlace **«Marcar a mano»**.

### Trabajo en el worker

`EyeFixJob`:

| Campo | Descripción |
|---|---|
| `variant` | La versión coloreada (FK, CASCADE) |
| `batch` | FK a `EyeFixBatch`, nula si viene de la herramienta |
| `faces` | JSON. Por cara: `face_id`, `mode` (`reference`, `color` o `skip`), `lab` (si es `color`), `intensity` y `circles` (si se marcó a mano) |
| `save_reference` | JSON con las personas cuya referencia hay que guardar como `manual` al aplicar |
| `status` | `queued`, `running`, `preview`, `applied`, `discarded` o `failed` |
| `preview_key` | Vista previa, en el almacenamiento temporal de versiones |
| `report` | Igual que `options["eye_fix"]` |
| `error` | Mensaje si falla |
| `created_by` | Quién lo encargó |
| `created_at`, `finished_at` | Fechas |

- **«Ver cómo queda»** crea un trabajo `queued`. El worker lo coge, corrige **siempre a partir de `raw_key`** (o de la imagen actual si no hay `raw_key`), guarda la vista previa y lo pasa a `preview`.
- La hoja consulta el estado con HTMX cada 2 s: «En cola…», «Calculando…» y, al final, el «Después» de cada fila.
- **Rapidez**: el worker revisa los `EyeFixJob` de la herramienta **al menos cada `EYE_FIX_POLL_SECONDS` (5 s)** entre otras tareas. Es una consulta ligera, y el trabajo son milisegundos por cara. Si el worker está en una tarea larga (un coloreado local, por ejemplo), la hoja dice «El NAS está ocupado con otra tarea; esto saldrá en cuanto termine».
- **«Aplicar»** marca el trabajo para aplicar. El worker, que es el único que escribe en el almacenamiento de fotos:
  - guarda `raw_key` si no existía;
  - sustituye la imagen de la versión por la vista previa y regenera sus miniaturas;
  - actualiza `options["eye_fix"]`, que ahora incluye `mode` y `lab` por cara;
  - guarda las referencias `manual` pedidas;
  - pasa el trabajo a `applied`.
  
  En la hoja se ve «Aplicando…» y luego se recarga la foto.
- Las vistas previas que no se aplican se borran a las 24 h (`discarded`), en la limpieza nocturna.
- Solo puede haber **un trabajo abierto por versión**: uno nuevo descarta el anterior.

### Lo que respetan los lotes

- Una cara corregida **a mano** (`mode = color` o con `circles`) queda marcada como `manual` en `eye_fix`. **Los lotes no la vuelven a tocar**, aunque cambie la referencia de la persona. Solo la herramienta, o «Rehacer también las ajustadas a mano» en un lote (ver más abajo), pueden cambiarla.
- Si una cara se corrigió con «Su color» desde la herramienta, la referencia sigue mandando: si cambia, la versión vuelve a contar como «por corregir» y un lote la corrige de nuevo.

---

## 7. Módulo «Color de ojos» en Administración

### Entrada

En el bloque **Imagen e IA** del inicio de Administración, una fila nueva **«Color de ojos»** (icono `visibility`). Su dato muestra «N versiones por corregir» o, si no hay ninguna, «Todo al día». **No** hay chip en «Requiere atención»: como la corrección solo se hace a mano, las versiones sin corregir no son una tarea pendiente. Ruta: `/admin/eye-color/`.

### Pantalla

**1. Resumen** (tarjetas en fila; en móvil, en rejilla de 2):

- Personas con color **fiable**, **poco fiable**, **elegido a mano**, **sin fotos en color** y **desactivadas**.
- Versiones coloreadas: **total**, **corregidas**, **por corregir** y **sin nada que corregir**.

Una versión está **por corregir** si alguna de sus caras tiene persona con referencia `confident`, no está desactivada, y nunca se corrigió o se corrigió con una referencia que ha cambiado. Un servicio único, `eye_color.pending_variants()`, lo calcula para todo el módulo.

**2. Personas**: una tabla en escritorio, que en móvil pasa a ser una lista de tarjetas. Columnas:

- cara y nombre;
- muestra de color y etiqueta;
- origen: «Automático · 7 fotos» o «A mano»;
- estado, como chip: «Fiable», «Poco fiable», «Sin fotos en color» o «Desactivado»;
- versiones afectadas.

Filtros por estado y buscador por nombre. Acciones de cada fila:

- **«Ver muestras»**: va a la sección «Color de ojos» de su ficha.
- **«Elegir color»**: el mismo selector de la herramienta, en una ventana pequeña; guarda la referencia como `manual`.
- **«Volver al automático»**, solo si es manual.

Por defecto se ordenan primero las personas **«Poco fiable»** con más versiones afectadas, que son las que más ganan si se revisan a mano.

**3. Lanzar una corrección** (tarjeta con formulario):

- **Qué**:
  - «Todas las versiones por corregir» (por defecto);
  - «De estas personas» (chips con autocompletado);
  - «De este evento» (selector);
  - «Las fotos seleccionadas en la galería» (si se llega desde la selección múltiple de la galería con «Corregir ojos», que es una acción nueva para administradores en la barra de selección).
- **Opciones**:
  - «Rehacer también las ya corregidas» (desmarcada): vuelve a corregir desde `raw_key` todas las del alcance, no solo las pendientes;
  - «Rehacer también las ajustadas a mano» (desmarcada, y solo se activa con la anterior), con el aviso «Se perderán los colores elegidos a mano en esas fotos».
- **«Calcular»**: muestra cuántas versiones y caras se tocarían, y cuántas caras se saltan y por qué (sin referencia, poco fiable, ojo pequeño, ojo cerrado…). No cambia nada.
- **«Lanzar»**: crea el lote. Mientras hay uno en marcha, el botón se cambia por el progreso.
- **«Medir de nuevo todas las caras»**, debajo, como enlace secundario: es lo mismo que `eye_colors --measure`, en segundo plano, y avisa al terminar.

**4. Lotes** (el actual arriba y los anteriores debajo, los últimos 10):

- **Lote en marcha**: barra de progreso «142 de 380 versiones» y **«Pausar»**, **«Reanudar»** y **«Cancelar»**. Lo ya corregido se queda.
- **Lote terminado**: fecha, quién lo lanzó, alcance, versiones corregidas, caras cambiadas, caras saltadas y errores, y **«Revisar»**.

**«Revisar»** abre la revisión del lote:

- Una rejilla de **parejas antes y después** de los recortes de ojos (no de la foto entera, para ver el cambio de un vistazo), con el nombre debajo.
- Arriba, un filtro **«Cambios grandes primero»** (ordena por ΔE corregido, de mayor a menor), activo por defecto, y otro por persona.
- En cada pareja:
  - **«Abrir»** lleva a la foto con la herramienta «Ojos» abierta, para ajustarla a mano;
  - **«Deshacer»** devuelve esa versión a `raw_key` (lo hace el worker, como «Quitar ajustes»).
- **«Deshacer todo el lote»** (con confirmación) devuelve a su estado anterior **todas** las versiones de ese lote. Sirve si una referencia estaba mal.

### Modelo y worker

`EyeFixBatch`:

| Campo | Descripción |
|---|---|
| `scope` | JSON: tipo, personas, evento o fotos |
| `options` | JSON: rehacer las corregidas o también las manuales |
| `status` | `queued`, `running`, `paused`, `done`, `cancelled` o `failed` |
| `total`, `done_count`, `changed_faces`, `skipped_faces`, `errors` | Contadores |
| `created_by` | Quién lo lanzó |
| `created_at`, `finished_at` | Fechas |

- El lote calcula sus versiones al empezar y crea un `EyeFixJob` por versión, con `batch` puesto. En lote, los trabajos **se aplican directamente**, sin vista previa. Como queda `raw_key`, todo se puede deshacer.
- Para deshacer, cada trabajo guarda en `report` la imagen anterior: `previous_key`, solo si la versión ya estaba corregida antes del lote. Así, «Deshacer» devuelve justo el estado previo y no siempre `raw_key`.
- El worker procesa **`EYE_FIX_BATCH_CHUNK` (20) versiones por vuelta**, intercaladas con el resto de tareas. Los trabajos de la herramienta van siempre por delante de los del lote.
- Solo puede haber **un lote en marcha** a la vez.
- Al terminar, el lote envía una notificación a quien lo lanzó: «Corrección de ojos terminada: 380 fotos, 512 caras ajustadas, 41 saltadas. Revísalas» (enlace a la revisión).
- Ningún lote se crea solo: la tarea nocturna ya no vuelve a corregir las versiones cuando cambia una referencia.

### Cómo está hecho

- **`EyeFixJob`** lleva además `action` (`fix`, `remove` para «Quitar ajustes», `undo` para «Deshacer» una versión), `apply_directly` (lotes y versiones guardadas desde `web`) y `apply_requested` («Aplicar» de la herramienta). El worker es el único que escribe imágenes.
- «Medir de nuevo todas las caras» crea un **`EyeMeasureRun`**; el worker lo hace y avisa a quien lo pidió.
- Los avisos (lote terminado, medición terminada) son del tipo «Para revisar».
- Las imágenes previas a un lote (`previous_key`) se guardan para los 10 últimos lotes; las de lotes más antiguos se borran en la limpieza nocturna, que también descarta las vistas previas de más de 24 h.
- «Quitar ajustes» deja la versión como la dejó el motor y la marca (`eye_fix_removed`) para que no vuelva a aparecer como «por corregir»; un lote con «Rehacer también las ya corregidas» sí la incluye.

## Pruebas

- **Máscara**, con un ojo sintético (círculo de color sobre fondo blanco, párpados dibujados): cubre el iris y excluye la pupila, los brillos y el párpado. Un ojo cerrado, un iris pequeño o una malla fuera de la cara se descartan.
- **Dominante**: un ojo marrón con una dominante naranja (sumada o por canal) añadida a toda la imagen se mide como marrón (ΔE < 5 respecto al real).
- **Referencia**: la mediana ponderada da más peso a las recientes; se descarta lo que se aleja mucho; se respetan las reglas de `confident`; una referencia `manual` no se recalcula; no hay muestras de bebés ni de versiones coloreadas; una pupila roja descarta la muestra.
- **Corrección**: un iris claro se oscurece hacia la L de la referencia conservando su textura y sus brillos, con el límite del 65 % y la intensidad; uno más oscuro no se aclara; nada cambia fuera de la máscara; el mismo tono pero mucho más claro no cuenta como «ya se parecía»; una cara sin persona, sin referencia o `disabled` no cambia; un ojo ya cercano a la referencia no se toca; una excepción guarda la versión sin corregir.
- **Integración**: `_save_variant` con un motor simulado no toca los ojos ni crea trabajos, tampoco con las versiones guardadas desde `web`; corregida a mano, guarda `raw_key` y `eye_fix`; las versiones restauradas no se corrigen; con una referencia que cambia, la tarea nocturna no corrige nada y un lote vuelve a corregir desde `raw_key`; `eye_colors --undo-all` devuelve todas las versiones a la imagen del motor y descarta los trabajos abiertos.
- **Malla**: `mesh.py` da los mismos puntos que antes con el servicio común; con el retrato de prueba, los iris salen junto a los ojos de YuNet, también con la cabeza inclinada.
- **Permisos**: un usuario no administrador no ve «Ojos» y recibe 403 en todas las rutas del módulo, de la hoja y de las imágenes; sin sesión, al login.
- **Herramienta**: vista previa y «Aplicar» (con `raw_key`, imagen, miniaturas, `eye_fix` y referencia `manual` si se pidió); «Quitar ajustes»; un trabajo nuevo descarta el anterior; las vistas previas se limpian a las 24 h; un color del selector, la intensidad y los círculos a mano.
- **Respeto a lo manual**: una cara con `mode = color` no la toca un lote normal, y sí un lote con «Rehacer también las ajustadas a mano».
- **Lotes**: «Calcular» no cambia nada y cuenta bien lo que se salta; pausar, reanudar y cancelar; solo uno en marcha; la herramienta va por delante; «Deshacer» una versión y todo el lote devuelven su estado anterior exacto; llega el aviso al terminar; `pending_variants()` coincide con el resumen del módulo y con el dato de la fila de Administración.
- **Visual** a 390 px y a 1440 px: sección «Color de ojos» de la ficha, la hoja «Ojos» y «Ver sin ajustar», el módulo y la revisión.
- **Real**: en el NAS, antes y después de 3 fotos coloreadas con ojos mal puestos, más la hoja de `--report` de una persona.

## Fuera de alcance

- **Heterocromía** (un ojo de cada color): de momento, una sola referencia por persona.
- Corregir el pelo o la piel con el mismo método. Se podría hacer más adelante, con más riesgo.
- Decirle a Gemini el color de ojos en las instrucciones. La corrección posterior es más fiable y no cambia unas instrucciones que ya funcionan.
