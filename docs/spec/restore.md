# Restaurar fotos

> Especificación de funcionalidad. Complementa a [coloreado](colorize.md), con el que comparte las versiones de una foto (`PhotoVariant`).

## Objetivo

Las fotos escaneadas arrastran defectos de la copia en papel y del propio escaneo: **polvo, pelusas y arañazos**, y en las copias en color de los años 60 a 90, **colores desvaídos** con una dominante típica (rojiza o magenta, amarillenta) porque los tintes de la copia se degradan de forma desigual.

Se quiere generar una **versión restaurada** de la foto con **algoritmos clásicos** de procesado de imagen (OpenCV y NumPy), sin modelos de IA: no se inventa nada, solo se limpia y se corrige.

Este es el modo **«Clásica»**. El modo **«IA en el NAS»** (rellenar roturas, quitar grano y reconstruir caras con modelos locales, de noche) está en [restaurar con IA](restore-ai.md), y el modo de pago **«IA de Google»**, en [restaurar y colorear con IA de Google](ai-editing-gemini.md). Una restaurada editada fuera de PhotoTag (por ejemplo, en el chat de Gemini) también se puede subir y guardar con el motor `external` ([versiones hechas fuera](external-versions.md)). Sigue habiendo una sola versión restaurada por foto, sea del modo que sea.

## Principios

- **El original nunca se toca.** La versión restaurada es una variante más, como la coloreada.
- La catalogación y las votaciones siguen haciéndose sobre el original.
- Cada paso es **opcional y ajustable**, porque una restauración excesiva se nota (piel de plástico, colores falsos).
- Sin dependencias nuevas.

## Pasos de restauración

Se aplican en este orden, cada uno activado o no según las opciones:

### 1. Polvo y motas

Puntos pequeños, claros u oscuros, muy distintos de su entorno.

1. Sobre la luminancia (Lab), detectar motas con transformaciones *top-hat* (motas claras) y *black-hat* (motas oscuras) con un elemento estructurante pequeño, comparadas con la mediana local.
2. Quedarse con las componentes conectadas **pequeñas** (área máxima según la resolución, por defecto 0,02 % de la foto) y de **alto contraste**.
3. **Proteger detalles reales**: dentro de los recuadros de cara se sube el umbral de contraste (para no borrar pupilas, lunares o brillos de los ojos), y se descartan las componentes que coinciden con bordes fuertes y largos de la imagen.
4. Rellenar la máscara (dilatada 1–2 px) con `cv2.inpaint` (método Telea).

### 2. Arañazos

Líneas finas y largas, normalmente claras.

1. *Top-hat* con elementos estructurantes **lineales** en varias orientaciones (cada 15°) para resaltar trazos finos.
2. Quedarse con las componentes **alargadas** (relación largo/ancho alta, anchura de pocos píxeles), descartando las que siguen bordes de la imagen (marcos de ventanas, cables), que son reales.
3. Rellenar con `cv2.inpaint` (método Navier-Stokes, mejor para líneas).

### 3. Color desvaído y dominantes (solo fotos en color)

1. **Niveles por canal**: estirar cada canal RGB entre sus percentiles 0,5 y 99,5 (como el «color automático» de los editores), lo que devuelve el contraste perdido y corrige buena parte de la dominante.
2. **Balance de blancos**: en Lab, desplazar `a` y `b` para que la media de los tonos casi neutros (croma baja y luminancia media) quede en gris; mezclado al 70 % para no sobrecorregir escenas que son cálidas de verdad (un atardecer, interiores con luz de bombilla).
3. **Recuperar saturación**: aumentar la croma de forma moderada y no lineal (más en los tonos apagados que en los ya saturados), limitado por `RESTORE_MAX_CHROMA_GAIN` (por defecto 1,3).
4. **Proteger la piel**: dentro de las caras, limitar la corrección de tono para que la piel no tire a verde o a magenta.

### 4. Contraste

Para fotos lavadas (en color o monocromas): ecualización adaptativa (CLAHE) **suave** sobre la luminancia, con límite de recorte bajo, mezclada con el original al 50 %. En las monocromas, además, niveles sobre la luminancia.

### 5. Grano (opcional, desactivado por defecto)

Reducción ligera de ruido con `cv2.fastNlMeansDenoisingColored` (intensidad baja), porque en exceso deja la piel de plástico.

### 6. Nitidez (opcional, desactivado por defecto)

