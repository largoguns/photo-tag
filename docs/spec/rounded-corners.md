# Fotos con esquinas redondeadas: recortar sin perder imagen

**Amplía:** [escaneo y recorte](scanner.md) (también «Ajuste manual del recorte») y [restaurar con IA](restore-ai.md), por LaMa.
**Código:** `scanner/services/corners.py` (detectar y rellenar), `scanner/services/cropping.py` (la tapa del escaneo), `scanner/services/pipeline.py`, `scanner/services/recrop.py` y `scanner/services/corner_jobs.py` (relleno nocturno, `corners_refill` y «Recuperar bordes») y `scanner/services/corner_debug.py` (hoja de diagnóstico).

## Problema

Muchas copias en papel (sobre todo de los 70 y 80) tienen las **esquinas redondeadas**. El recorte automático encuadra cada foto con el rectángulo mínimo (`cv2.minAreaRect`), que ya contiene la imagen entera, pero en las cuatro esquinas quedan triángulos curvos con el **blanco de la tapa del escáner**. Para no verlos había que recortar a mano hacia dentro y se perdía imagen en los cuatro lados. Siempre se escanea con la tapa cerrada: fondo blanco.

## Solución

1. Al recortar, se detecta el **fondo de la tapa que queda dentro del rectángulo**, pegado a los bordes: las esquinas redondeadas, las tiras finas que deja una foto algo torcida y las esquinas rotas.
2. Cuando se pide, se **rellenan solo esos huecos** con la IA local (LaMa, la misma que restaura), en el NAS y sin coste.
3. El resultado es la foto **rectangular y completa**, que pasa a ser su imagen a todos los efectos: galería, versiones, vídeos y exportaciones.

**Rellenar es siempre a demanda** (casilla en el editor o «Rellenar con IA» en el icono «Esquinas»); nada automático. **Por defecto se deja el recuadro tal cual**: las esquinas ni se rellenan ni se recortan (fix-corners-on-demand-checkbox.md).

**Solo actúa si la foto tiene esquinas redondeadas** (`Gaps.rounded > 0`: algún arco ajustado con `fit_corner` dentro de `RADIUS_RANGE`). Con esquinas cuadradas `corners.treat` **no hace nada por sí solo**, en cualquier modo: el corte es exactamente el recuadro, sin rellenar, sin reducir y sin `pending`, y `Photo.corners` queda `{"rounded": 0}` (sin icono «Esquinas»; el modo se guarda como `keep`). Las tiras de los bordes (`strip`, `edge`, `other`) que aparecen cuando el recuadro coge algo del blanco de la tapa o del canto **nunca disparan** el tratamiento por sí solas: solo se tratan junto a esquinas redondeadas de la misma foto, como parte de la misma tapa.

---

## 1. Detectar los huecos (`corners.find_gaps(crop, lid) -> Gaps`)

Se ejecuta sobre el recorte enderezado **antes** del margen interior (`CROP_INSET_PX`); después la máscara se recorta igual que la imagen. Desde la versión 2 (`corners.VERSION`) las esquinas se buscan **por su forma** y no por el color del fondo: el redondeo se encuentra igual sobre la tapa blanca, sobre su sombra gris o sobre negro, y con el canto oscuro de la copia.

### Esquinas, por geometría (`corners.fit_corner(crop, corner) -> (radio, puntuación) | None`)

- Ventana cuadrada en la esquina de lado `0,15 · min(ancho, alto)`. Se prueban radios desde 4 px, de 1 en 1, con el centro en `(r, r)` desde la esquina.
- Por cada radio, 64 puntos del arco entre 0° y 90°: su **fuerza** es la mediana de la magnitud de Sobel sobre la luminosidad suavizada en esos puntos. Se queda el radio de mayor fuerza.
- Se acepta solo si la fuerza es más de **2,5 veces** la mediana del gradiente de la ventana y el radio está entre el **1 % y el 12 %** del lado corto. Una esquina en ángulo recto no da radio y **no se toca**.
- Dos comprobaciones más, porque con radios pequeños casi todo el arco cae a 1–2 px de los lados y una línea fina de tapa a lo largo de una esquina recta (un recorte algo holgado) parecería un arco:
  - en el tramo central del arco (30°–60°), el color justo **fuera** del arco (hacia la esquina) y justo **dentro** difieren en más de ΔE 8 (puntos a ±20 % del radio, solo los que caen dentro del recorte);
  - el arco **entra más en la diagonal** (`0,29 · r`) que las tiras rectas de fondo a lo largo de los dos lados, medidas lejos de la esquina, con 2 px de margen. Si no, son tiras, que el margen interior ya recorta.
  Esta diferencia con la petición original se añadió tras ver la hoja de diagnóstico de una foto de esquinas rectas que salía con «r = 8 px».
