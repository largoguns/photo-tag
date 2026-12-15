# PhotoTag — Detección de monocromo y coloreado

> Especificación de funcionalidad para implementación por un agente de IA.
> Complementa al resto de la especificación ([índice](README.md)).
> La forma de trabajar (comandos, convenciones, commits) está en `AGENTS.md`.
> Las adaptaciones a lo que existe hoy en el repositorio están en la sección 12, que manda sobre el resto en caso de conflicto.

## 1. Contexto y objetivo

Muchas fotos familiares escaneadas están en blanco y negro o en tonos sepia. Se quiere:

1. **Detectar automáticamente** el modo de color de cada foto: color, sepia (u otro monocromo tintado) o escala de grises.
2. Ofrecer en esas fotos la opción de **generar una versión en color** con un modelo ligero que funcione en la CPU del NAS.

Principios:

- **El original nunca se modifica.** La versión coloreada es un derivado aparte, claramente marcado como tal.
- La catalogación (caras, personas, eventos, fechas) y las votaciones se hacen siempre sobre el original.
- Los colores generados son una suposición del modelo y la interfaz debe dejarlo claro.
- Todo se ejecuta en local, en el `worker`. Ningún servicio en la nube. Los modelos se incluyen en la imagen Docker y no se descargan en tiempo de ejecución.


> Además de los estilos locales, hay un estilo de pago y opcional, **«IA de Google»**, que solo toma el color de la respuesta del modelo (salvo que se pida su imagen entera): ver [restaurar y colorear con IA de Google](ai-editing-gemini.md).

## 2. Detección del modo de color

### 2.1 Clasificación

Nuevo campo `Photo.color_mode` con los valores:

| Valor | Significado |
|---|---|
| `color` | Foto en color (incluidas las desvaídas o amarillentas) |
| `sepia` | Monocromo con tinte marrón-anaranjado |
| `tinted` | Monocromo con otro tinte (por ejemplo, cianotipo azulado) |
| `grayscale` | Blanco y negro |
| `unknown` | No se ha podido clasificar |

Se guardan también las métricas usadas (`Photo.color_metrics`, JSON) para poder revisar y ajustar los umbrales.

### 2.2 Algoritmo (sin IA)

1. Reducir la foto a un máximo de 512 px de lado.
2. Descartar un margen del 3 % en cada borde (restos del escaneo) y los píxeles casi negros o casi blancos (`L < 10` o `L > 95` en Lab), que no aportan información de color.
3. Convertir a Lab (en OpenCV de 8 bits, restar 128 a los canales `a` y `b`) y calcular para cada píxel:
   - Croma: `C = sqrt(a² + b²)`.
   - Tono: `h = atan2(b, a)` en grados.
4. Calcular:
   - `chroma_p90`: percentil 90 de la croma.
   - `hue_spread`: desviación estándar circular del tono, ponderada por la croma, solo con píxeles con `C ≥ 3`.
   - `hue_mean`: tono medio circular ponderado.
5. Clasificar:
   - `chroma_p90 < COLOR_GRAYSCALE_MAX_CHROMA` (por defecto 6) → `grayscale`.
   - Si no, `hue_spread < COLOR_MONO_MAX_HUE_SPREAD` (por defecto 15°):
     - `hue_mean` entre `COLOR_SEPIA_HUE_MIN` y `COLOR_SEPIA_HUE_MAX` (por defecto 30° y 95°) → `sepia`.
     - En otro caso → `tinted`.
   - En cualquier otro caso → `color`.
6. Si la foto no tiene suficientes píxeles válidos tras el paso 2, `unknown`.

Las fotos en color muy desvaídas tienden a tener poca croma pero tonos variados; el criterio de dispersión del tono evita confundirlas con sepias. Los umbrales son configurables porque deben ajustarse con fotos reales (ver 2.4).

### 2.3 Cuándo se ejecuta

- En el `scanner`, al procesar cada foto recortada, junto con la detección de caras.
- Comando `python manage.py classify_color [--all] [--only-unknown]` para clasificar las fotos existentes o reclasificar tras cambiar los umbrales.

### 2.4 Calibración

- `python manage.py classify_color --report report.csv` genera un CSV con el identificador de cada foto, su clasificación y sus métricas, sin guardar nada, para ajustar los umbrales.
- Un administrador puede corregir a mano la clasificación de una foto desde la vista de foto. La corrección manual (`color_mode_manual = True`) no se sobrescribe al reclasificar.

