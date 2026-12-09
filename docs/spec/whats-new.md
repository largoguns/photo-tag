# Novedades

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)), a [pantallas](screens.md) y a [notificaciones](notifications.md).

## Objetivo

Cuando se despliega una versión con funcionalidades nuevas, la familia no se entera salvo que se lo cuenten. Se quiere que, **la primera vez que alguien entra después de un despliegue**, PhotoTag le cuente en lenguaje sencillo qué hay de nuevo («Ya puedes colorear fotos en blanco y negro»), y que también pueda llegar como aviso push.

Decisiones del propietario:

- PhotoTag es una aplicación **interna y familiar**: las novedades se escriben para la familia, no como notas técnicas.
- **Solo funcionalidades de usuario.** Lo que solo afecta a la administración no se anuncia: el administrador es quien desarrolla y ya lo sabe.
- **Solo las ven los colaboradores.** Administradores y superadmin no reciben ni la ventana ni el aviso.

## Las entradas

### Fichero de novedades

Las novedades viven en el repositorio, en **`phototag/whats_new.json`** (`WHATS_NEW_FILE`), y se despliegan con el código. Cada entrada:

| Campo | Descripción |
|---|---|
| `seq` | Número entero creciente y único: el orden de publicación |
| `id` | Identificador estable y único (`colorize-photos`) |
| `date` | Fecha de la novedad (`AAAA-MM-DD`) |
| `icon` | Nombre de un icono del sprite (`palette`, `movie`…) |
| `title` | Título corto, en `es` y `en` |
| `body` | Una o dos frases, en `es` y `en`, que explican qué se puede hacer y dónde |
| `link` | Opcional: ruta interna para probarla (`/gallery/?color=grayscale`) y texto del botón en `es` y `en` («Ver fotos en blanco y negro») |
| `image` | Opcional: captura o GIF corto en `static/whats_new/` (`src`), con texto alternativo en `es` y `en` (`alt`) |

Ejemplo:

```json
{
  "seq": 1,
  "id": "colorize-photos",
  "date": "2026-12-07",
  "icon": "palette",
  "title": {"es": "Fotos en color", "en": "Photos in colour"},
  "body": {
    "es": "Las fotos en blanco y negro o sepia se pueden pasar a color. Abre una y pulsa «Color».",
    "en": "Black-and-white and sepia photos can now be coloured. Open one and tap «Colour»."
  },
  "link": {"url": "/gallery/?color=grayscale", "label": {"es": "Ver fotos en blanco y negro", "en": "See black-and-white photos"}}
}
```

- El texto de las entradas es contenido, no interfaz: no pasa por los ficheros `.po`; cada entrada lleva sus dos idiomas y se muestra la del idioma del usuario (en español si falta).
- Estilo: tú a tú, frases cortas, sin términos técnicos (nada de «HTMX», «worker», «migración»), explicando **dónde** está la novedad.
- Los arreglos solo se anuncian si la familia los notaba («Ya se puede girar una foto hacia la izquierda»). Los internos o de administración, nunca.

### Validación

El catálogo de funcionalidades (`phototag/features.json`, [uso de funcionalidades](feature-usage.md)) enlaza cada funcionalidad con su entrada por `seq` (`whats_new`): al añadir una funcionalidad nueva, se añade también allí.

Un test (`tests/test_whats_new.py`, con `phototag.whats_new.validate`) comprueba el fichero: JSON válido, `seq` e `id` únicos, `seq` creciente, fechas válidas, los dos idiomas en todos los textos, iconos existentes en el sprite, imágenes existentes y rutas de `link` que resuelven.

## Qué ha visto cada usuario

- `User` añade **`whats_new_seen`** (entero): el `seq` más alto que el usuario ya ha visto. Nunca baja.
- Al **crear un usuario**, se inicializa con el `seq` más alto actual (valor por defecto del campo): quien entra por primera vez no recibe todo el historial de golpe.
- Al **migrar** (al desplegar esta funcionalidad por primera vez), los usuarios existentes se inicializan con 0, para que vean las entradas iniciales.

## La ventana de novedades