Máscara de enfoque suave sobre la luminancia, para fotos algo blandas. Muy moderada, para no resaltar el grano ni crear halos.

## Detección automática

- El `scanner` ya calcula los rasgos de la copia (colorido, tono medio en Lab, modo de color). Con ellos se marca cada foto en color con **`needs_color_restore`** cuando tiene una **dominante** (media de `a`/`b` de los tonos neutros alejada del gris) o **poca croma** para ser una foto en color.
- La cantidad de **motas** se estima en el mismo análisis (número de componentes del paso 1 por megapíxel) y se guarda en las métricas.
- Comando `python manage.py restore_report report.csv` con estas métricas, para ajustar los umbrales como el de [coloreado](colorize.md#24-calibración).

## Opciones

| Opción | Valores | Defecto |
|---|---|---|
| Polvo y motas | sí / no, intensidad baja / media / alta | sí, media |
| Arañazos | sí / no | sí |
| Corregir color | sí / no (solo fotos en color) | sí |
| Contraste | sí / no | sí |
| Grano | sí / no | no |
| Nitidez | sí / no | no |

Se ofrecen como un preajuste **«Automático»** (los valores por defecto) y una sección **«Ajustar»** plegada con cada opción.

## Generación y almacenamiento

- `PhotoVariant` añade el tipo **`restored`** (motor `classic`), con sus opciones. Como mucho una variante restaurada por foto: regenerar la sustituye.
- Tareas **`RestoreJob`** en el `worker`, con las mismas reglas que el coloreado (una a la vez, máximo 5 en cola por usuario, cancelables). Es ligero: unos segundos por foto.
- Al girar, recortar o reprocesar el original, la variante restaurada se borra, como la coloreada.

### Restaurar y colorear

- **Colorear a partir de la restaurada**: si la foto tiene versión restaurada, la hoja de coloreado ofrece «Usar la versión restaurada» (activado por defecto), de modo que el color se pone sobre una foto ya sin motas y con mejor contraste. La variante coloreada guarda de qué partió.
- Si se regenera la restaurada, las coloreadas que partían de ella muestran el aviso «Se hizo con una versión restaurada anterior» y «Volver a generar».

## Interfaz

### Vista de foto

- Botón **«Restaurar»** (icono de varita) junto al de coloreado, en cualquier foto. En las marcadas como desvaídas o con muchas motas, una sugerencia discreta: «Esta foto parece desvaída. ¿Restaurarla?».
- Hoja con el preajuste «Automático», la sección «Ajustar» y **vista previa**: el `worker` genera en segundos una vista previa a 1000 px de una zona (o de la foto entera reducida), mostrada en el **comparador antes/después** con deslizador ([antes y ahora](then-and-now.md#ver)). Cambiar una opción vuelve a pedir la vista previa.
- «Guardar versión restaurada» lanza la tarea a resolución completa.
- **Selector de versión**: el selector «Original / Color» pasa a mostrar las versiones que existan: **«Original · Restaurada · Color»**, con el mismo fundido entre ellas ([vista inmersiva y fundido](immersive-view-and-color-fade.md)). La URL lo conserva (`?v=restored`).
- En la vista restaurada: aviso discreto «Versión restaurada», panel con las opciones usadas, quién la hizo, «Descargar», «Volver a generar» y «Borrar versión restaurada». Los recuadros de cara se mantienen ocultos, como en la versión en color.

### Galería

- Filtro **«Restauradas»** y opción **«Para restaurar»** (fotos con `needs_color_restore` o muchas motas y sin versión restaurada).
- Miniaturas: **siempre el original**, salvo que el usuario active en su perfil «Ver las versiones restauradas en la galería» (preferencia personal, desactivada por defecto).

### En lote

Desde la barra de selección de la galería y desde la página de un evento: **«Restaurar N fotos»** con el preajuste «Automático» o ajustes propios, como el coloreado en lote (solo administradores, hasta `BATCH_MAX_PHOTOS`).

## Exportación a Immich

Por defecto se exporta el original. Con `RESTORE_EXPORT=true`, se exporta la versión restaurada en lugar del original cuando existe (los metadatos XMP no cambian, porque las dimensiones son las mismas). Cambiar o borrar la versión restaurada marca la foto para volver a exportarse.

## Administración

En la pantalla de coloreado (o una común «Versiones de las fotos»): número de fotos restauradas, para restaurar y espacio ocupado por las variantes; botón para restaurar en lote todas las «Para restaurar».

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `RESTORE_MAX_CHROMA_GAIN` | `1.3` | Aumento máximo de croma al recuperar el color |
| `RESTORE_DUST_MAX_AREA` | `0.0002` | Área máxima de una mota (fracción de la foto) |
| `RESTORE_EXPORT` | `false` | Exportar la versión restaurada en lugar del original |

Los umbrales de detección (dominante, croma, motas por megapíxel) son constantes con nombre en `scanner/services/restore.py`, ajustables tras revisar el informe.

## Tests

Con imágenes sintéticas:

- **Motas**: una imagen lisa con puntos claros y oscuros añadidos queda sin ellos; una imagen con detalles reales pequeños (un patrón fino) no se altera de forma apreciable; dentro de una cara simulada se conservan los puntos de los «ojos».
- **Arañazos**: líneas finas añadidas desaparecen; un borde real largo y ancho se conserva.
- **Color**: una imagen con una dominante magenta añadida vuelve a tener sus neutros cerca del gris; una escena cálida de verdad no se neutraliza del todo (mezcla al 70 %).
- La croma nunca sube más de `RESTORE_MAX_CHROMA_GAIN`.
- La variante tiene las dimensiones del original y el original no cambia.
- Detección: `needs_color_restore` en una foto con dominante y no en una neutra.
- Colorear a partir de la restaurada y aviso al regenerarla.
- Selector de tres versiones con su URL; filtro de galería; preferencia de miniaturas; lote; exportación con `RESTORE_EXPORT`.
- Revisión visual de la hoja con vista previa y del comparador en 390 px y 1440 px.

## Criterios de aceptación

1. Una foto de los 70 con dominante rojiza recupera colores creíbles con el preajuste «Automático», y se compara con el original con un deslizador.
2. Las motas de polvo y los arañazos del escaneo desaparecen sin borrar ojos, lunares ni detalles finos.
3. Se puede ajustar cada paso y ver el efecto antes de guardar.
4. Se pasa entre «Original», «Restaurada» y «Color» con un fundido.
5. Se pueden restaurar en lote todas las fotos marcadas como desvaídas.
6. El original nunca cambia y la catalogación se sigue haciendo sobre él.

## Fuera de alcance

- Restauración con modelos de IA (reconstruir zonas rotas o caras, eliminar desenfoque): ver [restaurar con IA](restore-ai.md).
- Reparar dobleces, roturas o zonas grandes perdidas.
- Retoque manual (pincel, tampón de clonar).

## Adaptaciones al repositorio

Algunos puntos se han concretado al implementarla:

- **Servicio** (pasos 1–6): `scanner/services/restore.py`, con los umbrales como constantes con nombre.
  - **Polvo**: el *top-hat* y el *black-hat* se calculan sobre la luminancia con un elemento elíptico de unos 5 px (más en fotos grandes). El umbral de contraste es 40, 28 o 18 según la intensidad baja, media o alta. Las motas sobre bordes fuertes de una copia desenfocada se conservan.
  - **Polvo en las caras** (paso 1.3): dentro de los recuadros de cara, las motas oscuras se conservan siempre (pupilas, lunares). Las claras necesitan el doble de contraste y se conservan si están sobre algo oscuro (el brillo de un ojo).
  - **Arañazos**: la apertura con un segmento se hace orientación a orientación, de modo que dos arañazos que se cruzan son dos líneas y no una «X». Se quitan las componentes alargadas (al menos 6:1) y estrechas (6 px como mucho) que no siguen bordes reales.
  - **Niveles** (paso 3.1): los niveles por canal se mezclan al 50 % con los mismos niveles para los tres canales; por canal sin más neutralizarían una escena cálida de verdad.
  - **Balance de blancos** (paso 3.2): los «tonos casi neutros» son el cuarto de los tonos medios con menos croma, porque una copia con dominante no tiene ningún píxel neutro de verdad.
  - **Piel** (paso 3.4): dentro de una elipse por cara, `a`/`b` no cambian más de 6 unidades.
- **Detección**: las métricas van en `Photo.color_metrics["restore"]`: `cast` (distancia al gris de los tonos neutros), `chroma` (croma media) y `dust_per_mp` (motas por megapíxel), medidas sobre una copia de 1000 px. Con ellas se calcula `Photo.needs_restore`, al procesar o reprocesar el escaneo y al reclasificar el color.
  - Se marca una foto en color con dominante (`CAST_MAX` = 8) o con poca croma (`LOW_CHROMA` = 12), y cualquier foto con más de 40 motas por megapíxel (`DUST_MANY`). Por eso el campo se llama `needs_restore` y no `needs_color_restore`.
  - `restore_report informe.csv` escribe `photo_id`, `file_name`, `color_mode`, `cast`, `chroma`, `dust_per_mp`, `needs_restore` y `stored` (si las métricas estaban guardadas). Mide las fotos sin métricas y no guarda nada, salvo con `--save`, que guarda las métricas y la marca: sirve para las fotos de antes de esta funcionalidad.
- **Tareas**: no hay un modelo `RestoreJob` aparte. `ColorizeJob` tiene una operación (`colorize`, `restore` o `restore_preview`), con el motor `classic`, y `ColorizeBatch` también (`colorize` o `restore`).
  - La restauración tiene su propio trabajo en el `worker` (`restore_jobs`, cada `ROTATION_POLL_SECONDS`), de modo que una vista previa tarda segundos aunque se esté coloreando una foto. Primero van las vistas previas y luego las restauraciones, una a la vez.
  - Los límites (5 activas por usuario y una por foto) se cuentan aparte para colorear y para restaurar.
- **Vista previa**: es una tarea `restore_preview` que guarda la original y la restaurada reducidas a 1000 px en `previews/<sha256>.jpg`, que vive en `PREVIEWS_DIR` (SSD local, nunca en el [archivo en Drive](drive-storage.md)); sus miniaturas, en `THUMBS_DIR`. Solo la ve quien la pidió y se borra al pedir otra de la misma foto o a las 6 horas, con sus ficheros.
- **Variantes**: la restaurada se guarda como `restored/<sha256>.jpg` en el volumen de fotos, igual que la coloreada. Se borra al girar, recortar o reprocesar el original (`discard_variants`), y su borrado queda en la auditoría como `variant.delete` con su tipo.
- **Colorear a partir de la restaurada**: la tarea de coloreado guarda en sus opciones `source = "restored"`. La variante coloreada guarda `restored_at`, la fecha de la versión restaurada de la que partió. Si la restaurada se regenera, la fecha ya no coincide y el panel de la versión en color muestra el aviso.
- **Vista de foto**:
  - El selector de versión es uno solo, con las versiones que existan («Original · Restaurada · Color»), encima de los recuadros de coloreado y restauración (o en la barra superior en el modo vista). La marca se desliza con `--count` y `--index`.
  - El botón «Restaurar» va en su propio recuadro junto al de coloreado: tonal cuando hay sugerencia y de texto cuando no. La sugerencia dice «Esta foto parece desvaída» o, si solo tiene motas, «Esta foto tiene muchas motas de polvo».
  - La hoja muestra la vista previa en el comparador de [antes y ahora](then-and-now.md). En escritorio, la vista previa va a la izquierda y las opciones a la derecha.
  - «Automático» deja las opciones plegadas y envía los valores por defecto; «Ajustar» las despliega.
  - En el modo vista, el panel de la versión restaurada va en la información de la foto.
- **Descarga**: `PhotoTag-<año>-<id>-restaurada.jpg`. Las caras vetadas se difuminan también en la restaurada y en la vista previa.
- **Galería**:
  - «Restauradas» (`?color=restored`) y «Para restaurar» (`?color=to_restore`) son las dos últimas opciones del filtro «Modo de color».
  - La preferencia «Ver las versiones restauradas en la galería» está en Mi perfil → Galería (`User.gallery_restored`), junto a la de las versiones en color ([colorize.md](colorize.md#42-galería)), que gana si la foto tiene las dos. Al abrir la foto se sigue viendo la original.
- **En lote**:
  - Desde la barra de selección de la galería (botón de varita) y desde la página de un evento («Restaurar N fotos»), con la hoja de «Automático» y «Ajustar», sin vista previa. Entran las fotos visibles sin versión restaurada.
  - El lote es gradual, como el de coloreado, y se audita como `restore.batch`.
- **Administración**: la pantalla de coloreado pasa a llamarse «Coloreado y restauración». Añade una sección «Versiones restauradas» con las restauradas, las «Para restaurar» (enlazadas a la galería), las tareas en cola y en marcha, y el botón «Restaurar las N fotos» (preajuste «Automático», todas las marcadas). Los lotes de los dos tipos se listan juntos, cada uno con su icono.
- **Exportación**: con `RESTORE_EXPORT`, al crear, regenerar o borrar la versión restaurada, la foto se marca para volver a exportarse (`catalog_changed_at`).
