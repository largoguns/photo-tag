# Qué versión de una foto se ve

Una foto puede tener versión en color y versión restaurada, además de la original. En toda la aplicación se ve la mejor: **en color → restaurada → original**. Donde la foto se ve grande se puede cambiar de versión.

Código: `catalog/services/display.py` es el único sitio que decide qué fichero enseña una foto. Nadie más elige una variante ni construye la dirección de una imagen.

## 1. El orden

- `KINDS = ("color", "restored", "original")`.
- De cada tipo cuenta la más reciente, del motor o estilo que sea.
- **Tiene que encajar**: si la proporción de una versión se aparta más de un 1 % de la de la foto, los recuadros de cara caerían en otro sitio. Se salta (`event=variant_aspect_mismatch`) y se prueba la siguiente. La original siempre encaja.
- `resolve(photo, kind=None, *, user=None)`: la versión que toca. Sin `kind`, la mejor; con él, esa o, si no existe o no encaja, la siguiente en el orden.
- `path(…)`: el fichero, para el código que abre imágenes. `url(…)`: la dirección con su `?v=`. `versions(photo)`: todas, para el selector.

## 2. Campos de `Photo`

`display_kind`, `display_variant` (nullable) y `display_stamp` guardan el resultado, para que enseñar una foto no cueste ninguna consulta.

- Los mantiene `refresh(photo)`. Lo llaman, sin señales, los servicios que crean, sustituyen o borran una versión (colorear, restaurar, IA de Google, versiones hechas fuera, corrección de ojos) y los que cambian la imagen de la foto (girar, recortar, esquinas).
- El sello de la original es `image_version`. El de una versión, `c<id>-<fecha>-<clave>`, cambia cuando cambia su imagen.
- Si cambia la versión, se rehacen el color medio y la vista previa de carga ([ui.md](ui.md)).
- `python manage.py display_refresh [--all]` los recalcula: solo hace falta tras restaurar una copia o tocar las versiones a mano.

## 3. Direcciones

| Ruta | Qué sirve |
|---|---|
| `photos/<id>/image/<tamaño>/` | La mejor versión para quien la pide |
| `photos/<id>/image/<tamaño>/<versión>/` | Esa versión (`color`, `restored`, `original`) |

- Tamaños: `400`, `800`, `1600` y `full`.
- Si la versión pedida no existe se sirve la siguiente en el orden, y `Content-Location` dice cuál es.
- `&engine=` en la segunda ruta pide exactamente la de ese estilo ([colorize-engines.md](colorize-engines.md)).
- `?v=` lleva el sello y la clave de vetos: con el actual, la respuesta es inmutable; sin él o con uno antiguo, 5 minutos ([security.md](security.md)). Los vetos se difuminan en todas las versiones.
- Las direcciones anteriores de las versiones redirigen (301) a la segunda ruta durante una versión de la aplicación.

En las plantillas se usan `{% photo_img %}` y `{% photo_src %}`; ninguna escribe `?v=` a mano (un test lo comprueba).

## 4. Preferencia del usuario

Mi perfil → «Fotos» → **«Mostrar siempre las fotos originales»** (`User.prefer_original`, desactivada por defecto). Con ella, la mejor versión es siempre la original. El selector sigue ofreciendo las demás. Sustituye a las dos preferencias de la galería (versiones en color y restauradas).

## 5. Selector de versión

`{% photo_full %}` pinta la foto grande y, si tiene más de una versión, una pastilla con la que se ve. Tocarla pasa a la siguiente con un fundido, sin recargar y sin perder el zoom.

- Está en el Inicio (recuerdo y siguiente paso), comparar, fecha estimada, antes y ahora, anécdotas, visor y visitas. En comparar, cada lado cambia por su cuenta.
- La vista de foto y la inmersiva conservan su selector «Original · Restaurada · Color» ([screens.md](screens.md)).
- La elección de una foto dura lo que la sesión del navegador y la siguen las miniaturas de esa foto. No se guarda en el servidor.
- En una **visita** se descargan todas las versiones y se cambia sin conexión. Se guarda cuál se estaba viendo ([visits.md](visits.md)).

## 6. Quién más la usa

- **Caras y avatares**: se recortan de la mejor versión.
- **Compartir y descargar**: la versión que se ve; el ZIP, la mejor de cada foto.
- **Avisos, recuerdos, portadas y mapa**: la mejor versión.
- **Vídeos**: la mejor, salvo que se desmarque «Usar versiones mejoradas» ([videos.md](videos.md)).
- **Webs para la familia**: se abre por la mejor y se puede cambiar ([family-sites.md](family-sites.md)).

## 7. Original a propósito

Estas partes leen siempre la original. En el código llevan el comentario `# original on purpose (best-version-everywhere.md)` donde ayuda.

- Reconocimiento y embeddings de caras, edad aparente y color de ojos.
- Huella de escena, rasgos de la copia, modo de color y duplicados.
- Detección de caras, recorte, giro y esquinas, con sus pantallas y la cola de revisión.
- La entrada de restaurar, colorear y editar con IA, y la comparación de una versión hecha fuera.
- El encaje de «Antes y ahora».
- Copias de seguridad y comprobación del almacenamiento.