## 3. Coloreado

### 3.1 Motores

Interfaz común `Colorizer` con una única operación: recibe la luminancia de la foto y devuelve los canales de color. Dos implementaciones:

| Motor | Dependencias | Notas |
|---|---|---|
| `zhang2016` (**por defecto**) | OpenCV DNN (ya presente; ver 12) | Modelo «Colorful Image Colorization» (Zhang, Isola y Efros, 2016) en formato Caffe: `colorization_deploy_v2.prototxt`, `colorization_release_v2.caffemodel` y `pts_in_hull.npy` (unos 130 MB). Colores naturales pero algo apagados. Unos segundos por foto en CPU |
| `ddcolor` (opcional) | `onnxruntime` | Variante pequeña de DDColor exportada a ONNX. Colores más vivos y realistas. Algo más lento |

- El motor por defecto se configura con `COLORIZE_ENGINE`. Si un motor no está disponible (falta el modelo o la dependencia), no se ofrece en la interfaz.
- Hay más motores («Guiado», «Fotos antiguas», «Equilibrado» y «Más vivo · alta calidad»), retoques para todos y control de recursos: ver [más motores de coloreado](colorize-engines.md).
- Antes de integrar cada modelo hay que **comprobar su licencia** y anotarla en el README.
- Los modelos se incluyen en la imagen Docker (carpeta `models/`). Si su tamaño lo aconseja, en una capa de imagen separada.

### 3.2 Proceso

1. Cargar la foto original a resolución completa.
2. **Eliminar el tinte**: convertir a Lab y quedarse solo con la luminancia `L`. Así el marrón del sepia no contamina los colores generados.
3. Redimensionar `L` a la entrada del modelo (224 × 224 para `zhang2016`; la que indique el modelo en `ddcolor`) y aplicar la normalización que requiera (en `zhang2016`, restar 50 a `L` en escala 0–100).
4. Ejecutar el modelo, que devuelve los canales `a` y `b` a baja resolución.
5. **Combinar con la luminancia original a resolución completa**: escalar `a` y `b` al tamaño original (interpolación bicúbica) y unirlos con la `L` original. La foto conserva todo su detalle; el modelo solo aporta el color.
6. Opción de intensidad del color (`saturation`, de 0.5 a 1.5, por defecto 1.0) aplicada sobre `a` y `b`.
7. Convertir a RGB y guardar como JPG de calidad 92.

### 3.3 Tareas

- Modelo `ColorizeJob`: foto, motor, opciones, usuario, estado (`queued`, `running`, `done`, `failed`, `cancelled`), error, fechas y resultado (FK a `StoredObject`).
- Se ejecuta en el `worker` con el mismo planificador que el resto de tareas. Como mucho una tarea de coloreado a la vez; las tareas de coloreado pueden ejecutarse en paralelo a una de vídeo, pero no dos de coloreado.
- Cada usuario puede tener como máximo 5 tareas de coloreado en cola.
- Tiempo máximo por tarea: `COLORIZE_JOB_TIMEOUT_SECONDS` (por defecto 180).

### 3.4 Almacenamiento

- La versión coloreada se guarda en el almacenamiento federado como `StoredObject` de tipo `colorized` (clave `colorized/<sha256>.jpg`), con sus miniaturas. Cuenta para las cuotas.
- Modelo `PhotoVariant`: foto original, tipo (`colorized`), motor, opciones, usuario que la generó, fecha y objetos almacenados.
- Como mucho una variante coloreada por foto y motor. Regenerar con el mismo motor sustituye a la anterior.
- Las variantes son **derivados regenerables**: un administrador puede borrarlas si falta espacio.
- Antes de guardar una versión coloreada, se le pone a cada persona **su color de ojos** ([color de ojos](eye-color.md)); la imagen tal como la dio el motor queda en `PhotoVariant.raw_key`.

## 4. Interfaz

### 4.1 Vista de foto