- **Coherencia** (`fit_corners`): con 3 o 4 esquinas ajustadas, la que se aleja más de un 35 % de la mediana de las otras se vuelve a ajustar dentro de ese ±35 %; si no se encuentra, se descarta (una esquina rota no arrastra a las demás y se trata como hueco por color).

### Máscara de una esquina (`corners.corner_mask`)

- Todo lo que queda **fuera del arco** en el cuadrado r × r, sea del color que sea.
- Más una **banda hacia dentro** de `b = max(6 px, 0,6 % del lado corto)` (`band_width`): los píxeles a más de `r − b` del centro. Así se rellena también el canto de la copia y el borde suavizado del arco.

### Huecos por color (tiras, esquinas rotas)

- **La tapa del escaneo** (`cropping.lid_reference`, `Lid`): el nivel de gris y la saturación del blanco más claro del escaneo y el color CIELAB del fondo fuera de las fotos.
- **Fondo dentro del recorte** (`cropping.lid_like`): tan claro como la tapa y sin color, con las mismas constantes que `cropping`.
- **Huecos**: las regiones de fondo **conectadas con el borde** del recorte cuyo color medio está a menos de **ΔE 6** del de la tapa. Un blanco dentro de la foto nunca es hueco; una pared blanca que llega al borde con otro color, tampoco.
- **Clasificación**: **tira de borde** (`strip`, a lo largo de un lado, de grosor medio de como mucho el 1 % del lado) y **otro hueco** (`other`: esquina rota o una esquina redondeada que no se pudo ajustar por geometría). Las regiones de una esquina ya ajustada por su arco no cuentan otra vez.
- Las tiras se amplían 3 px (`STRIP_GROW`). Los otros huecos se amplían **la banda `b`** y se les suma la **sombra oscura** conectada (luminosidad L < 35 y poca saturación) que toca a la vez el hueco y el borde: la sombra de la esquina rota que no apoya en el cristal.

### Banda del canto (`edge`)

- Por cada lado, en tramos de 48 px, se compara la banda exterior `[0, b)` con la siguiente `[b, 2b)` (medianas de gris, sin los píxeles que ya son hueco ni su contorno). Si difieren más de 18 niveles (el canto oscuro o el blanco de la copia, o su sombra), esa banda de `b` px se añade al hueco. Una sola fila mezclada con la tapa en el filo no la activa.

### Límites y resultado

- No se rellena si los huecos suman más de `CORNERS_MAX_AREA` (4 %) de la foto, **contando las bandas**, o una región que no sea la del canto pasa de `CORNERS_MAX_REGION` (2,5 %). El escaneo va a revisión con el motivo `corners_large` («Hay mucho fondo dentro del recorte: revisa el recorte»).
- `Gaps`: la máscara (`uint8`), el radio medio de las esquinas ajustadas (o `None`), cuántas hay (0–4), el área total, la banda `b` y las regiones (`rounded` con su esquina, radio y puntuación del arco; `strip`; `other`; `edge`).
- Los escalones de 1–2 px que deja el borde de un recorte recto desaparecen con el margen interior: si tras él no queda hueco, no se hace nada.

## 2. Rellenar (`corners.fill`), solo con LaMa

