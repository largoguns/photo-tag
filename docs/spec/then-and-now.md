# Antes y ahora

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).

## Objetivo

Hacer hoy una foto del **mismo sitio** que una foto antigua (la plaza del pueblo, la fachada de la casa de los abuelos) y verlas **superpuestas**, pasando de una a otra con un deslizador (*refotografía*).

## Conceptos

- Una **foto actual** («foto de hoy») es una fotografía hecha hoy desde el mismo punto que una foto del catálogo. Pertenece a esa foto («la foto antigua»): no se cataloga, no tiene caras ni votos y no aparece en la galería normal.
- Una foto antigua puede tener varias fotos actuales. Se muestra la más reciente, con chips de fechas para elegir las demás.

## Modelo de datos

**`NowPhoto`** (app `catalog`): `photo` (foto antigua, `CASCADE`), `author` (`SET_NULL`), `taken_at` (fecha del EXIF o de la subida), `incoming_name` (fichero recibido que espera al `worker`), `original_key` (la foto de hoy, reducida y sin EXIF), `aligned_key` (alineada con la antigua, mismas dimensiones), `share_key` y `video_key` (para compartir), `homography` (3 × 3, de la foto de hoy a la antigua), `alignment` (`auto`, `manual` o `none`), `manual_points` (4 + 4 puntos pendientes de aplicar), `latitude`/`longitude` (del EXIF), `status` (`processing`, `ready`, `failed`, con `error`) y `created_at`.

## Hacer la foto actual

En la vista de foto (edición: panel **«Antes y ahora»**; modo vista: en la información), botón **«Hacer la foto de hoy»**, que abre una página a pantalla completa:

### Con la cámara y la foto antigua superpuesta

- La cámara trasera (`getUserMedia`, `facingMode: environment`, a la máxima resolución que dé), con la **foto antigua superpuesta** en semitransparencia («fantasma») para encuadrar desde el mismo punto:
  - opacidad del fantasma (deslizador, por defecto 50 %);
  - alternar entre la foto y sus **bordes** (contornos Canny en blanco, generados en el servidor, más fáciles de hacer coincidir);
  - si la foto antigua es apaisada y el móvil está en vertical, se pide girarlo.
- Botón grande de disparo: `ImageCapture.takePhoto` si está disponible; si no, un fotograma del vídeo.
- Antes de guardar se ve el resultado y se puede repetir.

### Subir una foto

`<input type="file" accept="image/*" capture="environment">`, siempre en la misma página (y la única opción si se deniega la cámara o el navegador no la admite): sirve para fotos de la app de cámara o de otra cámara. Se leen la fecha y el GPS del EXIF.

## Alineación

- `web` recibe la foto (hasta `THEN_NOW_MAX_UPLOAD_MB`), lee su fecha y su GPS del EXIF, la deja en `/data/scans/incoming/now/` (la carpeta de entrada con escritura de las [historias contadas](voice-stories.md)) y crea la `NowPhoto` en `processing`.
- El `worker` (cada `ROTATION_POLL_SECONDS`), con OpenCV:
  1. Corrige la orientación EXIF, la reduce a un máximo de 2000 px y la vuelve a guardar con OpenCV, **sin EXIF**.
  2. Busca puntos característicos en las dos fotos (**ORB**, sobre escala de grises con ecualización CLAHE, porque la antigua puede ser sepia o estar desvaída; AKAZE ya no está en el módulo principal de OpenCV 5) y los empareja (prueba de razón de Lowe).
  3. Calcula una **homografía** con RANSAC. Se acepta con al menos `THEN_NOW_MIN_INLIERS` coincidencias coherentes y una deformación razonable (giro de 30° como mucho, escala entre 1/3 y 3×).
  4. Genera la **versión alineada** con las dimensiones de la foto antigua; lo que queda fuera se rellena con un desenfoque de la propia foto actual.
  5. Genera la imagen y el vídeo para compartir, guarda todo en el volumen de fotos (`now/<uuid>.jpg` con miniaturas, `now/<uuid>.mp4`), borra la entrada y pasa a `ready`.
- Si la alineación automática falla (`alignment = none`), queda lista igualmente, con la foto actual solo escalada y centrada, y el aviso «No se ha podido alinear automáticamente» con **«Alinear a mano»**.

### Alinear a mano

Las dos fotos lado a lado (apiladas en móvil), con **4 puntos numerados** en cada una que se arrastran al mismo sitio (esquinas de una ventana, una farola…), con lupa al arrastrar. Si había alineación, los puntos de la foto de hoy parten de su posición según ella. Con ellos se calcula la homografía y el `worker` regenera la versión alineada y lo de compartir. Sirve también para mejorar una alineación automática.

