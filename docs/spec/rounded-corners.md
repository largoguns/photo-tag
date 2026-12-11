# Fotos con esquinas redondeadas: recortar sin perder imagen

**Amplía:** [escaneo y recorte](scanner.md) (también «Ajuste manual del recorte») y [restaurar con IA](restore-ai.md), por LaMa.
**Código:** `scanner/services/corners.py` (detectar y rellenar), `scanner/services/cropping.py` (la tapa del escaneo), `scanner/services/pipeline.py`, `scanner/services/recrop.py` y `scanner/services/corner_jobs.py` (relleno nocturno y «Recuperar bordes»).

## Problema

Muchas copias en papel (sobre todo de los 70 y 80) tienen las **esquinas redondeadas**. El recorte automático encuadra cada foto con el rectángulo mínimo (`cv2.minAreaRect`), que ya contiene la imagen entera, pero en las cuatro esquinas quedan triángulos curvos con el **blanco de la tapa del escáner**. Para no verlos había que recortar a mano hacia dentro y se perdía imagen en los cuatro lados. Siempre se escanea con la tapa cerrada: fondo blanco.

## Solución

1. Al recortar, se detecta el **fondo de la tapa que queda dentro del rectángulo**, pegado a los bordes: las esquinas redondeadas, las tiras finas que deja una foto algo torcida y las esquinas rotas.
2. Se **rellenan solo esos huecos** con la IA local (LaMa, la misma que restaura), en el NAS y sin coste.
3. El resultado es la foto **rectangular y completa**, que pasa a ser su imagen a todos los efectos: galería, versiones, vídeos y exportaciones.

Es lo que se hace **por defecto**. Por foto se puede cambiar a «Recortar»: el recorte se mete lo justo para dejar fuera los huecos.

---

## 1. Detectar los huecos (`corners.find_gaps(crop, lid) -> Gaps`)

Se ejecuta sobre el recorte enderezado **antes** del margen interior (`CROP_INSET_PX`); después la máscara se recorta igual que la imagen.

- **La tapa del escaneo** (`cropping.lid_reference`, `Lid`): el nivel de gris y la saturación del blanco más claro del escaneo, los mismos que usa `_foreground_mask` para separar las fotos, y el color CIELAB del fondo fuera de las fotos (mediana de uno de cada 7 píxeles).
- **Fondo dentro del recorte** (`cropping.lid_like`): tan claro como la tapa (gris ≥ tapa − `LID_MARGIN`) y sin color (saturación ≤ `max(MIN_TINT, tapa + TINT_MARGIN)`), con las mismas constantes que `cropping`.
- **Huecos**: las regiones de fondo **conectadas con el borde** del recorte. Un blanco dentro de la foto (una camisa, el cielo quemado) que no toca el borde nunca es hueco. Una región que toca el borde solo cuenta si su color medio está a menos de **ΔE 6** del de la tapa (no confunde una pared blanca que llega al borde).
- **Clasificación** de cada región:
  - **esquina redondeada** (`rounded`): ocupa una sola esquina, su radio se estima con `r = √(área / (1 − π/4))` y su tramo a lo largo de cada uno de los dos bordes mide `r` ± 35 %;
  - **tira de borde** (`strip`): a lo largo de un lado, con un grosor medio (área / longitud) de como mucho el 1 % de ese lado;
  - **otro hueco de borde** (`other`): el resto (esquina rota…).
- **Límites**: no se rellena si los huecos suman más de `CORNERS_MAX_AREA` (4 %) de la foto o una región pasa de `CORNERS_MAX_REGION` (2,5 %). El escaneo va a revisión con el motivo `corners_large` («Hay mucho fondo dentro del recorte: revisa el recorte»).
- `Gaps`: la máscara (`uint8`), el radio medio de las esquinas redondeadas (o `None`), cuántas hay (0–4), el área total en tanto por uno y las regiones con su tipo.
- Los escalones de 1–2 px que deja el borde de un recorte recto desaparecen con el margen interior: si tras él no queda hueco, no se hace nada.

## 2. Rellenar (`corners.fill`)

- La máscara se **dilata 3 px**, para que el borde del hueco no deje una línea blanca. Solo cambian los píxeles de la máscara dilatada, más el borde suavizado de 2 px de LaMa.
- **Con LaMa**: las cuatro esquinas van **en una sola pasada**, en un mosaico de 512 px con cada esquina de la foto (256 px a su resolución) en la misma esquina del mosaico, lejos de las juntas. Los huecos del resto de los lados (tiras en mitad de un lado) se rellenan con `restore_ai.fill_damage`, como los daños. El modelo se carga una vez por escaneo (`corners.Filler`) y se libera al acabar.
- **Sin LaMa** (modelo no descargado u `onnxruntime` no disponible): `cv2.inpaint` con `INPAINT_TELEA`. Se anota `filled_with = "telea"` y una tarea nocturna (`corner_jobs.refill_telea`, 3:50) los **vuelve a rellenar con LaMa** cuando esté disponible: mismo recorte y caras, solo cambian las esquinas, sube `image_version` y las versiones se conservan.
- **Caras cerca de un hueco**: si la máscara dilatada toca la caja de una cara detectada (ampliada un 10 %), se rellena igual y el escaneo va a revisión con el motivo `corners_face` («Una esquina rellenada toca una cara: revísala»). Las caras se detectan antes de rellenar.
- **Monocromas** (sepia, monocromo tintado, blanco y negro): el relleno toma la luminosidad de LaMa con el tono propio de la foto (su mediana fuera de los huecos, `framing.keep_tone`), para que no meta color.
- **Tiempo medido**: en el equipo de desarrollo (8 hilos, `COLORIZE_THREADS=3`), cargar LaMa tarda unos 2,4 s y cada pasada de 512 px unos 6–7 s, así que una foto con esquinas tarda unos **7 s** (un escaneo con dos fotos, 17 s). Las fotos sin huecos no pasan por el modelo. Queda medir el tiempo en el i3 del NAS.

