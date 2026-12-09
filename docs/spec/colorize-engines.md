# Más motores de coloreado

> Especificación de funcionalidad. Amplía [coloreado](colorize.md) (sección 3, motores).

## Objetivo

Hoy hay dos motores, mostrados como estilos: **«Natural»** (`zhang2016`) y **«Más vivo»** (`ddcolor`, DDColor tiny). Se quieren **más estilos de coloreado**, siempre que funcionen en el NAS:

- **CPU**: Intel Core i3-6100 (2 núcleos, 4 hilos, 3,7 GHz, AVX2), sin GPU.
- **RAM**: 8 GB, compartidos con OpenMediaVault, PostgreSQL, Navidrome, Jellyfin y el resto de servicios.

Además, mejorar el resultado de **todos** los motores con retoques que no necesitan modelos nuevos, y poder **comparar** estilos en una misma foto.

## Principios

- **Mismas reglas que los motores actuales**: modelos convertidos a ONNX y ejecutados con OpenCV (`cv2.dnn`), sin dependencias nuevas; el modelo solo aporta los canales de color (`a`, `b`) y la foto conserva su luminancia y su detalle; el original nunca se toca.
- **Nada que el NAS no aguante**: cada motor declara su coste y la aplicación mide en el propio NAS cuánto tarda y cuánta memoria usa. Un motor que se pasa de los límites no se ofrece a los usuarios.
- **Nunca se descarga nada en tiempo de ejecución** (ver «Modelos grandes»).
- Los motores se muestran como **estilos**, sin el nombre de sus autores, como hasta ahora.

## Motores nuevos

| Motor | Estilo («Estilo» en los formularios) | Modelo | Coste previsto en el NAS |
|---|---|---|---|
| `zhang2017` | **Guiado** | «Real-Time User-Guided Image Colorization» (Zhang et al., SIGGRAPH 2017) | Ligero: 1–3 s, < 500 MB |
| `deoldify` | **Fotos antiguas** | DeOldify, variante *stable* (pensada para retratos y fotos antiguas) | Pesado: 20–60 s, 1,5–3 GB |
| `ddcolor_large` | **Más vivo · alta calidad** | DDColor, modelo grande del artículo (ConvNeXt-L) | Pesado: 30–90 s, 2–3 GB |
| `blend` | **Equilibrado** | Combinación de `zhang2016` y `ddcolor` (ver más abajo) | Ligero: suma de los dos |

Los costes son estimaciones: los reales se miden con `colorize_benchmark` (ver «Control de recursos») y deciden si cada motor se ofrece.

### `zhang2017` · Guiado