- **Solo con LaMa.** Ya no se usa TELEA: dejaba manchas «pintadas con rotulador». Solo cambian los píxeles de la máscara; nada fuera de ella.
- **Sin LaMa** (modelo no descargado u `onnxruntime` no disponible): la foto se guarda **sin rellenar** y se anota `filled_with = "pending"` y `pending: true`. Los administradores ven en la foto «Esquinas pendientes de rellenar: falta el modelo de la IA local» y en la cola de revisión «Esquinas pendientes de rellenar». La tarea nocturna (`corner_jobs.refill_pending`, 3:50) las **rellena con LaMa** cuando esté disponible (también las que quedaron con TELEA en versiones anteriores): mismo recorte y caras, solo cambian las esquinas, sube `image_version` y las versiones se conservan.
- **Contexto por esquina**: las cuatro esquinas van en **una sola pasada**, en un mosaico de 512 px con cada esquina en la misma esquina del mosaico (un cuarto de 256 px). La ventana de cada esquina mide `max(256, 3 · r)` px (`corner_side`) y se reduce a 256; si el hueco ocupa más del **35 %** de su cuarto, la ventana crece antes de reducirla. Los huecos del resto de los lados (tiras en mitad de un lado, el canto) se rellenan con `restore_ai.fill_damage`, como los daños.
- **Sin sombra en el contexto**: antes de pasar a LaMa, los píxeles de la máscara se ponen del color medio de la banda de foto que queda justo dentro del hueco (`_neutral`), para que no se cuele ni la tapa ni la sombra ni el canto.
- **Fundido**: el relleno se funde con lo de alrededor en **3 px hacia dentro** de la máscara.
- El modelo se carga una vez por escaneo (`corners.Filler`) y se libera al acabar.
- **Caras cerca de un hueco**: si la máscara toca la caja de una cara detectada (ampliada un 10 %), se rellena igual y el escaneo va a revisión con el motivo `corners_face` («Una esquina rellenada toca una cara: revísala»).
- **Monocromas** (sepia, monocromo tintado, blanco y negro): el relleno toma la luminosidad de LaMa con el tono propio de la foto (`framing.keep_tone`), para que no meta color.
- **Tiempo medido**: en el equipo de desarrollo, cargar LaMa tarda unos 2,4 s y cada pasada de 512 px unos 6–7 s. Queda medir el tiempo en el i3 del NAS.

## 3. Dónde se hace

- **Al escanear** (`pipeline.analyse`): en los escaneos con la tapa, cada recorte de `split_scan` (que conserva el recorte sin margen interior, `Crop.raw`, y la tapa, `CropResult.lid`) pasa por `corners.treat` en modo `keep`: **solo se mide**, como información (`Photo.corners = {"rounded": n, "radius": r, …}`), y **nunca se rellena ni se recorta** aunque se detecte la tapa. Los escaneos con el móvil y las subidas de una sola foto **quedan fuera**: allí el fondo no es la tapa.
- **Al volver a recortar** (`recrop._apply`): con el recorte nuevo y el modo de la foto: `fill` rellena; `keep` corta exactamente el recuadro, y si la foto estaba rellenada, el relleno desaparece porque se corta de nuevo del escaneo.
- **Al reprocesar** el escaneo: las fotos en modo `fill` (rellenadas a petición) **conservan el relleno**, tanto las manuales como las automáticas; las demás quedan en `keep`. Las fotos antiguas en modo `crop` se conservan con su recorte, como las manuales.
- **«Añadir foto del escaneo»** (y la cola de revisión): la misma casilla, desmarcada. Marcada (`PhotoAddition.corners_fill`), la foto se crea y se vuelve a cortar con relleno por el camino de «Volver a recortar».

### Modos (`Photo.CornersMode`)

| Modo | Qué hace |
|---|---|
| `keep` «Dejar como están» (por defecto) | El corte es exactamente el recuadro: las esquinas ni se rellenan ni se recortan. |
| `fill` «Rellenar» | Solo cuando se pide: rellena los huecos con LaMa (o quedan `pending` sin ella). |

`crop` («Recortar», que reducía cada lado para dejar fuera los huecos) **ya no se ofrece** en ninguna pantalla; se conserva en el modelo solo para leer datos antiguos. La migración `0073` pasa a `keep` las fotos en `crop` y las vuelve a poner en cola con su recorte completo (`corners.full_rect`), igual que `corners_unshrink`, y pasa a `keep` las fotos en `fill` que nunca llegaron a rellenarse.

- No se aplica a los recortes en perspectiva (`crop_quad`).

### Modelo de datos (`Photo`)