## Ver

**Comparador** (componente reutilizable, `_comparator.html`, también para [restaurar](restore.md)), en una página a pantalla completa sobre negro (desde el panel, la información o el botón **«Antes y ahora»** de la barra superior del [modo vista inmersivo](screens.md)):

- La foto antigua y la actual alineada superpuestas, con un **deslizador** vertical que se arrastra (en cualquier punto de la imagen) para descubrir una u otra; asa de 44 px y teclado ← → en escritorio.
- Modos: **deslizador** (por defecto), **fundido** (el mismo control cambia la opacidad) y **lado a lado** (apiladas en móvil).
- Rótulos «Antes · 1979» y «Ahora · 2026», y el autor de la foto actual.
- Si hay varias fotos actuales, chips con sus fechas.
- Mientras se alinea: «Alineando la foto de hoy con la antigua…», y la página se recarga sola al terminar.

### Compartir

- **Imagen** con las dos fotos lado a lado (una encima de otra si son apaisadas), rotuladas «Antes · 1979» y «Ahora · 2026».
- **Vídeo corto** (6,5 s) que pasa de una a otra con un barrido y vuelve con un fundido, con ffmpeg como los vídeos de recuerdos.
- Ambos con la hoja de compartir del dispositivo o, si no la hay, como descarga.

## Encaje con el resto

- **Mapa**: los lugares con alguna foto actual llevan una marca, el interruptor **«Antes y ahora»** muestra solo esos, y su panel enlaza al comparador con su miniatura. Si la ubicación de la foto antigua **no está situada** y la foto actual trae GPS, el comparador ofrece a los administradores **«Usar esta posición para situar <ubicación>»** (con confirmación).
- **Galería**: filtro **«Con antes y ahora»** e icono en las miniaturas.
- **Inicio**: tarjeta «Antes y ahora» con la más reciente.
- **Puntos**: +15 por foto actual alineada (automática o a mano), una por foto antigua y usuario; se retiran al borrarla. Logro «Viajero en el tiempo» (5).
- **Auditoría**: `now_photo.create`, `now_photo.align`, `now_photo.delete`.
- **Exportación a Immich**: no se exportan.

## Borrar

El autor o un administrador, con confirmación; borra sus ficheros mediante `FileCleanup` (tipo `now`). Al borrar la foto antigua, se borran sus fotos actuales.

## Privacidad

El EXIF de la foto actual puede llevar la posición exacta de quien la hizo. Se usa solo para la sugerencia de ubicación y **no queda** en los ficheros guardados (los escribe OpenCV de nuevo) ni en lo que se comparte. Los ficheros solo se sirven con sesión.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `THEN_NOW_MIN_INLIERS` | `25` | Coincidencias mínimas para aceptar la alineación automática |
| `THEN_NOW_MAX_UPLOAD_MB` | `25` | Tamaño máximo de la foto subida |

## Tests

- Subida: fecha y GPS del EXIF; tamaño excesivo, fichero que no es foto y sin sesión, rechazados.
- Alineación: con una imagen sintética y una copia suya girada, escalada y con otro tono, la homografía se recupera (error de reproyección pequeño) y la versión alineada tiene las dimensiones de la foto antigua; dos imágenes sin relación no se alinean; giros o escalas excesivos se rechazan; sin alineación queda escalada y centrada, con aviso y sin puntos.
- Alineación a mano con 4 pares de puntos.
- EXIF eliminado del fichero guardado; imagen para compartir; vídeo comprobado con `ffprobe`.
- Comparador (modos y rótulos), galería, Inicio, mapa, sugerencia de ubicación por GPS, puntos, auditoría, permisos de borrado y ficheros con sesión.
- Revisión visual de la cámara con fantasma (cámara simulada de Chromium), del comparador y de la alineación a mano en 390 px y 1440 px.

## Criterios de aceptación

1. Desde el móvil, se abre la cámara con la foto antigua superpuesta y se encuadra desde el mismo punto.
2. Tras disparar, al poco la foto de hoy aparece alineada con la antigua y se pasa de una a otra con un deslizador.
3. Si no se alinea sola, se puede alinear marcando 4 puntos.
4. Se puede compartir una imagen o un vídeo corto «Antes y ahora».
5. El mapa muestra dónde hay «antes y ahora».
6. Las fotos actuales guardadas o compartidas no llevan la posición GPS de quien las hizo.

## Fuera de alcance

- Guiar el encuadre con indicaciones automáticas.
- Fotos actuales de sitios sin foto antigua.
- Realidad aumentada o modelos 3D.