## 3. Dónde se hace

- **Al escanear** (`pipeline.analyse`): en los escaneos con la tapa, cada recorte de `split_scan` (que ahora conserva el recorte sin margen interior, `Crop.raw`, y la tapa, `CropResult.lid`) pasa por `corners.treat`. Los escaneos con el móvil y las subidas de una sola foto **quedan fuera**: allí el fondo no es la tapa.
- **Al volver a recortar** (`recrop._apply`): lo mismo con el recorte nuevo y con el modo de la foto. Si se amplía un recorte que se había metido hacia dentro, las esquinas salen rellenadas. En modo «Recortar», el rectángulo se reduce lo justo (el mismo margen por cada lado, así que sigue centrado) y se guarda el recorte completo en `corners.full_rect`, para poder volver a rellenar.
- **Al reprocesar** el escaneo: los recortes manuales en modo rellenar se rellenan igual; las fotos en modo «Recortar» se conservan con su recorte, como las manuales.
- No se aplica a los recortes en perspectiva (`crop_quad`).

### Modelo de datos (`Photo`)

| Campo | Descripción |
|---|---|
| `corners_mode` | `fill` (por defecto) o `crop` |
| `corners` | JSON: `{"radius": 38, "rounded": 4, "area": 0.012, "filled_with": "lama"\|"telea"\|null, "version": 1}`, o vacío sin huecos. Además `large` si no se rellenó por exceso, `face` si un relleno al volver a recortar tocó una cara, `shrink` (px por lado en modo `crop`) y `full_rect` (el recorte completo antes de reducirlo) |

La imagen de la foto es la rellenada. El escaneo se conserva como siempre, así que el recorte sin rellenar se puede reconstruir en cualquier momento.

## 4. En pantalla (solo administradores)

- **Cola de revisión**: las miniaturas ya salen rellenadas; las que tienen esquinas rellenadas llevan el icono `rounded_corner` con «4 esquinas rellenadas» (o «Bordes rellenados» si solo eran tiras).
- **Vista de la foto**, un aviso con:
  - «Esquinas redondeadas rellenadas (radio 38 px)» (o «Bordes rellenados», «Esquinas recortadas: el recorte se ha metido N px por cada lado», o el aviso de demasiado fondo) y, si el relleno tocó una cara, «Una esquina rellenada toca una cara: revísala»;
  - **«Ver sin rellenar»**: alterna en el visor con el recorte sin rellenar (botón «Ver rellenada» para volver). Se reconstruye en `web` a partir de la vista previa del escaneo (`PREVIEWS_DIR`, 2000 px de lado mayor), porque el escaneo original solo lo tiene el `worker`; se sirve con sesión, solo a administradores y sin caché (`photo_unfilled`);
  - **«Recortar las esquinas en vez de rellenarlas»** (o **«Rellenar las esquinas»** en modo `crop`): pide confirmación y vuelve a hacer el recorte con el modo nuevo por el mismo camino que «Volver a recortar», con sus consecuencias (las versiones restauradas o coloreadas se descartan). Queda en la auditoría (`photo.corners_mode`).
- **«Volver a recortar»**: la casilla **«Rellenar esquinas y bordes»**, marcada según `corners_mode`, solo en recortes rectangulares de escaneos con la tapa.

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

## 6. Variables

| Variable | Servicio | Por defecto |
|---|---|---|
| `CORNERS_MAX_AREA` | worker | `0.04` |
| `CORNERS_MAX_REGION` | worker | `0.025` |

## Pruebas

- `tests/scanner/test_corners.py` (rápidas): detección (4 esquinas y su radio, camisa blanca, pared de otro color, foto girada 1°, demasiado fondo), relleno (sin tapa en las esquinas, nada fuera de la máscara, TELEA anotado, una sola pasada de LaMa, cara junto a una esquina, blanco y negro sin color) y modo «Recortar».
- `tests/scanner/test_corners_scans.py` (`image`): escaneo con dos fotos redondeadas, móvil y foto suelta sin cambios, volver a recortar con cada modo y la casilla, el cambio de modo, «Ver sin rellenar», cola de revisión, `corners_recover` (propuesta, aplicar, versiones y confirmación, descartar, fila de Administración), relleno nocturno y LaMa real (se salta sin el modelo).
- En las pruebas se rellena con TELEA (`tests/conftest.py`); la prueba de LaMa real lo vuelve a activar.
- **Pendiente con fotos reales**: tres fotos con esquinas redondeadas (antes, recorte completo sin rellenar y rellenado) y el tiempo por foto en el NAS.