| Campo | Descripción |
|---|---|
| `corners_mode` | `keep` (por defecto), `fill` (solo a petición) o `crop` (antiguo, ya no se ofrece) |
| `corners` | JSON: `{"radius": 38, "rounded": 4, "area": 0.012, "filled_with": "lama"\|"pending"\|null, "version": 2}`, `{"rounded": 0}` con esquinas cuadradas, o vacío sin huecos (`"telea"` en fotos de versiones anteriores). `pending: true` mientras falta LaMa. Además `large` si no se rellenó por exceso, `face` si un relleno al volver a recortar tocó una cara, `shrink` (`{left, right, top, bottom}` en px, modo `crop`), `notice: "crop_too_much"` si «Recortar» quitaba demasiado y `full_rect` (el recorte completo antes de reducirlo) |

La imagen de la foto es la rellenada. El escaneo se conserva como siempre, así que el recorte sin rellenar se puede reconstruir en cualquier momento.

## 4. En pantalla (solo administradores)

- **Cola de revisión**: las miniaturas ya salen rellenadas; las que tienen esquinas rellenadas llevan el icono `rounded_corner` con «4 esquinas rellenadas» (o «Bordes rellenados» si solo eran tiras).
- **Vista de la foto, en «Editar»**: un **icono «Esquinas»** (`rounded_corner`) en la barra de herramientas, con los demás avisos (nunca una franja a lo ancho; ver [diseño de escritorio](desktop-layout.md), 2.2). Su nombre y su tooltip dicen el estado en dos palabras; gana el primero que aplique:
  - «Rellenando esquinas…», un spinner sin panel, mientras el `worker` aplica un recorte con relleno o «Volver a rellenar» (la foto está bloqueada);
  - en ámbar, con fondo ámbar (piden algo): «Revisa el recorte» (demasiado fondo), «Esquina sobre una cara», «Esquinas sin rellenar» (pendientes de LaMa);
  - neutros: «Esquinas rellenadas» o, si la detección encontró esquinas redondeadas sin rellenar, **«Parece que tiene esquinas redondeadas»** (solo información: no pasa nada por sí solo).

  Con esquinas cuadradas (`rounded: 0`) no hay icono.

  Al pulsarlo se abre un **panel** (popover bajo el icono desde 840 px, hoja inferior en el móvil; se cierra con Esc, pulsando fuera o con ✕ en el móvil) con:
  - como título, la frase completa: «Esquinas redondeadas rellenadas» (o «Bordes rellenados», «Solo se rellenan si lo pides: se deja el recuadro tal cual.», «Esquinas pendientes de rellenar…» o el aviso de demasiado fondo);
  - una línea de detalle: «Radio 110 px · rellenadas con la IA del NAS» o el método si se rellenaron con uno anterior;
  - si el relleno tocó una cara, «Una esquina rellenada toca una cara: revísala», con un icono ámbar;
  - **«Mantén pulsado para ver sin rellenar»** (solo si hay relleno): mientras se mantiene pulsado (o Espacio/Intro) la foto muestra el recorte sin rellenar y el panel se vuelve transparente; al soltar vuelve la rellenada. Se reconstruye en `web` a partir de la vista previa del escaneo (`PREVIEWS_DIR`, 2000 px de lado mayor), porque el escaneo original solo lo tiene el `worker`; se sirve con sesión, solo a administradores y sin caché (`photo_unfilled`);
  - **una sola acción**: **«Rellenar con IA»** si parece que tiene esquinas redondeadas (lo mismo que marcar la casilla y guardar el recorte actual), o **«Quitar relleno»** si está rellenada (pasa a `keep` y se vuelve a cortar). Pide confirmación y vuelve a hacer el recorte por el mismo camino que «Volver a recortar», con sus consecuencias (las versiones restauradas o coloreadas se descartan). `photo_corners_mode` solo acepta `fill` y `keep`. Queda en la auditoría (`photo.corners_mode`);
  - **«Volver a rellenar»**, solo si la foto está en `corner_jobs.old_corners` (rellenada con una detección anterior) o tiene las esquinas pendientes y LaMa está disponible (`photo_corners_refill`, POST, administradores). No ejecuta LaMa en la petición: marca la foto (`corners["refill"]`) y el `worker` (`apply_pending_refills`, junto a los recortes pendientes) la rellena con el mismo `_refill` que `corners_refill`, sin cambiar el recorte. Mientras tanto cuenta como trabajo pendiente: la foto queda bloqueada y el icono es un spinner («Rellenando esquinas…»). Si la foto tiene versiones, la confirmación avisa de que «Las versiones restauradas o coloreadas mantienen las esquinas antiguas». Queda en la auditoría (`photo.corners_refill`).

  En «Ver» no se muestra, ni a la familia ni a los administradores.