- Mismo enfoque y peso que `zhang2016`, pero el modelo admite **pistas de color**: puntos de la foto con el color que debe tener («este vestido era azul»). El resto de la foto se colorea en coherencia con ellas.
- **Sin pistas**, colorea solo, como un motor automático más.
- Entrada: luminancia, canales `a`/`b` de las pistas y máscara de dónde hay pista, a 256 × 256; salida `a`/`b`. Pesos de los autores ([richzhang/colorization](https://github.com/richzhang/colorization), `siggraph17`, BSD-2-Clause), convertidos con `scripts/agents/convert_zhang2017.py` como los de `zhang2016` (pesos en float16, cálculo en float32), para que quepan en el repositorio.

**Pistas de color (interfaz):**

- Al elegir el estilo «Guiado», la hoja de generación muestra la foto y el texto «Toca la foto para indicar un color (opcional)».
- Cada toque añade un punto: se elige su color en una paleta (rojo, naranja, amarillo, verde, azul, morado, rosa, marrón, negro, blanco, gris y tres tonos de piel) o con el selector de color del sistema. Se ve como un círculo del color elegido con borde blanco; tocarlo permite cambiarlo o quitarlo.
- Hasta 30 pistas. Se guardan en las opciones de la tarea (coordenadas normalizadas y color en Lab) y en la variante, de modo que «Volver a generar» con este estilo parte de las pistas anteriores para retocarlas.
- Cada pista ocupa un pequeño disco (radio de 2 píxeles a la resolución del modelo), como en el artículo.
- Móvil: la hoja pasa a pantalla completa con la foto arriba y la paleta en una fila al alcance del pulgar; escritorio: foto a la izquierda y paleta a la derecha.

### `deoldify` · Fotos antiguas

- Modelo pensado específicamente para restaurar el color de fotos antiguas, con buenos tonos de piel en retratos. Trabaja a la resolución indicada por su «render factor» (por defecto 35 → 560 px; `COLORIZE_DEOLDIFY_RENDER_FACTOR`).
- DeOldify entrega una imagen RGB: se convierte a Lab y se usan solo sus canales `a`/`b` con la luminancia original, como en el resto de motores.
- Pesos *stable* de [jantic/DeOldify](https://github.com/jantic/DeOldify) (licencia del repositorio, a comprobar y anotar en `NOTICE.md`), convertidos con `scripts/agents/convert_deoldify.py` (spectral norm integrada en los pesos, ONNX, pesos en int8 por canal donde haga falta y cálculo en float32), comprobando la diferencia con el original en PyTorch como se hizo con DDColor.

### `ddcolor_large` · Más vivo, alta calidad

- El mismo DDColor que el motor actual, con el modelo grande. Colores más ricos y mejor separación de objetos que la versión *tiny*, a cambio de mucho más tiempo.
- Pesos del artículo ([piddnad/DDColor](https://github.com/piddnad/DDColor), Apache-2.0), convertidos con una variante de `scripts/agents/convert_ddcolor.py`.
- **Desactivado por defecto**: solo se ofrece si se incluye en `COLORIZE_ENGINES` y pasa el control de recursos.

### `blend` · Equilibrado

- Ejecuta `zhang2016` y `ddcolor` y combina sus canales `a`/`b`: la media ponderada (`COLORIZE_BLEND_WEIGHT`, por defecto 0,5) fuera de las caras y, **dentro de los recuadros de cara**, solo `zhang2016`, que es más prudente con la piel.
- Las caras son las de la foto (detectadas o añadidas a mano), con un borde difuminado para que no se note la transición.
- No necesita modelos nuevos.

## Retoques para todos los motores

Pasos opcionales tras el modelo, antes de unir el color a la luminancia original. Se ofrecen en la hoja de generación como casillas, activadas por defecto, y se guardan en las opciones de la variante:

1. **Suavizar el color** («Colores más limpios»): filtro guiado (He et al.) de los canales `a`/`b` usando como guía la luminancia original a resolución completa. Quita manchas y evita que el color «se salga» de los bordes. Implementado con filtros de caja de OpenCV (sin `opencv-contrib`); radio y regularización como constantes con nombre.
2. **Corregir la piel** («Tono de piel natural»): dentro de las caras de la foto (elipse inscrita en cada recuadro, con borde difuminado), acerca el tono a un rango de piel natural en Lab (limitando el ángulo de tono y la croma) y mezcla con el resultado del modelo al 60 %. No toca nada fuera de las caras.

Estos retoques también se aplican a las versiones generadas con los motores actuales a partir de ahora (las existentes no cambian hasta que se regeneren).

## Control de recursos

### Medición en el NAS

- Comando `python manage.py colorize_benchmark [--engine NOMBRE]`: ejecuta cada motor disponible sobre una imagen de prueba de 2000 × 1500 en un **proceso aparte** (para medir solo ese motor) y guarda el tiempo y la memoria máxima (`resource.getrusage`, `ru_maxrss`) en `ColorizeEngineBenchmark` (motor, segundos, MB, fecha, versión del modelo).
- Se ejecuta también **solo**, de noche, la primera vez que el `worker` arranca con un motor nuevo o con otra versión de su modelo.
- Un motor **se ofrece a los usuarios** solo si:
  - está en `COLORIZE_ENGINES` (por defecto `zhang2016,ddcolor,zhang2017,deoldify,blend`) y su modelo está presente;
  - tiene medición y no supera `COLORIZE_MAX_SECONDS` (por defecto 180) ni `COLORIZE_MAX_MEMORY_MB` (por defecto 3000).
- Los administradores ven todos los motores disponibles, con un aviso en los que superan los límites o no se han medido.
- En la hoja de generación, cada estilo muestra su **tiempo aproximado** a partir de la medición («unos 40 s»).

### Ejecución

- Se mantiene **una tarea de coloreado a la vez**.
- Cada motor declara si es **pesado** (`deoldify`, `ddcolor_large`). Una tarea pesada **no empieza** mientras haya una tarea de vídeo en marcha, y viceversa: espera en la cola (las ligeras siguen como hoy).
- Hilos de OpenCV limitados con `COLORIZE_THREADS` (por defecto 3), para dejar un hilo libre al resto del NAS.
- Los modelos ligeros siguen en caché en memoria. Los pesados se cargan al empezar la tarea y **se liberan al terminar**, para no ocupar gigas de RAM entre una tarea y otra.
- Tiempo máximo por tarea: el de cada motor (`COLORIZE_MAX_SECONDS` más un margen del 50 %), en lugar del general de 180 s, para los pesados.
- El estilo **«Hecha fuera»** (motor `external`, [versiones hechas fuera](external-versions.md)): una versión en color editada fuera de PhotoTag y subida por un administrador; como mucho una por foto, convive con los demás estilos.
- El estilo de pago **«IA de Google»** ([ai-editing-gemini.md](ai-editing-gemini.md)) no se mide ni es pesado: lo hace Google, y sus tareas tienen su propio turno, con su cola nocturna y su presupuesto. Aparece en las tarjetas de estilos con su precio, solo para administradores y si el motor está configurado.
- La medición y estas reglas de tareas pesadas se comparten con [restaurar con IA](restore-ai.md): sus pasos se miden igual (`restore_benchmark`) y sus tareas son pesadas (no coinciden con un vídeo ni con otra tarea pesada).
- **Límite de memoria del `worker`** en `docker-compose.yml` (`mem_limit`, por defecto 4 GB, `WORKER_MEM_LIMIT`), para que, si algo se dispara, Docker detenga el `worker` y no el NAS entero. Documentarlo en la guía de despliegue.

## Modelos grandes

GitHub no admite ficheros de más de 100 MB, y aunque se cuanticen, `deoldify` y `ddcolor_large` probablemente no quepan.

- Los modelos se publican como **adjuntos de una Release del propio repositorio** (`models-v1` los grandes, `models-v2` los que antes estaban en el repositorio; ningún modelo va ya en el repositorio), con su sha256 en `models/remote.json` (nombre, URL, tamaño, sha256, licencia y revisión de origen).
- Viven en la carpeta del NAS **`HOST_MODELS_DIR`** (`/data/models`, `REMOTE_MODELS_DIR`) y los descarga el servicio de un solo uso **`models`** en cada despliegue, comprobando el sha256 ([restaurar con IA](restore-ai.md#modelos-ya-convertidos-descargados-al-desplegar-en-una-carpeta-del-nas)); ya no se descargan al construir la imagen. Nunca en tiempo de ejecución.
- Si la descarga falla, el despliegue **no falla**: el motor simplemente queda no disponible (y se ve así en Administración).
- `scripts/agents/` incluye cómo convertir cada modelo y subirlo a la Release, y `models/NOTICE.md` recoge origen, licencia, sha256, conversión y comprobación de cada uno, como los actuales.

## Comparar estilos

- En la vista en color, si la foto tiene versiones de **varios estilos**, el panel muestra un selector de estilo (chips: «Natural», «Más vivo», «Guiado»…) para pasar de una a otra con el mismo fundido que «Original / Color» ([vista inmersiva y fundido](immersive-view-and-color-fade.md)). La URL lo conserva (`?v=color&engine=deoldify`).
- Botón **«Probar otro estilo»**, que abre la hoja de generación con los estilos que aún no tiene la foto.
- Se mantiene una variante por foto y estilo. Por defecto se muestra la más reciente, como hoy.
- El coloreado en lote (página de evento y selección de la galería) permite elegir cualquier estilo ofrecido; los pesados avisan del tiempo total estimado antes de confirmar («unas 2 h para 120 fotos, de noche si hay vídeos en marcha»).

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `COLORIZE_ENGINES` | `zhang2016,ddcolor,zhang2017,deoldify,blend` | Motores que se pueden ofrecer (además deben pasar el control de recursos) |
| `COLORIZE_MAX_SECONDS` | `180` | Tiempo máximo medido para ofrecer un motor |
| `COLORIZE_MAX_MEMORY_MB` | `3000` | Memoria máxima medida para ofrecer un motor |
| `COLORIZE_THREADS` | `3` | Hilos de OpenCV para el coloreado |
| `COLORIZE_DEOLDIFY_RENDER_FACTOR` | `35` | Resolución de trabajo de `deoldify` (× 16 px) |
| `COLORIZE_BLEND_WEIGHT` | `0.5` | Peso de `ddcolor` en `blend` fuera de las caras |
| `WORKER_MEM_LIMIT` | `4g` | Límite de memoria del contenedor `worker` |

## Tests

- Cada motor nuevo, con su modelo real (tests marcados como lentos): una imagen en escala de grises produce color, y la salida tiene las dimensiones y la luminancia del original.
- `zhang2017`: con una pista azul en una zona uniforme, esa zona sale azul; sin pistas, funciona como motor automático; las pistas se guardan y se recuperan al regenerar.
- `blend`: fuera de las caras, la media de los dos motores; dentro, solo `zhang2016`; transición sin saltos (con motores simulados de color constante).
- Retoques: el filtro guiado no cambia una imagen de color uniforme y reduce el «derrame» de color en un borde sintético; la corrección de piel solo cambia píxeles dentro de las caras.
- Control de recursos: un motor sin medición o por encima de los límites no se ofrece a usuarios y sí a administradores con aviso; las tareas pesadas esperan a que termine un vídeo; los modelos pesados se liberan al acabar.
- Modelos grandes: con `remote.json` y un sha256 incorrecto, el motor queda no disponible sin romper la construcción.
- Interfaz: selector de estilos con varias variantes; «Probar otro estilo» ofrece solo los que faltan; tiempos estimados en la hoja; revisión visual de la hoja de pistas en 390 px y 1440 px.

## Criterios de aceptación

1. Tras desplegar, Administración muestra cada motor con su tiempo y memoria medidos en el NAS, y solo se ofrecen los que cumplen los límites.
2. Con el estilo «Guiado», marcando que un vestido era azul, la versión en color lo pinta azul y el resto de la foto encaja.
3. Las fotos antiguas con caras salen con tonos de piel naturales con «Fotos antiguas» y con los retoques activados.
4. Una misma foto puede tener varias versiones en color y se pasa de una a otra con un fundido.
5. Mientras se colorea con un motor pesado, la web sigue respondiendo y no se ejecuta a la vez ningún vídeo.
6. El NAS nunca se queda sin memoria por el coloreado: el `worker` tiene su límite.

## Fuera de alcance

- Coloreado por foto de referencia (*exemplar-based*).
- Motores que necesiten GPU o detectores de objetos (InstColorization, ColTran, BigColor…).
- Proponer y votar los colores de las pistas entre la familia (de momento, las pistas son de quien genera la versión).

## Adaptaciones al repositorio

Algunos puntos se han concretado al implementarla:

- **Motores**: `scanner/services/colorize.py`. Cada motor declara sus ficheros (`MODELS`), si es pesado (`heavy`) y si admite pistas (`hints`). La versión del modelo para la medición es el comienzo del sha256 de sus ficheros (la de `blend`, la de sus dos partes).
  - Los ofrecidos son los de `COLORIZE_ENGINES` más el de `COLORIZE_ENGINE`, que siempre cuenta como configurado.
- **`zhang2017` · Guiado**: la máscara de las pistas vale 1 donde hay pista y 0 donde no. Se comprobó con el modelo real: con la convención de ±0,5 del código de entrenamiento, una pista azul en un vestido no lo pinta. Pesa 68 MB (float16) y va en el repositorio.
- **`deoldify` · Fotos antiguas**: convertido desde el código de los autores (fastai 1.0.60, torch 1.11) a 560 × 560. La normalización de ImageNet y su inversa van dentro del grafo, y la salida RGB se pasa a Lab para quedarse con `a` y `b`. `COLORIZE_DEOLDIFY_RENDER_FACTOR` cambia el tamaño de entrada (× 16 px).
  - Ocupa 240 MB (33 tensores en int8), así que va a la Release.
  - En un PC de escritorio tarda unos 18 s y su pico de memoria es de 2,5 GB.
- **`ddcolor_large`**: el mismo script que `ddcolor` con el argumento `large` (87 tensores en int8, 241 MB, a la Release). En un PC de escritorio pasa de 3000 MB (3,3 GB): con los límites por defecto no se ofrecería aunque se configurase.
- **`blend` · Equilibrado**: en las caras se usan sus recuadros (rellenos y difuminados), no elipses.
- **Retoques**:
  - Las opciones `clean` y `skin` de la tarea, activadas por defecto (también en lote). La hoja los envía siempre, con `retouch_sent` para distinguir «desmarcado» de «no enviado».
  - El filtro guiado trabaja con la luminancia en 0–1, con un radio de 1/60 del lado corto (como mínimo 4 px), que es más o menos lo que se «sale» el color de una celda del modelo, y `eps` = 0,001.
  - La piel natural limita el tono a 25–70° y la croma a 8–35, y se mezcla al 60 % dentro de una elipse por cara con el borde difuminado (el 15 % del tamaño de la cara). La máscara se corta por debajo del 1 %, de modo que fuera de las caras no cambia nada.
  - El orden de los pasos es: modelo, intensidad, limpiar y piel.
- **Medición**: `catalog/services/colorize_engines.py` y el modelo `ColorizeEngineBenchmark` (motor, versión del modelo, segundos, MB, error y fecha). Se usa la medición más reciente de la versión actual del modelo.
  - `colorize_benchmark` acepta `--engine`, `--pending` (solo los no medidos) y `--child` (interno: mide en ese proceso e imprime un JSON).
  - Una medición que tarda más de 3 veces `COLORIZE_MAX_SECONDS` o que termina mal (por ejemplo, la mata la memoria) queda como error, y ese motor no se ofrece.
  - El `worker` mide **los ligeros nada más arrancar**, para que tras desplegar no desaparezcan los estilos de siempre hasta la noche, y todos los que falten a las 3:15.
  - Los administradores ven en «Coloreado y restauración» cada motor con su tiempo, su memoria, la fecha y su estado: «Se ofrece», «Pesado», «No configurado» o el aviso de por qué no se ofrece.
- **Ejecución**:
  - Una tarea pesada no se toma mientras haya un vídeo en marcha (las ligeras siguen), y un vídeo no empieza mientras corre una tarea pesada.
  - El tiempo máximo de las pesadas es el mayor entre `COLORIZE_JOB_TIMEOUT_SECONDS` y `COLORIZE_MAX_SECONDS` × 1,5.
  - `COLORIZE_THREADS` se aplica solo mientras se colorea y luego se restablece. Los modelos ligeros se quedan en caché (hasta 3); los pesados se cargan en cada tarea y se liberan al acabar.
  - Antes de cargar un modelo pesado se vacía la caché de los ligeros y se devuelve la memoria al sistema (`malloc_trim`); al terminar, también. Medido con los límites del NAS (2 núcleos, 4 GB):
    - Los ligeros en caché ocupan unos 2 GB.
    - Con DeOldify encima, Docker mataba el `worker`.
    - Así, el pico se queda en 2,5 GB y, tras la tarea, el proceso vuelve a unos 300 MB.
- **Modelos grandes**: `models/remote.json` y `scripts/fetch_models.py` (solo biblioteca estándar), que el Dockerfile ejecuta antes de copiar el código. Esa capa se reutiliza mientras no cambie `remote.json`. Los ficheros están en `.gitignore` y `.dockerignore`.
  - Cómo convertir y publicar: `scripts/agents/publish_models.md`. Hasta que se publique la Release, la descarga falla y esos dos motores quedan no disponibles.
- **Pistas (interfaz)**: se guardan en las opciones como `x`, `y` (0–1), `a`, `b` y el color elegido (`#rrggbb`), para volver a mostrarlas al regenerar.
  - Al regenerar se parte de las pistas de la versión «Guiado» de la foto.
  - El selector de color del sistema es la última muestra de la paleta.
- **Comparar estilos**: la vista de foto lleva una imagen por versión en color, y la actual se marca con `data-current`. La URL de cada imagen lleva `engine=`.
  - El selector de versión enlaza a la del estilo que se ve.
  - Al terminar una tarea, la página pasa a la versión de ese estilo.
- **Lote**: la hoja muestra los estilos como tarjetas con el tiempo total para esas fotos. En los pesados añade «de noche si hay vídeos en marcha».