- Etiqueta junto a la imagen: «Sepia», «B y N» o «Monocromo» según `color_mode`. Nada en las fotos en color.
- En las fotos monocromas, botón **«Colorear»** (paleta) en la barra de acciones, **solo para administradores**, que abre un pequeño formulario: motor (si hay más de uno) e intensidad del color. Lanza la tarea y muestra el progreso (HTMX con sondeo) en un recuadro bajo la foto. Colorear, cancelar y borrar la versión en color son solo de administradores, también en el servidor (403); los demás la ven y la descargan.
- Cuando existe una versión coloreada, un selector **«Original / Color»** cambia la imagen mostrada. Por defecto se muestra siempre el original. Si además hay una [versión restaurada](restore.md), el selector es «Original · Restaurada · Color».
  - El cambio es **sin recargar**: la foto tiene en su marco la original y, encima, la coloreada (mismas dimensiones y `srcset`), que aparece o se desvanece con un fundido de `opacity` de 400 ms (`ease-in-out`; inmediato con `prefers-reduced-motion`). Los recuadros de cara se desvanecen con la original.
  - La coloreada se precarga (`loading="eager"`, `decoding="async"`); si aún no ha cargado al pulsar, el botón muestra un indicador y el fundido empieza al terminar.
  - El selector son botones (`aria-pressed`) cuya marca se desliza al segmento activo en 200 ms, y actualizan la URL con `history.replaceState` (`?v=color` o sin él), de modo que recargar o compartir el enlace conserva la versión. Sin JavaScript son enlaces.
  - En la edición, el resto de la página (aviso, paneles y herramientas) sigue al selector con una petición HTMX de la vista de foto con `?v=…` que conserva las dos imágenes (`hx-preserve`, con `id` que cambian con la imagen), de modo que el fundido no se interrumpe ni la imagen parpadea.
  - El visor a pantalla completa muestra la versión activa al abrirlo.
- Mientras se ve la versión coloreada:
  - Aviso visible: «Coloreada automáticamente: los colores son una aproximación y pueden no ser los reales». En la edición va en el panel de la versión en color, no encima de la foto, para que la página no se mueva al cambiar de versión; en el modo vista inmersivo, flota bajo la barra superior.
  - Los recuadros de caras y las herramientas de catalogación se ocultan o se desactivan; para catalogar hay que volver al original.
- Descarga de la versión coloreada con nombre legible (por ejemplo, `foto-1234-color.jpg`).
- Borrado de la variante: quien la generó o un administrador.

### 4.2 Galería

- Nuevo filtro **«Modo de color»**: color, sepia, blanco y negro, monocromo tintado, coloreadas.
- Las miniaturas muestran el original salvo que el usuario elija en Mi perfil → Galería «Ver las versiones en color en la galería» (`User.gallery_colorized`, desactivada por defecto): entonces las fotos con versión en color se ven con la más reciente (la misma que abre primero la vista de foto). Si además tiene activada la de las restauradas y la foto tiene las dos, gana la de color. Al abrir la foto se sigue viendo la original. Las fotos con versión coloreada llevan un pequeño indicador.

### 4.3 Administración

- Estadísticas: número de fotos por modo de color y de versiones coloreadas, y espacio que ocupan.
- Corrección manual del modo de color (ver 2.4).
- Coloreado en lote: lanzar el coloreado de todas las fotos monocromas de un evento o de una selección, como tareas en cola respetando los límites de 3.3.

## 5. Relación con otras funcionalidades

- **Vídeos de recuerdos** ([videos.md](videos.md)): fuera de alcance por ahora. En el futuro, opción para usar las versiones coloreadas cuando existan.
- **Chromecast**: se envía la versión que se esté viendo.
- **Color de ojos** ([eye-color.md](eye-color.md)): toda versión coloreada, sea cual sea el motor, se corrige después con el color de ojos de cada persona.

## 6. Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `COLOR_GRAYSCALE_MAX_CHROMA` | `6` | Percentil 90 de croma por debajo del cual la foto es B y N |
| `COLOR_MONO_MAX_HUE_SPREAD` | `15` | Dispersión de tono (grados) por debajo de la cual la foto es monocroma |
| `COLOR_SEPIA_HUE_MIN` | `30` | Tono mínimo (grados) para considerar sepia |
| `COLOR_SEPIA_HUE_MAX` | `95` | Tono máximo (grados) para considerar sepia |
| `COLORIZE_ENGINE` | `zhang2016` | Motor de coloreado por defecto |
| `COLORIZE_JOB_TIMEOUT_SECONDS` | `180` | Tiempo máximo de una tarea |

## 7. Dependencias nuevas

- Ficheros del modelo `zhang2016` en `models/` (ninguna librería nueva: se usa `cv2.dnn`).
- Opcional: `onnxruntime` y el modelo DDColor en ONNX para el motor `ddcolor`.

## 8. Tests