- **«Volver a recortar»**: en modo recuadro, en recortes rectangulares de escaneos con la tapa (`corners_apply`), la casilla **«Rellenar esquinas redondeadas con IA»** con la nota «Márcalo solo si la foto tiene las esquinas redondeadas: se rellenan con el color de los bordes.» **Siempre visible**, en escritorio y en móvil, sin depender de mover el recuadro ni de ninguna vista previa; no se muestra en modo perspectiva.
  - **Marcada solo si** la foto ya está rellenada (`corners_mode == "fill"`), para que guardar otra vez no lo deshaga; desmarcada en cualquier otro caso.
  - Al guardar (`views._corners_mode`): marcada → `fill`; desmarcada → `keep`. Cualquier otro valor se ignora.
  - Marcada sobre un recuadro sin esquinas redondeadas (se mira en la vista previa del escaneo reducida a 800 px, `corner_views.box_rounded`): no se rellena nada, se guarda `keep` y se avisa «No se han encontrado esquinas redondeadas: no se ha rellenado nada.» El `worker` vuelve a comprobarlo con el escaneo original (la regla 0: las tiras solas nunca lo disparan).

## 5. Recuperar lo que ya se perdió

Las fotos que se recortaron hacia dentro se pueden **ampliar de nuevo** al recorte completo, porque el escaneo existe.

### Detección

`python manage.py corners_recover --scan [--limit N]` (en el `worker`; `--limit`: como mucho N escaneos), para las fotos rectangulares de escaneos con tapa en modo rellenar:

1. Vuelve a detectar las fotos del escaneo con `split_scan`, sin margen interior, y toma el rectángulo que contiene el centro del recorte actual de la foto.
2. Si ese rectángulo, con el margen interior de la foto, es **mayor** que el actual (más de un 1,5 % en algún lado) y `find_gaps` encuentra en él esquinas redondeadas (sin pasar los límites), la foto es candidata.
3. Guarda una propuesta, `CornerRecovery(photo, rect, gaps, gain, preview_key, status)`, con una vista previa del recorte completo ya rellenado (800 px, en `CORNERS_PREVIEWS_DIR`, `/data/local/corners/`). Una foto con una propuesta pendiente o descartada no se vuelve a proponer. Las vistas previas de las propuestas decididas se borran por la noche.

### Administración → Imagen e IA → «Recuperar bordes»

La fila solo aparece si hay propuestas («N fotos se pueden ampliar al recorte completo»).

- Una lista de **parejas antes y después**: el recorte actual y el completo rellenado, con «+6 % de imagen». En escritorio, varias columnas; en móvil, una.
- Por cada una, «Aplicar» y «Descartar»; arriba, «Seleccionar todas» y «Aplicar las seleccionadas».
- **Advertencia**: al cambiar el recorte, las **versiones restauradas o coloreadas** de la foto se descartan (`discard_variants`), como al volver a recortar a mano, porque ya no encajan.
  - Las fotos con versiones muestran «Tiene 2 versiones (1 de pago): se perderán» y **no se marcan** con «Seleccionar todas».
  - Antes de aplicar alguna con versiones se pide confirmación: «Se perderán N versiones, M de ellas hechas con la IA de pago. ¿Seguir?» (en el botón de cada una y, para las seleccionadas, en un paso de confirmación).
- **Aplicar** usa el mismo camino que «Volver a recortar» (`pending_crop` con la geometría nueva, modo rellenar): mueve las caras, renueva las miniaturas y sube `image_version`. Queda en la auditoría (`photo.corners_recover`). **Descartar** no cambia nada.

## 6. Diagnóstico y volver a rellenar

### Hoja de diagnóstico: `python manage.py corners_debug <id_foto> [ruta.jpg]` (en el `worker`)

