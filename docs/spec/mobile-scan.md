# Escanear con el móvil

> Especificación de funcionalidad. Añade a [Subir](scanner.md#entrada) una forma de digitalizar fotos en papel **con la cámara del móvil**, sin escáner: varias tomas guiadas que PhotoTag endereza, alinea y une **quitando los reflejos**, al estilo de Google PhotoScan. El resultado entra en el procesado de siempre (caras, duplicados, catalogación).

## Objetivo

Parte de la familia tiene fotos en papel (sueltas y en álbumes) pero no tiene escáner. Una foto normal hecha con el móvil a una copia sale torcida, con la mesa alrededor y, sobre todo, con **brillos** del papel o del plástico del álbum.

Se añade **«Escanear con el móvil»**:

1. El usuario coloca la foto (o la página del álbum) sobre una mesa.
2. La aplicación le guía para hacer **5 tomas**: una centrada y cuatro inclinando un poco el móvil hacia cada esquina. Como el brillo cambia de sitio en cada toma, se puede eliminar.
3. El `worker` detecta la copia en cada toma, las alinea, endereza la perspectiva y las **funde** tomando de cada zona las tomas sin reflejo.
4. El resultado es una **foto suelta** o una **página de álbum** (que se separa en fotos como un escaneo) y sigue el procesado normal.

Debe funcionar en **Android y iPhone**, para **fotos sueltas y páginas de álbum**, y aguantar sesiones largas (decenas o cientos de fotos seguidas).

## Principios

- **Cualquier colaborador** puede usarlo, como «Subir».
- **Sin dependencias nuevas** en el servidor: OpenCV y numpy, que ya están. En el cliente, JS propio (sin OpenCV.js).
- **El procesado pesado va en el servidor.** El móvil solo guía y captura.
- **Las fotos nunca salen de PhotoTag**: se suben con sesión, como cualquier subida.
- **Se conserva lo necesario para rehacer**: la imagen fundida completa es el «escaneo» original (permite el recorte manual de siempre). Las tomas sueltas se guardan un tiempo limitado.
- Mobile-first: pensado para el móvil en vertical. En el ordenador no se ofrece la captura (ver «Interfaz»).

## Captura

### Dónde

- Pantalla **«Subir»**: nueva tarjeta destacada **«Escanear con el móvil»**, la primera en el móvil.
- Al entrar se elige el tipo: **«Foto suelta»** o **«Página de álbum»** (con varias fotos). Se recuerda la última elección.
- La primera vez (y desde «Consejos» siempre) se muestran consejos breves con ilustración:
  - la foto sobre una **superficie oscura y mate** (una mesa oscura, un trapo, una cartulina negra), que contraste con el borde de la copia;
  - **luz difusa**: mejor junto a una ventana de día que bajo una lámpara del techo;
  - el móvil **paralelo a la mesa** y la copia ocupando casi todo el marco;
  - en álbumes con plástico, el brillo será mayor: si las fotos se pueden sacar sin dañarlas, mejor sueltas.

### Modo guiado (por defecto)

Cámara a pantalla completa (`getUserMedia`, cámara trasera, la mayor resolución posible: `width: {ideal: 4096}, height: {ideal: 3072}`, como en [antes y ahora](then-and-now.md)), con:

- un **marco guía** con la proporción del tipo elegido (foto suelta: se adapta a la vertical u horizontal; página: más grande, casi a pantalla completa);
- un **punto central** y **cuatro puntos** cerca de las esquinas del marco;
- texto de ayuda arriba: «Encaja la foto en el marco» → «Inclina el móvil hacia el punto ↖».

Secuencia:

1. **Toma central**: con el móvil quieto y la foto dentro del marco, se dispara sola (o con el botón).
2. **Cuatro tomas inclinadas**: se ilumina un punto de esquina cada vez y se pide inclinar el móvil hacia él unos 10–15°, sin mover la foto. Cuando la inclinación está en rango y el móvil está quieto ~0,4 s, se dispara sola con un clic visual y una vibración corta. El punto se marca con ✓ y se pasa al siguiente.
3. Al terminar, miniatura de la toma central con «Usar» (por defecto, a los 2 s) y «Repetir».

Detalles:

- **Inclinación**: con `DeviceOrientationEvent` (giroscopio), tomando como referencia la orientación de la toma central. En iPhone hay que pedir permiso (`DeviceOrientationEvent.requestPermission()`) al pulsar «Empezar»; si se deniega o no hay giroscopio, cada punto se dispara con el botón y el texto explica hacia dónde inclinar.
- **Quietud**: diferencia entre fotogramas consecutivos del vídeo reducido a 64 px (y, si hay, `DeviceMotionEvent`) por debajo de un umbral.
- **Disparo**: con `ImageCapture.takePhoto()` cuando existe (Android/Chrome: resolución completa del sensor); si no (iPhone/Safari), el fotograma del vídeo a la resolución de la pista, en JPEG de calidad 92. Se reutiliza `takeShot` de antes y ahora.
- **Linterna** (`torch`) desactivada siempre: produce justo el brillo que se quiere evitar.
- Se puede saltar una esquina («Saltar») si no hay forma de evitar una sombra. Con al menos 3 tomas se procesa.

### Modo cámara del sistema (alternativa)

Para móviles en los que el modo guiado no funcione bien o cuando se quiera la máxima resolución en iPhone:

- Botón «Usar la cámara del móvil» en la pantalla de captura.
- Se piden **de 3 a 5 fotos** de la misma copia con la cámara nativa (`<input type="file" accept="image/*" capture="environment">`, una cada vez, o elegidas de la galería con `multiple`), con instrucciones: «Haz una foto centrada y otras inclinando un poco el móvil hacia cada esquina».
- El servidor las procesa igual que las del modo guiado.

### Sesión continua

- Tras «Usar», la tanda de tomas se **sube en segundo plano** y la pantalla vuelve al marco para la **siguiente foto** al instante. Un contador arriba: «12 escaneadas · 2 subiendo».
- Las subidas pendientes van en cola en el cliente (en memoria y, para no perderlas si se recarga, en IndexedDB) con reintentos. Si se cierra la app con subidas pendientes, al volver se reanudan.
- Botón «Terminar» con el resumen de la sesión y enlace a «Mis subidas».
- Las tomas se suben con el JPEG tal cual (sin recomprimir de nuevo). Se avisa una vez si la conexión es móvil (`navigator.connection.type`, cuando existe): «Cada foto ocupa unos 15–25 MB; mejor con wifi».

## Procesado (worker)

Nuevo servicio `scanner/services/mobile_scan.py`. Entrada: una tanda de 3 a 5 imágenes de la misma copia; la primera es la central.

1. **Leer**: decodificar, aplicar la orientación EXIF y quitar metadatos. Reducir una copia a ~1600 px para el análisis.
2. **Descartar tomas movidas**: varianza del laplaciano de cada toma; se descarta la que esté por debajo del 50 % de la mejor. Si quedan menos de 2, se sigue con la mejor sola (sin quitar brillos) y se avisa.
3. **Detectar la copia** en la toma central: el cuadrilátero convexo más grande que contraste con el fondo, con las funciones de `scanner/services/perspective.py`. En «Página de álbum», el cuadrilátero de la página; si no se encuentra, el marco guía (todo el encuadre de la toma). Si en «Foto suelta» no se encuentra, la tanda queda en error con el consejo de la superficie oscura (ver «Errores»).
4. **Alinear** cada toma con la central: puntos característicos (ORB o AKAZE) dentro de la copia, emparejados y con homografía por RANSAC; afinado con `cv2.findTransformECC` (`MOTION_HOMOGRAPHY`) sobre la luminancia reducida. Una toma que no se alinea (pocos emparejamientos o correlación baja) se descarta.
5. **Enderezar**: todas las tomas alineadas se llevan, con la misma transformación, del cuadrilátero de la copia a un rectángulo. Tamaño: el de los lados del cuadrilátero en la toma central, con un máximo de `MOBILE_SCAN_MAX_SIDE` (6000 px).
6. **Igualar la exposición**: ganancia por canal de cada toma respecto a la central, calculada sobre los píxeles sin brillo.
7. **Máscara de brillo** de cada toma: píxeles muy claros y poco saturados (`V > 0,90` y `S < 0,18` en HSV, umbrales en ajustes) que además son más claros que la mediana de las demás tomas en ese punto; dilatada unos píxeles y suavizada.
8. **Fundir**: cada píxel es la media ponderada de las tomas, con peso 0 donde esa toma tiene brillo, y más peso cuanto más nítida es la toma en esa zona (laplaciano local). Los pesos se suavizan para que no haya costuras. Donde **todas** tienen brillo, se usa la toma más oscura en ese punto y la zona se apunta como «brillo sin resolver».
9. **Guardar el escaneo**: la imagen fundida y enderezada, en JPEG de calidad 95, va a `inbox` como una subida normal:
   - **Foto suelta** → tipo `single` con el recorte ya hecho (la foto es la imagen entera). Como el original es la imagen ya enderezada, el recorte manual y el modo Perspectiva siguen funcionando sobre ella.
   - **Página de álbum** → tipo `scan`: se separa en fotos con el procesado de siempre, con el ajuste de fondo de abajo.
10. **Tomas sueltas**: se guardan en `/data/scans/mobile/<sha256 de la tanda>/` durante `MOBILE_SCAN_KEEP_SHOTS_DAYS` (30) días, por si hay que rehacer la fusión (`process_scans --force` las usa si siguen ahí), y después se borran solas. La imagen fundida, como todo escaneo, se conserva siempre.

Recursos: se procesa por bloques para que la memoria no pase de `MOBILE_SCAN_MAX_MEMORY_MB` (1500) con 5 tomas de 12 MP; el tiempo previsto es de 10 a 30 s por tanda en el NAS (a medir). Las tandas entran en la cola del escáner, una detrás de otra, sin bloquear las demás tareas ligeras.

### Separar fotos de una página de álbum

El separador actual supone el **fondo blanco** de la tapa del escáner. Las páginas de álbum suelen ser oscuras, de color o con textura. Para las páginas que vienen del móvil:

- El color de fondo se **estima** en el borde de la página (mediana de una franja del 3 % en los cuatro lados) en lugar de suponer blanco, y la umbralización separa lo que se aparta de ese color (distancia en Lab) en lugar de lo que es más oscuro que el blanco.
- Si se detectan 0 fotos, la página entera se guarda como una sola foto y el escaneo va a revisión («No se han podido separar las fotos de la página»), donde un administrador las añade con [«Añadir foto»](scanner.md#añadir-una-foto-a-mano).
- Los motivos de revisión de siempre (menos de 1 o más de 6 fotos, solapes…) se aplican igual.

### Errores y avisos

La subida queda con su estado (`Upload`) y, en «Mis subidas», con un mensaje claro y un consejo:

| Situación | Mensaje |
|---|---|
| No se encuentra la copia (foto suelta) | «No encuentro los bordes de la foto. Ponla sobre una superficie oscura y vuelve a intentarlo.» |
| Todas las tomas movidas salvo una | «Casi todas las tomas han salido movidas: se ha usado la mejor, sin quitar brillos.» |
| Brillo sin resolver > 2 % de la foto | «Queda algo de brillo que no se ha podido quitar. Prueba con la luz de lado.» (la foto se guarda igual) |
| Una toma no se alinea | Se descarta en silencio; con menos de 2 tomas útiles, como «tomas movidas». |

Los avisos que no impiden guardar la foto la mandan a revisión solo si el brillo sin resolver supera el 10 %.

## Datos

- `Upload.Kind` añade **`mobile_single`** («Foto suelta con el móvil») y **`mobile_page`** («Página de álbum con el móvil»).
- `MobileScanBatch`: subida, usuario, tipo, número de tomas recibidas y usadas, ruta de las tomas (mientras se conservan), fecha de borrado de las tomas, porcentaje de brillo sin resolver, avisos, tiempo de proceso.
- El `Scan` resultante guarda el origen (`source = mobile`) para mostrarlo en el panel «Escaneo de origen» («Escaneada con el móvil · 5 tomas»).
- Las tandas se reciben en una vista nueva (`POST /upload/mobile/`) con de 3 a 5 ficheros, cada uno de hasta `UPLOAD_MAX_MB`, validados como JPEG o PNG. HEIC no se acepta en el servidor: si el iPhone lo da en el modo cámara del sistema, el cliente lo convierte a JPEG dibujándolo en un `canvas` (Safari sabe abrirlo); si no puede, se explica cómo elegir «Más compatible» en Ajustes → Cámara → Formatos. Duplicados: el SHA-256 de la tanda (de las tomas concatenadas) evita procesar dos veces la misma; los duplicados de foto los detecta el procesado normal (dHash).

## Interfaz

- **«Subir»**: tarjeta «Escanear con el móvil» (icono `photo_camera`), primera en pantallas estrechas. En el ordenador se muestra con el texto «Ábrelo desde el móvil» y la dirección de PhotoTag; la captura solo se ofrece si hay cámara trasera (`enumerateDevices`) y pantalla táctil.
- **Pantalla de captura**: a pantalla completa, sin barra de navegación; arriba, ✕ (salir), el tipo (Foto suelta / Página) y «Consejos»; abajo, el botón de disparo grande, «Usar la cámara del móvil» y el contador de la sesión. Funciona en vertical; en horizontal se adapta el marco.
- **«Mis subidas»**: las tandas del móvil con su miniatura, estado y avisos; al terminar, enlace a la foto o fotos.
- Accesible: textos de ayuda en `aria-live`, botón de disparo siempre disponible (el disparo automático es una ayuda), y con `prefers-reduced-motion` sin animaciones de los puntos.

## Puntos

Como cualquier subida: **5 puntos por foto** procesada ([gamificación](gamification.md)), no por tanda ni por toma; nada si es un posible duplicado.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `MOBILE_SCAN_MAX_SIDE` | `6000` | Lado mayor máximo de la imagen fundida |
| `MOBILE_SCAN_KEEP_SHOTS_DAYS` | `30` | Días que se guardan las tomas sueltas |
| `MOBILE_SCAN_MAX_MEMORY_MB` | `1500` | Memoria máxima del procesado de una tanda |
| `MOBILE_SCAN_GLARE_V` / `MOBILE_SCAN_GLARE_S` | `0.90` / `0.18` | Umbrales de la máscara de brillo |

## Tests

Con imágenes **sintéticas** generadas en el test (una foto de prueba pegada sobre un fondo oscuro con perspectiva distinta en cada toma y una mancha de brillo blanca en un sitio distinto en cada una):

- La fusión elimina el brillo: diferencia media con la foto de prueba por debajo de un umbral, y sin brillo en ninguna de las zonas donde lo había en alguna toma.
- La geometría es correcta: la imagen fundida tiene la proporción de la copia y sus esquinas coinciden con las de la foto de prueba (error pequeño).
- Una toma movida (con desenfoque de movimiento) se descarta; con todas movidas menos una, se usa la mejor y se avisa.
- Una toma de otra foto distinta no se alinea y se descarta.
- Brillo en el mismo sitio en todas las tomas: se apunta como brillo sin resolver y se avisa por encima del 2 %.
- Sin copia detectable sobre un fondo del mismo color: error con su mensaje.
- **Página de álbum** con fondo negro, de color y con textura, con 2 a 4 fotos: se separan correctamente; con 0 detectadas, una sola foto y a revisión.
- La subida acepta 3 a 5 ficheros, rechaza menos o más, y no procesa dos veces la misma tanda.
- Las tomas se borran pasados los días configurados; la imagen fundida se conserva.
- La foto resultante pasa por el procesado normal (caras, dHash, orientación) y puntúa 5 por foto.
- Memoria por debajo del límite con 5 tomas de 12 MP.
- Revisión **en dispositivos reales**: Android (Chrome) y iPhone (Safari, con la PWA instalada y sin instalar), modo guiado y modo cámara del sistema, foto suelta brillante y página de álbum con plástico; capturas del resultado antes y después en el PR.

## Criterios de aceptación

1. Con un Android y con un iPhone, un colaborador escanea una foto brillante en unos 10 segundos y el resultado sale recto, sin la mesa y sin el reflejo.
2. Una página de álbum de fondo oscuro con 3 fotos se convierte en 3 fotos separadas.
3. Se pueden escanear 30 fotos seguidas sin esperar a que se suban, y ninguna se pierde aunque se recargue la página.
4. Si algo sale mal (sin bordes, movida, brillo que no se va), el colaborador recibe un mensaje que le dice qué hacer.
5. Las fotos escaneadas con el móvil se catalogan, se votan y se restauran igual que las escaneadas.

## Fuera de alcance

- Procesar en el propio móvil (OpenCV.js o similar).
- Detectar la copia en tiempo real en el visor (el marco guía basta).
- Negativos y diapositivas.
- Una app nativa.

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `scanner.md`: los tipos de subida nuevos, el fondo estimado para las páginas del móvil y el origen «móvil» del escaneo.
- `screens.md`: la tarjeta en «Subir» y la pantalla de captura.
- `security.md`: la vista de subida de tandas (con sesión y CSRF) y las tomas temporales.
- `docs/deployment.md`: la carpeta `/data/scans/mobile/` y las variables nuevas.