- Clasificación con imágenes sintéticas: una imagen en escala de grises, la misma con tinte sepia, con tinte azul, una imagen de colores variados y otra de colores variados pero desaturada (color desvaído) se clasifican como `grayscale`, `sepia`, `tinted`, `color` y `color`.
- Los píxeles del borde y los casi blancos o negros no influyen en la clasificación.
- Las correcciones manuales no se sobrescriben al reclasificar.
- Coloreado: con un motor simulado que devuelve `a` y `b` constantes, el resultado conserva exactamente la luminancia original a resolución completa y tiene las dimensiones del original.
- Con el motor `zhang2016` real (test marcado como lento): una imagen en escala de grises produce una imagen con croma media mayor que cero.
- El sepia se elimina antes de colorear: dos versiones (sepia y gris) de la misma imagen producen el mismo resultado con un motor determinista.
- Tareas: límites por usuario, una tarea de coloreado a la vez, cancelación y tiempo máximo.
- Permisos: solo usuarios con sesión ven y descargan variantes; reglas de borrado de 4.1.

## 9. Criterios de aceptación

1. Al procesar un escaneo, cada foto recortada queda clasificada como color, sepia, monocromo tintado o blanco y negro.
2. Con el informe de calibración, los umbrales se pueden ajustar y reclasificar todas las fotos con un comando.
3. En una foto sepia o en blanco y negro, un administrador ve el botón «Colorear» en la barra de acciones; en las fotos en color no, y los colaboradores nunca.
4. La versión coloreada conserva el detalle del original (misma resolución y nitidez) y se distingue claramente como coloreada automáticamente.
5. El original no cambia nunca y la catalogación solo se puede hacer sobre él.
6. En la galería se puede filtrar por modo de color y por fotos coloreadas.
7. Mientras se colorea una foto, la web sigue respondiendo con normalidad.

## 10. Fuera de alcance

- Coloreado guiado por trazos de los usuarios (método de Levin et al.). El diseño de motores permitiría añadirlo más adelante como motor `scribbles`.
- Corrección del color de fotos en color desvaídas o amarillentas (restauración de color).
- Usar las versiones coloreadas en los vídeos de recuerdos.
- Modelos pesados que requieran GPU.

## 11. Plan de implementación sugerido

1. Campo `color_mode`, algoritmo de clasificación con tests, integración en el `scanner` y comando `classify_color` (incluido el informe de calibración).
2. Etiqueta en la vista de foto, corrección manual y filtro en la galería.
3. Interfaz `Colorizer`, motor `zhang2016` y proceso de 3.2 con tests.
4. Modelos `ColorizeJob` y `PhotoVariant`, tarea en el `worker` y almacenamiento.
5. Botón de coloreado, selector «Original / Color», aviso, descarga y borrado.
6. Coloreado en lote desde administración.
7. Opcional: motor `ddcolor` con ONNX.

## 12. Adaptaciones al repositorio

El repositorio no tiene todavía algunas piezas que este documento presupone, y algunos puntos se han concretado al implementarlo. Se aplica lo siguiente:

- **Cuándo se clasifica** (2.3): además de al procesar un escaneo, se reclasifica al reprocesarlo y al aplicar un recorte nuevo desde el editor de recorte (el contenido de la foto cambia), salvo que haya corrección manual. El giro no cambia los colores y no reclasifica. La clasificación se hace con el recorte en memoria, en el `worker`.
- **Fotos sin clasificar** (2.3): `Photo.color_metrics` vacío indica que la foto aún no se ha clasificado (fotos de antes de esta funcionalidad), lo que la distingue de una `unknown`. `classify_color` sin opciones clasifica solo esas; `--all` reclasifica todas y `--only-unknown` solo las `unknown`. En las fotos con corrección manual solo se actualizan las métricas.
- **Píxeles suficientes** (2.2.6): hacen falta al menos el 5 % de los píxeles analizados (tras quitar el margen) y 500 píxeles.
- **Informe** (2.4): `--report` recorre todas las fotos visibles (o las que indique `--only-unknown`) y escribe `photo_id`, `file_name`, `color_mode` calculado, `stored_mode`, `manual` y las métricas `chroma_p90`, `hue_spread`, `hue_mean` y `valid_ratio`.
- **Etiqueta** (4.1): va junto a «Foto N», en la fila de estado de la vista de edición y en los datos de la foto del modo vista. Si el modo es una corrección manual, la etiqueta lo indica al pasar por encima. `unknown` no muestra nada.
- **Corrección manual** (2.4 y 4.3): un administrador la hace desde la vista de edición de la foto, con «Modo de color» en la hoja ⋮ de la barra de acciones, que abre una hoja con «Automático» (y lo detectado), Color, Sepia, Monocromo tintado y Blanco y negro. «Automático» quita la corrección y vuelve al modo que dan las métricas guardadas con los umbrales actuales (o clasifica el fichero si la foto no tiene métricas). Cada cambio queda en la auditoría (`photo.color_mode`). Por eso `web` también lee las variables `COLOR_*`.
- **Filtro «Coloreadas»** (4.2): el filtro «Modo de color» ofrece de momento color, sepia, blanco y negro y monocromo tintado (`?color=<modo>`). «Coloreadas» y el indicador de las miniaturas se añaden con las variantes (fase 5 del plan).
- **Modelo `zhang2016`** (3.1 y 7): OpenCV 5, la versión del proyecto, ya no carga modelos Caffe, y el `.caffemodel` original (129 MB) no cabe en GitHub. Se usan los pesos de los autores (los de su versión PyTorch) convertidos a ONNX con pesos en float16 y cálculo en float32 (`models/colorization_zhang2016.onnx`, unos 65 MB), con la temperatura 2.606 que aplica el modelo Caffe. Su salida difiere del Caffe original en menos de 1 unidad de `a`/`b`. La conversión es reproducible con `scripts/agents/convert_zhang2016.py`; origen, licencia (BSD-2-Clause) y sha256 en `models/NOTICE.md`. Interfaz igual que la del Caffe: entrada `L − 50` de 224 × 224 y salida `ab` de 56 × 56.
- **Motor `ddcolor`** (3.1 y 7): DDColor tiny (código y pesos de los autores, Apache-2.0), convertido a ONNX por `scripts/agents/convert_ddcolor.py` (`models/colorization_ddcolor_tiny.onnx`, 94 MB). En float32 ocupa 220 MB y con pesos en float16, 111 MB: no cabe en GitHub. Por eso los 6 tensores de pesos más grandes van en int8 por canal y el resto en float16, con el cálculo en float32; la salida difiere del original en 0,11 de media (como máximo 1,1 unidades de `a`/`b`). Lo ejecuta OpenCV (`cv2.dnn`), así que **no hace falta `onnxruntime`** ni ninguna dependencia nueva. Trabaja a 512 × 512 y tarda unos segundos por foto. `zhang2016` sigue siendo el motor por defecto. Los motores se muestran a los usuarios como estilos, sin el nombre de sus autores: «Natural» y «Más vivo» (en los formularios, «Estilo»). Origen, licencia y sha256 en `models/NOTICE.md`.
- **Servicio** (3.1 y 3.2): `scanner/services/colorize.py`. `COLORIZE_MODELS_DIR` (por defecto `models/`) indica dónde están los modelos; un motor sin su fichero no está disponible.
- **Almacenamiento** (3.3 y 3.4): no hay almacenamiento federado ni `StoredObject`. Las versiones coloreadas se guardan en el volumen de fotos (`worker` lectura y escritura, `web` solo lectura) con la clave `colorized/<sha256>.jpg` (en el [archivo en Drive](drive-storage.md) si está activado) y miniaturas de 400, 800 y 1600 px como las de una foto, en `THUMBS_DIR` (SSD local), a través de `catalog/services/variant_storage.py`, que es lo único que habrá que cambiar al migrar. `PhotoVariant` guarda la clave y el tamaño (imagen más miniaturas), y `ColorizeJob.variant` apunta a la variante resultante en lugar de a un `StoredObject`. Al borrar una variante, el `worker` borra sus ficheros mediante `FileCleanup` (`web` no puede escribir en el volumen). No hay cuotas: el espacio que ocupan se mostrará en Administración.
- **Tareas** (3.3): `catalog/services/colorize_jobs.py`, con su propio trabajo en el planificador del `worker` (cada 5 s, una a la vez). El límite de 5 por usuario cuenta las tareas en cola y en marcha. Pedir otra vez una foto con una tarea activa del mismo motor devuelve esa tarea. Solo se pueden encolar fotos sepia, en blanco y negro o tintadas. El tiempo máximo se comprueba entre los pasos (lectura, modelo, guardado): una llamada al modelo no se interrumpe a mitad, pero si el plazo ha vencido o la tarea se ha cancelado, el resultado no se guarda. Al reiniciar el `worker`, las tareas que estaban en marcha pasan a error.
- **Vista de foto** (4.1): la versión coloreada se ve con `?v=color` (solo con una petición GET, también de HTMX, y si existe). En ese modo los recuadros de caras se ocultan, no hay herramientas de catalogación, la columna lateral pasa a ser un panel propio, con el aviso. En el modo vista inmersivo de las fotos completas, `?v=color` abre la foto con la versión coloreada visible y el selector va en la barra superior. El panel muestra el estilo y la intensidad, quién la generó y cuándo, y los botones «Descargar», «Volver a generar» y «Borrar versión en color». Las acciones (POST) siempre responden con el original. El selector «Original / Color» y el progreso van en un recuadro bajo la imagen (el botón «Colorear», en la barra de acciones); en el modo vista inmersivo, el recuadro va en la información de la foto (sin el selector, que está en la barra superior). El progreso se sondea solo en ese recuadro, sin salir del modo vista. Cuando la tarea seguida termina, la página pasa a la versión en color para quien está mirando. Si hay variantes de varios motores, se muestra la más reciente, para que quien acaba de generar una la vea.
- **Descarga** (4.1): `PhotoTag-<año>-<id>-color.jpg`, con el mismo esquema que la descarga del original. Las caras vetadas se difuminan también en la versión coloreada (imagen y descarga).
- **Galería** (4.2): «Coloreadas» (`?color=colorized`) es la última opción del filtro «Modo de color». Las fotos con versión en color llevan un icono de paleta en la esquina inferior derecha de la miniatura.
- **Coloreado en lote** (4.3):
  - **Lote gradual:** el límite de 5 tareas activas por usuario (3.3) no deja encolar de golpe un evento entero, así que un lote (`ColorizeBatch`) guarda las fotos pendientes. En cada vuelta del `worker`, antes de tomar la siguiente tarea, cada lote activo encola a nombre de su creador tantas fotos como le quepan, del lote más antiguo al más reciente. Así un lote nunca ocupa más de 5 puestos de la cola y los pedidos sueltos de otros usuarios se intercalan.
  - **Qué fotos entran:** las visibles y monocromas que aún no tienen versión con ese motor; regenerar es una acción de cada foto. Se saltan (y cuentan como saltadas) las que dejan de ser monocromas, se borran o ya tienen una tarea activa de otra persona.
  - **Dónde se lanza:** solo administradores, desde la página de un evento («Colorear N monocromas») o desde la barra de selección de la Galería (botón de paleta, hasta `BATCH_MAX_PHOTOS` fotos), con la misma hoja de intensidad y motor.
  - **Auditoría:** cada lote se audita una vez (`colorize.batch`), no foto a foto, y también su cancelación (`colorize.batch_cancel`).
  - **Cancelar:** deja de encolar y cancela sus tareas en cola o en marcha; las versiones ya hechas se conservan.