- Reconstruye desde el escaneo el recorte **sin rellenar** y, por cada esquina, pone en fila: el recorte original, la **máscara en rojo** con el **arco ajustado en verde** y su radio, y el **resultado de rellenarlo ahora**. Encima de cada fila, el radio y la puntuación del arco (o «no arc» y el tipo de hueco); en la cabecera, `filled_with` guardado y el de ahora, la banda y el área.
- Por defecto se guarda en `CORNERS_PREVIEWS_DIR/debug/corners_<id>.jpg` (`/data/local/corners/debug/`). **Diferencia con la petición original** (`/data/tmp/corners_<id>.jpg`): `web` no monta `/data/tmp` y sí `/data/local` (solo lectura), que es donde puede leerla para mostrarla.
- **Administración → Recuperar bordes**, sección «Diagnóstico de esquinas»: las últimas hojas generadas con «Ver diagnóstico · foto N» (`admin_corners_debug`, solo administradores, con sesión, sin caché) y el enlace a la foto. La sección se ve aunque no haya propuestas.

### Volver a rellenar las fotos antiguas: `python manage.py corners_refill [--dry-run] [--photo ID] [--limit N]` (en el `worker`)

- Toma las fotos rectangulares de escaneos con tapa, en modo rellenar, con `corners.version` menor que la actual (2) y sin `large`, y las rellena de nuevo con la detección actual y LaMa: **mismo recorte** (si el tamaño no coincide, no se guarda), sube `image_version`.
- **No se descartan las versiones** (restauradas, coloreadas): siguen con sus esquinas antiguas. El comando lista las fotos que las tienen, para rehacerlas a mano si se quiere.
- `--dry-run` solo cuenta (y avisa de las versiones). Sin LaMa, el comando no hace nada y lo dice.

### Fotos ya reducidas: `python manage.py corners_unshrink [--since AAAA-MM-DD] [--dry-run]` (en el `worker`)

Las fotos en modo `crop` con `corners.full_rect` vuelven a la cola con ese rectángulo y modo `keep`. Informe: una línea por foto. La migración `0073` ya lo hace una vez; el comando queda por si quedara alguna.

### El relleno nocturno

`corner_jobs.refill_pending` y `corners_refill` solo tocan fotos en modo `fill`, es decir, las que se pidió rellenar.

## 7. Variables

| Variable | Servicio | Por defecto |
|---|---|---|
| `CORNERS_MAX_AREA` | worker | `0.04` |
| `CORNERS_MAX_REGION` | worker | `0.025` |

## Pruebas

- `tests/scanner/test_corners.py` (rápidas): detección (4 esquinas y su radio con su banda, camisa blanca, pared de otro color, foto girada 1°, demasiado fondo), `fit_corner` sobre tapa blanca, sombra gris, negro y con canto oscuro de 6 px (±2 px), esquina recta sin radio y sin tocar, coherencia, esquina rota con su sombra, canto oscuro rellenado, nada fuera de la máscara, pendiente sin LaMa, una sola pasada de LaMa, ventana que crece con un hueco grande (≤ 35 %), LaMa sin ver la sombra, cara junto a una esquina, blanco y negro sin color y modo «Recortar».
- `tests/scanner/test_corners_scans.py` (`image`): escaneo con dos fotos redondeadas que solo se miden (sin rellenar, `keep`), móvil y foto suelta sin cambios, la casilla del editor (visible sin JS, marcada solo si está rellenada; desmarcada → el recuadro exacto; marcada sin esquinas redondeadas → aviso), «Rellenar con IA» y «Quitar relleno», relleno conservado al reprocesar, «Ver sin rellenar», cola de revisión, `corners_recover`, pendiente sin LaMa y relleno nocturno, `corners_refill` (recorte y versiones intactos, `--dry-run` sin cambios), `corners_debug` y su vista solo para administradores, y LaMa real (se salta sin el modelo).
- En las pruebas, LaMa se sustituye por un relleno equivalente (`tests/conftest.py`); las de «sin LaMa» lo quitan y la de LaMa real lo vuelve a activar.
- **Pendiente con fotos reales**: tres fotos con esquinas redondeadas (antes, recorte completo sin rellenar y rellenado) y el tiempo por foto en el NAS.