- Al cargar una **página completa** (nunca en peticiones HTMX), si el usuario es **colaborador** y hay entradas con `seq` mayor que su `whats_new_seen`, se muestra la ventana **«Novedades»**. Si en esa página hay una [celebración](celebrations.md) pendiente, va antes: las novedades esperan a que se cierre (nunca dos ventanas a la vez).
  - Móvil: hoja inferior a pantalla casi completa; escritorio: ventana centrada de unos 520 px.
  - Cabecera «Novedades en PhotoTag» y, por cada entrada nueva (de la más reciente a la más antigua, como mucho 5; con más, «y N más» que lleva a la página de novedades): icono, título, texto, imagen si la tiene y botón «Probar» si tiene `link`.
  - Botón principal **«Entendido»**.
- Cerrar la ventana de cualquier forma (Entendido, ✕, tocar fuera, Esc o pulsar «Probar») **marca como vistas** todas las entradas mostradas: `whats_new_seen` pasa al `seq` más alto. Se hace con una petición `POST` a `/whats-new/seen/` al cerrarla (`sendBeacon`, para que llegue aunque se cambie de página).
- No se muestra en: inicio de sesión, cambio obligatorio de contraseña, la pantalla de escaneo, el [modo vista inmersivo](screens.md), «Antes y ahora» al hacer la foto ni la grabación de [historias](voice-stories.md). Espera a la siguiente página normal.
- Accesible: diálogo modal (`<dialog>`) con el foco en el título, cierre con Esc, y respeta `prefers-reduced-motion`.

## Página «Novedades»

- Entrada **«Novedades»** en el menú del usuario (el del avatar), con un punto mientras haya alguna sin ver (el avatar también lo muestra).
- Ruta `/whats-new/`: todas las entradas, de la más reciente a la más antigua, agrupadas por mes, con el mismo formato que la ventana. Abrirla marca todo como visto.
- Visible para todos los roles (a un administrador le puede servir para revisar los textos), aunque la ventana y los avisos solo sean para colaboradores.

## Aviso push

- Nueva preferencia **«Novedades de PhotoTag»** (activada por defecto), solo para colaboradores.
- Al arrancar el `worker` tras un despliegue (y en cada pasada de los avisos), si el fichero tiene entradas con `seq` mayor que el último anunciado (guardado en la base de datos, en un registro único `WhatsNewState`), se envía **un único aviso** a cada colaborador que no las haya visto:
  - con una entrada: su título («Novedad en PhotoTag: Fotos en color») y su texto;
  - con varias: «3 novedades en PhotoTag», con el título de la más reciente.
  - Abre `/whats-new/`.
- Respeta las horas de silencio: si el despliegue se hace de noche, el aviso sale al terminar.
- Nunca se repite para las mismas entradas, aunque el `worker` se reinicie.
- Si el usuario ya las ha visto en la ventana antes de que salga el aviso, no se le envía.

## Contenido inicial

Entradas 1–5 de `phototag/whats_new.json`, aprobadas por el propietario: fotos en color, fotos restauradas, historias contadas, antes y ahora, y cumpleaños.

## Tests

- Validación del fichero (sección «Validación»).
- Un colaborador con entradas sin ver recibe la ventana en una página completa y no en una petición HTMX ni en las páginas excluidas.
- Un administrador y un superadmin nunca reciben la ventana.
- Cerrar la ventana (por cualquier vía) actualiza `whats_new_seen`; recargar ya no la muestra.
- Un usuario nuevo no ve el historial; uno existente ve las entradas iniciales tras la migración.
- Idioma: se muestran los textos del idioma del usuario.
- Página «Novedades»: lista completa, punto en el menú y marcado al abrirla.
- Aviso push: uno por despliegue y colaborador, agrupando varias entradas, nunca repetido tras reiniciar, ni a quien ya las vio, ni a administradores, y respetando las horas de silencio y la preferencia.
- Revisión visual de la ventana y de la página en 390 px y 1440 px.

## Criterios de aceptación

1. Tras desplegar una versión con una entrada nueva, un colaborador que entra ve una vez la ventana de novedades, en su idioma, con un botón para probarla.
2. La ventana no vuelve a salir hasta la siguiente novedad.
3. Los administradores no ven la ventana ni reciben el aviso.
4. Los colaboradores con avisos activados reciben un único aviso por despliegue.
5. El historial completo está en «Novedades», en el menú del usuario.
6. Un test falla si una entrada está mal formada o le falta un idioma.

## Fuera de alcance

- Visitas guiadas que señalan los botones nuevos en la propia pantalla.
- Novedades dirigidas a usuarios concretos.
- Redactar las entradas desde la web (se escriben en el repositorio).