- **Administración → «Coloreado»** (`/admin/colorize/`, 4.3): fotos por modo de color (con «sin clasificar» aparte y cada modo enlazado a la galería filtrada), número de versiones en color, espacio que ocupan, tareas en cola y en marcha, y los lotes (los activos y los 10 últimos) con su progreso y «Cancelar lote». Tiene su tarjeta en la portada de Administración.
- **Chromecast** (5): el proyecto no envía fotos a Chromecast, así que no aplica.
- **Más motores** ([más motores de coloreado](colorize-engines.md)): los motores ofrecidos salen de `COLORIZE_ENGINES` (el de `COLORIZE_ENGINE` siempre está), con su medición en el NAS; la hoja de generación los muestra como tarjetas con su tiempo aproximado, y con los retoques «Colores más limpios» y «Tono de piel natural». Una foto tiene una versión por estilo: en la vista en color, unos chips pasan de una a otra con el mismo fundido (`?v=color&engine=<motor>`), y «Probar otro estilo» abre la hoja con los que faltan. Descargar y borrar actúan sobre el estilo que se ve.
- **Versión restaurada** ([restaurar fotos](restore.md)): comparte `PhotoVariant` (tipo `restored`), `ColorizeJob`, `ColorizeBatch`, el selector de versión y la pantalla de Administración, que pasa a llamarse «Coloreado y restauración». La hoja de coloreado ofrece «Usar la versión restaurada» cuando la hay. Las tareas de restaurar no cuentan para los límites del coloreado, y el selector ya no va dentro del recuadro de coloreado, sino encima de él.
- **Original modificado** (3.4): al girar o recortar una foto, o al reprocesar su escaneo, sus variantes se borran, porque ya no coinciden con ella; basta con volver a generarlas.
