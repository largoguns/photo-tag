# Recorte de imágenes (app `scanner`)

## Entrada

- Carpeta `/data/scans/inbox` con escaneos A4 (JPG, PNG o TIFF), resolución típica 300–600 ppp.
- **Subidas desde la web**: cualquier usuario puede subir imágenes (pantalla «Subir»). Al subir elige el tipo: **escaneo con varias fotos** (se recorta como cualquier escaneo) o **foto suelta** (se usa la imagen entera, respetando la orientación EXIF, y solo se detectan caras). **No hay tipo elegido por defecto**: «Subir» está desactivado hasta elegir uno (con las dos explicaciones a la vista), y un envío sin tipo se rechaza («Elige qué vas a subir: escaneo o foto suelta.»). **Salvaguarda de cámara:** un fichero subido como escaneo con EXIF de cámara (`Make`/`Model` o `DateTimeOriginal`) que no tiene forma de página A4 (proporción lejos de 1,41 ± 0,1) se procesa como **foto suelta**, sin recortar; su `Upload` pasa a `kind = single` con `notice = "camera_single"`, que «Mis subidas» muestra: «Se ha tratado como foto suelta: el archivo viene de una cámara». Lo mismo con un fichero sin EXIF de cámara demasiado pequeño para ser un escaneo (regla 4b de [origen de las fotos](admin-stats.md), 1: lado largo < 2000 px y proporción que no es exactamente A4), con `notice = "small_single"`: «Se ha tratado como foto suelta: es demasiado pequeña para ser un escaneo». El origen de cada escaneo se guarda al procesarlo ([origen de las fotos](admin-stats.md), 1). Se valida el tipo real (JPEG/PNG/TIFF) y el tamaño (`UPLOAD_MAX_MB`, 50 por defecto; hasta 20 ficheros por envío), se rechazan los duplicados por SHA-256 y el fichero se escribe en `inbox` de forma atómica. Cada subida queda registrada (`Upload`) con su estado (en cola, procesada, duplicada o con error) y el escaneo resultante guarda quién lo subió.
- **[Escanear con el móvil](mobile-scan.md)**: tandas de 3 a 5 tomas de la misma copia (`POST /upload/mobile/`) con los tipos de subida **`mobile_single`** («Foto suelta con el móvil») y **`mobile_page`** («Página de álbum con el móvil»). El `worker` las une en una imagen enderezada y sin brillos (`MobileScanBatch`) y la deja en `inbox` como el fichero de la subida: la foto suelta se usa entera, como `single`; la página se separa en fotos con el **fondo estimado** (abajo). El `Scan` resultante guarda su origen (`source = mobile`) y cuántas tomas se usaron, que el panel «Escaneo de origen» muestra («Escaneada con el móvil · 5 tomas»). Las tomas se guardan en `/data/scans/mobile/<sha256 de la tanda>/` durante `MOBILE_SCAN_KEEP_SHOTS_DAYS` (30) días: mientras siguen ahí, reprocesar (`--force` o desde la web) las vuelve a unir.
- Fondo blanco o casi blanco (tapa del escáner). Las fotos pueden estar ligeramente giradas y muy próximas, aunque normalmente no se tocan.

## Procesamiento

Para cada escaneo:

1. Calcular el hash SHA-256 del fichero. Si ya existe un `Scan` con ese hash, saltarlo. El proceso debe ser **idempotente**.
2. Convertir a escala de grises, desenfoque gaussiano ligero y umbralización (Otsu o adaptativa) para separar fotos del fondo.
3. Operaciones morfológicas (cierre) para rellenar huecos dentro de cada foto.
4. Detectar contornos externos (`cv2.findContours`) y descartar los de área menor que `MIN_PHOTO_AREA_RATIO` (por defecto, 3 % del A4).
5. Para cada contorno válido, obtener el rectángulo mínimo rotado (`cv2.minAreaRect`) y aplicar transformación de perspectiva para obtener la foto recta.
5b. **Fotos pegadas**: si un rectángulo es demasiado alargado para ser una sola copia (proporción mayor de 1,7), se busca en su zona central una línea recta que lo cruce (un borde continuo de al menos el 40 % del ancho y 4 veces más largo que los típicos de la imagen). Si existe, se parte por ella; en copias con marco se corta en el centro, entre los bordes interiores de ambos marcos. Se repite hasta dos niveles y el escaneo va a revisión («fotos pegadas separadas automáticamente»).
6. Recortar un margen interior configurable (`CROP_INSET_PX`, por defecto 4 px) para eliminar restos del fondo.
6a. **Esquinas redondeadas y bordes**: el fondo de la tapa que queda dentro del rectángulo, pegado a sus bordes (esquinas redondeadas, tiras de una foto algo torcida, esquinas rotas), se rellena con LaMa en lugar de recortar hacia dentro; con demasiado fondo, o si el relleno toca una cara, el escaneo va a revisión. Solo en los escaneos con la tapa. Detalle en [esquinas redondeadas](rounded-corners.md).
6b. **Orientación**: para detectar fotos colocadas de lado o boca abajo, se prueban las cuatro orientaciones (0°, 90°, 180° y 270°) con YuNet sobre una copia reducida. La foto se gira si una orientación distinta de 0° suma una confianza en caras ≥ `ORIENTATION_MIN_SCORE` (0.8) y supera a la siguiente en un factor ≥ `ORIENTATION_MARGIN` (1.5). Si gana sin margen suficiente, no se gira y el escaneo va a revisión. Las fotos sin caras no se tocan. El giro aplicado se guarda en `Photo.rotation`. Si no acierta, un **administrador** gira la foto 90° desde la barra de acciones de su vista ([pantallas](screens.md)); el servidor rechaza el giro de cualquier otro usuario (403).
6c. **Posibles duplicados**: se calcula un hash perceptual (dHash de 64 bits, ignorando imágenes sin detalle) y se compara, en las cuatro orientaciones, con el de las fotos existentes. Con una distancia de Hamming ≤ `DUPLICATE_MAX_DISTANCE` (6), la foto se marca como posible duplicado de la más antigua (`Photo.duplicate_of`) y el escaneo va a revisión. El comando `python manage.py find_duplicates` lo aplica a las fotos ya procesadas.
7. Detectar caras con **OpenCV YuNet** (`cv2.FaceDetectorYN`, modelo `face_detection_yunet_2023mar.onnx`, descargado al desplegar en la carpeta de modelos, como todos (`models/remote.json`, [restaurar con IA](restore-ai.md#dónde-viven-una-carpeta-del-nas))) sobre cada foto. Umbral configurable (`FACE_SCORE_THRESHOLD`, por defecto 0.7).
8. Guardar cada foto como JPG de calidad 95 en `/data/photos/`, generar miniaturas (400, 800 y 1600 px) en `THUMBS_DIR` (`/data/local/thumbs/`, en el SSD; [archivo en Drive](drive-storage.md)) y crear en BD los registros `Scan`, `Photo` y `Face` (source `auto`) dentro de una transacción.
9. Mover el escaneo original a `/data/scans/processed/` (nunca borrarlo).

**Páginas de álbum del móvil**: el fondo no es la tapa blanca, sino el de la página (oscuro, de color o con textura). Su color se estima con la mediana de una franja del 3 % en los cuatro bordes y se separa lo que se aparta de él (distancia en Lab, con un mínimo que crece con la textura del borde), en lugar de lo que es más oscuro que el blanco. Si no se encuentra ninguna foto, la página entera se guarda como una sola foto y el escaneo va a revisión.

## Casos dudosos

Marcar el `Scan` con `needs_review = True` cuando:

- Se detecten menos de 1 o más de 6 fotos.
- Algún contorno tenga una relación de aspecto anómala (mayor de 4:1).
- Dos rectángulos se solapen.
- Se hayan separado fotos pegadas (5b).
- La orientación de alguna foto sea dudosa (6b).
- Una página de álbum del móvil sin fotos detectadas («No se han podido separar las fotos de la página»), o una foto del móvil con brillo sin resolver en más del 10 % ([escanear con el móvil](mobile-scan.md#errores-y-avisos)).
- Alguna foto sea un posible duplicado (6c). En la cola se ven las dos fotos juntas y se puede descartar la copia o marcar «No es duplicado».

Los escaneos marcados se procesan igualmente. Todos los escaneos, dudosos o no, esperan en la cola de revisión del administrador y sus fotos no se pueden catalogar hasta que se marcan como correctos (ver [cola de revisión](administration.md#cola-de-revisión)).

## Ejecución

- Comando `python manage.py process_scans` que procesa todo lo pendiente en `inbox`.
- Opciones: `--watch` (bucle cada `POLL_INTERVAL_SECONDS`, por defecto 60) y `--force <hash|fichero>` para reprocesar un escaneo. Reprocesar no debe borrar votos ni propuestas de fotos que sigan existiendo.
- Un administrador también puede **reprocesar desde la web** (cola de revisión o panel «Escaneo de origen» de la vista de foto): se marca `Scan.reprocess_requested` y el `worker` lo ejecuta en segundos con el algoritmo actual, conservando votos y recortes manuales. Las fotos que dejan de aparecer se borran.
- El servicio `worker` ejecuta `process_scans --watch` y el planificador de tareas (ver [tareas en segundo plano](README.md#tareas-en-segundo-plano)).
- Logs estructurados por stdout (visibles en Portainer).
- Dependencias: `opencv-python-headless`, `numpy`. Sin GPU.

## Sugerencias de identidad

El sistema **sugiere** quién puede ser una cara, pero **nunca asigna** una identidad: toda identidad se acepta mediante propuesta y votación ([reglas de votación](voting.md)).

- Modelo **OpenCV SFace** (`cv2.FaceRecognizerSF`, `face_recognition_sface_2021dec.onnx`, descargado al desplegar en la carpeta de modelos, como todos (`models/remote.json`, [restaurar con IA](restore-ai.md#dónde-viven-una-carpeta-del-nas))), complementario de YuNet. Sin GPU ni dependencias nuevas.
- Para cada cara (automática o dibujada a mano) el `worker` calcula una huella de 128 valores normalizada: recorta la cara con margen, obtiene los puntos de referencia con YuNet para alinearla y, si no los encuentra, usa el recuadro redimensionado.
- Las huellas se calculan al procesar el escaneo y, para las caras nuevas o sin huella, en una tarea periódica (`EMBEDDING_POLL_SECONDS`, por defecto 60). Al reprocesar un escaneo se recalculan. Comando `python manage.py compute_embeddings [--all]`.
- Similitud coseno contra las caras con persona aceptada; la puntuación de cada persona es la de su cara más parecida. Se sugiere a partir de `FACE_MATCH_THRESHOLD` (por defecto 0.363) y se marca como «muy probable» a partir de `FACE_MATCH_STRONG` (por defecto 0.5).
- No se sugieren personas ya aceptadas en otra cara de la misma foto ni personas que ya tengan una propuesta abierta para esa cara.
- Cada sugerencia muestra en un círculo de 40 px **la cara de esa persona que más se parece** (la que dio su puntuación), servida por `face_image`. Si no hay ninguna cara suya en el índice, o el usuario no puede verla (sus vetos), se usa la foto principal de la persona; sin ella, su inicial. Tocar la cara abre la **comparación de caras** ([comparar sugerencias](photo-suggestions.md#comparar-con-tu-foto)); tocar el texto propone, como siempre.

## Ajuste manual del recorte

Cuando el recorte automático no acierta (bordes de anchura variable, esquinas redondeadas, fotos cortadas o algo torcidas), un **administrador** puede corregirlo foto a foto con el botón «Recortar» de la vista de foto.

- **Editor**: muestra la foto recta y girada como se ve, sobre el **escaneo original** que la rodea, con un recuadro de 4 bordes y 4 esquinas arrastrables (también hacia fuera, **hasta cualquier parte del escaneo**, aunque abarque otra foto detectada en él: la detección es solo una ayuda) y un deslizador **Enderezar** de ±10° (pasos de 0,1°). El zoom se puede alejar hasta ver el escaneo entero y el botón «Ajustar» alterna entre la foto y el escaneo entero; al arrastrar hacia el borde del lienzo, la vista se desplaza sola. Si el recorte guardado cubre casi entera otra foto del mismo escaneo, se avisa con un enlace para borrarla. Al enderezar, el recuadro se reduce lo justo para no salirse del escaneo. No se permite un recuadro fuera del escaneo ni menor de 64 px.
- **Punto de giro** (solo Recuadro): «Fijar punto de giro» (`my_location`, `aria-pressed`) y un toque o clic sobre la imagen colocan una diana de 24 px, arrastrable; con ella, al enderezar, el punto del escaneo bajo la diana queda quieto en pantalla y todo lo demás gira a su alrededor (el recuadro no se mueve en pantalla). Bajo el deslizador se lee «Gira alrededor del punto marcado». Otro toque en el botón, Esc, «Restablecer» o pasar a Perspectiva lo quitan y el giro vuelve al centro del recorte sin que nada salte en pantalla. Con teclado, sobre el lienzo: `P` lo pone en el centro de la vista y las flechas lo mueven 4 px (20 px con Mayús).
- **Trazar línea** (solo Recuadro): con la herramienta activa (`straighten`, «Traza una línea sobre algo que deba quedar recto»), se arrastra una línea discontinua sobre la imagen (en móvil, con un dedo; dos dedos siguen siendo zoom). Al soltar, el ángulo pasa a dejar la línea horizontal o, si su inclinación supera 45°, vertical, girando alrededor de su punto medio, donde queda el punto de giro; si pide más de ±10°, se aplica el máximo y se avisa. Una línea de menos de 24 px se ignora; Esc la cancela. Después, − / + y el deslizador afinan alrededor de ese punto.
- **Geometría del punto de giro**: el servidor no cambia. Sin punto, `escaneo(v) = C + R(a)·U(v)` (`U`: coordenadas locales del punto de la vista respecto al centro del recorte). Con un punto colocado en `Pv` (escaneo `Ps`), `escaneo(v) = Ps + R(a)·(U(v) − U(Pv))`. Al guardar (y al añadir una foto del escaneo), el editor traslada el recuadro a la geometría estándar: desplaza sus coordenadas locales `R(−a)·(Ps − C) − U(Pv)`, de modo que las cuatro esquinas caen en los mismos puntos del escaneo. Código en `static/js/crop_geometry.js`, con tests en `tests/js/`.
- **Vista previa del escaneo**: el `worker` guarda una copia reducida (2000 px de lado mayor) en `PREVIEWS_DIR` (`/data/local/previews/<sha256>.jpg`, en el SSD; [archivo en Drive](drive-storage.md)) al procesar, y genera las que falten de escaneos antiguos en una tarea periódica. Se sirve solo a administradores con sesión, nunca como estático público. En las subidas de una sola foto el escaneo es la propia foto: solo se puede recortar hacia dentro.
- **Aplicación**: la web solo registra el recorte pedido (`Photo.pending_crop`, en píxeles del escaneo); el `worker` lo aplica en unos segundos desde el original: rehace la foto y sus miniaturas, traslada las caras con intervención humana (persona, dibujadas o con propuestas), vuelve a detectar las automáticas, recalcula huellas y phash y registra el cambio de catalogación. Mientras tanto, la vista de foto muestra «Aplicando el recorte…».
- **Maquetación**: el lienzo y los controles caben en la pantalla sin scroll, porque sobre el lienzo los gestos son del editor. En móvil y tableta se oculta la barra de navegación y los controles quedan fijos abajo: «Enderezar» en una línea, «Fijar punto de giro» y «Trazar línea» en otra y, debajo, Restablecer (solo icono), Cancelar y «Guardar recorte», que ocupa el resto. En escritorio (≥ 1024 px), los controles van en una columna a la derecha del lienzo; el editor ocupa todo el ancho de la pantalla, el selector de modo y la ayuda comparten una línea y el lienzo llega hasta el borde inferior de la ventana, para afinar sin tener que cambiar el zoom del navegador.
- **Zoom** en ambos modos: rueda del ratón (acerca hacia el puntero), pellizcar con dos dedos o botones +/−/ajustar; con zoom se desplaza la vista arrastrando fuera del recuadro o de las esquinas.
- **Modo Perspectiva** (fotos de una copia en papel hechas con el móvil): se muestra la imagen original entera, girada como la foto, con 4 esquinas libres que se llevan a las de la copia; una lupa ampliada ayuda a afinar al arrastrar. Al guardar, la foto se aplana con una transformación de perspectiva (`Photo.crop_quad`). El cuadrilátero debe ser convexo, estar dentro de la imagen y tener lados de al menos 64 px. Una foto con recorte en perspectiva solo se edita en este modo.
- **Detección de esquinas**: en las subidas de una sola foto el modo Perspectiva arranca con las esquinas de la copia detectadas automáticamente (bordes y contornos de 4 vértices con OpenCV sobre la vista previa), y el botón «Detectar esquinas» lo repite en cualquier foto. Es solo una sugerencia: nunca se recorta nada sin que un administrador lo guarde.
- El recorte queda marcado como manual (`Photo.crop_manual`) y **se respeta al reprocesar** el escaneo con `--force`.
- **Esquinas**: la casilla «Rellenar esquinas y bordes» (desmarcada por defecto; sin marcar, el recorte pasa a `Photo.corners_mode = crop`) decide si el fondo de la tapa que quede en el recorte nuevo se rellena o si el recorte se mete lo justo para dejarlo fuera ([esquinas redondeadas](rounded-corners.md)).
- Queda en la auditoría (`photo.crop`).

## Añadir una foto a mano

La detección es una ayuda: si se deja alguna foto de un escaneo (por ejemplo, detecta 3 de 4), un **administrador** la añade a mano con el botón **«Añadir foto»**.

- **Dónde**: en la pantalla **Escanear**, bajo el resultado («¿Falta alguna foto?», también si no se detectó ninguna); en el panel **«Escaneo de origen»** de la edición de cualquier foto del escaneo; y en la **cola de revisión**, en cada escaneo (también en los que no tienen fotos).
- **Editor**: el mismo del ajuste manual del recorte (Recuadro con «Enderezar», o Perspectiva), sobre la vista previa del escaneo. Arranca mostrando el **escaneo entero**, con las fotos ya extraídas marcadas (contorno y «Foto N») y un recuadro en la **zona libre más grande** (lejos de esas fotos); en un escaneo sin fotos, casi todo el escaneo. Mismas reglas: dentro del escaneo, lados de al menos 64 px, ±10° al enderezar. «Detectar esquinas» no se ofrece.
- **Aplicación**: la web registra la petición (`PhotoAddition`: escaneo, recorte en píxeles del escaneo, quién y cuándo) y el `worker` crea la foto en unos segundos desde el original: la orienta como en el procesado (6b), detecta caras, color, huellas y posibles duplicados, y le da el siguiente índice del escaneo. Queda como **recorte manual** (`crop_manual`), así que se respeta al reprocesar.
- **Estado**: donde se pidió se ve «Añadiendo N fotos…» y, al terminar, un enlace a la foto nueva (durante 30 minutos). Si falla (por ejemplo, falta el original), se muestra el error y no se reintenta.
- Queda en la auditoría (`scan.add_photo`).

## Huella de escena y rasgos de la copia

Para sugerir evento, año y ubicación por parecido entre fotos ([sugerencias por parecido](photo-suggestions.md)), el `worker` calcula de cada foto dos huellas. Solo sirven para sugerir; nunca asignan nada.

- **Huella de escena**: modelo **MobileNetV2** de ONNX Model Zoo (`mobilenetv2-7.onnx`, Apache-2.0, ~14 MB, descargado al desplegar en la carpeta de modelos, como todos (`models/remote.json`, [restaurar con IA](restore-ai.md#dónde-viven-una-carpeta-del-nas))), ejecutado con `cv2.dnn` sobre la miniatura de 400 px reducida a 224 × 224 y normalizada como ImageNet. Se toma la salida del *global average pool* (1280 valores), normalizada y guardada en float16 (`Photo.scene_embedding`, 2,5 KB). Sin GPU ni dependencias nuevas. Ruta configurable (`SCENE_MODEL_PATH`).
- **Rasgos de la copia** (`Photo.print_features`, solo OpenCV y numpy): colorido (blanco y negro o color), tono medio en Lab (dominante cálida, sepia o desvaído), luminosidad, contraste, proporción, fracción de marco blanco en el borde y tamaño físico del lado mayor en cm, calculado con los ppp del escaneo A4 (no en las subidas de foto suelta).
- Se calculan al procesar o reprocesar un escaneo y al aplicar un recorte. Al girar una foto se borran y la tarea periódica de huellas (`EMBEDDING_POLL_SECONDS`) los recalcula, igual que los que falten. `python manage.py compute_embeddings [--all]` calcula también estas huellas.
- La huella de escena no se carga en las consultas normales de fotos (campo diferido); solo la lee el índice de sugerencias.
