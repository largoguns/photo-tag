# Avisos enriquecidos

> Especificación de funcionalidad. Amplía [notificaciones](notifications.md).

## Objetivo

Que cada tipo de aviso push se **reconozca de un vistazo** y, donde aporte, que **enseñe algo**: la miniatura de un vídeo nuevo, la cara de quien cumple años, la foto de una pregunta.

## Qué admite cada plataforma

| Elemento | Android (Chrome) | Escritorio (Chrome, Edge) | iPhone/iPad (PWA instalada) |
|---|---|---|---|
| Emoji en título y texto | Sí | Sí | Sí |
| Icono propio por aviso (`icon`) | Sí | Sí | No: siempre el de la app |
| Icono pequeño de la barra de estado (`badge`) | Sí | — | No |
| Imagen grande al desplegar (`image`) | Sí | Windows y ChromeOS | No |
| Botones (`actions`) | Hasta 2 | Sí | No |
| Vibración propia (`vibrate`) | Sí | — | No |

Por eso el **emoji** va siempre en el título: es lo único que se ve en todas partes. Lo demás se añade y cada plataforma muestra lo que admite; tocar el aviso abre siempre su pantalla, haya botones o no.

## Contenido de cada aviso

La carga se construye siempre con `notifications/services/payloads.py` (`KINDS`, `build`).

| Aviso (`kind`) | Emoji | Icono | Imagen al desplegar | Botones |
|---|---|---|---|---|
| **Vídeos nuevos** (`videos`, nuevo) | 🎬 | claqueta | Miniatura del vídeo con ▶ encima | «Ver vídeo» («Ver vídeos» si son varios) |
| **Cumpleaños** (`birthdays`) | 🎂 | tarta | Cara de quien cumple años (hasta 3) | «Ver su vídeo» (si lo hay) · «Ver sus fotos» |
| **Cumpleaños de quienes ya no están** (`memorial`, si todos han fallecido) | 🕯️ | vela | Su cara, en blanco y negro | «Ver su vídeo de recuerdo» · «Ver sus fotos» |
| **Preguntas** (`questions`) | ❓ | interrogación | La foto de la pregunta (o hasta 3, en mosaico) | «Responder» |
| **Respuestas** (`answers`) | 💬 | bocadillo | La foto de la pregunta respondida | «Ver respuesta» |
| **Historias nuevas** (`stories`) | 🎙️ | micrófono | La foto de la primera historia | «Escuchar» |
| **Anécdotas nuevas** (`anecdotes`; también el aviso al autor de un error) | 🤫 | mando | Ninguna (cualquier cara destriparía el juego) | «Adivinar» |
| **Retos** (`challenge`: ranking y niveles; también subir de nivel y logros) | 🏆 | trofeo | Ninguna | «Jugar al quiz» · «Votar» |
| **Fotos nuevas** (`new_photos`) | 📷 | cámara | Mosaico de hasta 3 fotos nuevas | «Catalogar» |
| **Pendientes de mi voto** (`pending_votes`) | 🗳️ | urna | Ninguna | «Votar» |
| **Novedades** (`whats_new`, [novedades](whats-new.md)) | ✨ | estrellas | La imagen de la novedad, si la tiene | «Ver novedades» |
| **Escaneos terminados** (`scan`) | 🖨️ | escáner | La primera foto recortada | «Ver fotos» |
| **Revisiones de administración** (`reviews`) | 🛠️ | herramienta | Ninguna | «Revisar» |
| **Mis propuestas resueltas** (`resolved`) | ✅ | círculo con marca | Ninguna | — |
| **Copia de seguridad** (`backup`, superadmin) | 🛟 | copia | Ninguna | — |
| **Prueba de avisos** (`test`) | 🔔 | campana | Ninguna | — |

- El emoji va al principio del título, seguido del nombre del tipo («🎂 Cumpleaños») o de un título propio («🎬 Nuevo vídeo: Navidades 1970–2005», «✨ Novedad en PhotoTag: Fotos en color»).
- Los textos del cuerpo de cada aviso no cambian.

### Aviso nuevo: vídeos nuevos

- Preferencia **«Vídeos nuevos»** (activada por defecto).
- Entra en el resumen agrupado como el resto: un vídeo → «🎬 Nuevo vídeo: <título>», con su miniatura, abre el vídeo; varios → «🎬 3 vídeos nuevos» («El más reciente: <título>»), con la miniatura del más reciente, abre «Vídeos».
- Se avisa de los vídeos **automáticos** y de los **manuales creados por otros**; nunca a quien creó el vídeo.
- Los vídeos de cumpleaños no se avisan aquí: ya los anuncia el aviso de cumpleaños.
- Respeta los vetos: no se avisa a un usuario de vídeos cuyos protagonistas tiene vetados ([vetar personas](vetoes.md)).

## Imágenes de los avisos

### URLs firmadas

El navegador descarga la imagen del aviso **sin la sesión** de PhotoTag, así que la vista habitual (que exige sesión) no sirve. Para no hacer públicas las imágenes:

- Cada imagen se sirve en **`/n/<token>.jpg`**, donde el token es una firma de Django (`TimestampSigner` con una sal propia) de: tipo de imagen (`video`, `faces`, `photos`), objetos (vídeo, personas o fotos) y usuario destinatario; la fecha va en la firma.
- Caduca a las **`NOTIFY_IMAGE_TTL_HOURS`** (por defecto 72). Pasado ese tiempo, o con un token manipulado o de otro tipo, responde 404 (y lo registra en el log).
- Un token solo sirve para **esa imagen, para ese usuario**. No da acceso a nada más y no se puede adivinar.
- La vista es pública (`login_not_required`), con `Cache-Control: private, max-age=<lo que le quede de validez>` y sin `Vary`.
- La URL solo viaja dentro del aviso push, que va cifrado de extremo a extremo hasta el dispositivo (Web Push). Es relativa: el service worker la resuelve en el origen de PhotoTag.

### Cómo se generan

- En el `worker`, al preparar el aviso (`notifications/services/images.py`), se compone la imagen y se guarda en la caché de imágenes derivadas (`/data/cache/notify/`, ver [caché de imágenes](security.md)); si falta cuando el móvil la pide, la vista la genera. Se borra al caducar su token (limpieza diaria de la caché).
- Formato pensado para Android: **apaisada 2:1** (1024 × 512), JPEG de calidad 82, menos de 150 KB (baja la calidad si hace falta).
  - **Vídeo**: su miniatura recortada a 2:1 con un ▶ blanco semitransparente en el centro.
  - **Cumpleaños**: la cara de la persona (la de su avatar o, si no tiene, su mejor cara) **centrada** en un círculo, sobre un fondo con la misma foto muy desenfocada. Con varios cumpleaños el mismo día, hasta 3 caras en fila. Para quienes ya no están, en blanco y negro.
  - **Preguntas, respuestas, historias, escaneos, fotos nuevas**: la foto (o un mosaico de hasta 3) recortada a 2:1 sobre el centro de sus caras.
  - **Novedades**: la imagen de la entrada, que ya es estática; no necesita token.
- Las caras de personas **vetadas** por el destinatario se difuminan como en el resto de la aplicación; si la persona principal del aviso está vetada, el aviso no se envía (como ya ocurre).
- Si algo falla al generar la imagen, el aviso se envía igualmente sin ella.

## Iconos

- Un icono por tipo, de 192 × 192 px (glifo blanco sobre un círculo del color de la marca), en `static/notifications/<símbolo>.png`, y su versión **monocroma** de 96 × 96 px para la barra de estado de Android (`<símbolo>-badge.png`, glifo blanco sobre transparente).
- Se generan desde los símbolos de Material Symbols del sprite con `scripts/agents/notification_icons.mjs` (Playwright) y se commitean. Son estáticos y públicos: no contienen nada privado.

## Carga del aviso y service worker

```json
{
  "kind": "birthdays",
  "title": "🎂 Cumpleaños",
  "body": "Hoy es el cumpleaños de la abuela Carmen: 85 años 🎂",
  "url": "/videos/88/",
  "tag": "phototag-birthdays",
  "image": "/n/<token>.jpg",
  "actions": [
    {"action": "video", "title": "Ver su vídeo", "url": "/videos/88/"},
    {"action": "photos", "title": "Ver sus fotos", "url": "/gallery/?person=12"}
  ]
}
```

- `kind` decide el **icono**, el **badge**, la **vibración** y si vuelve a sonar en el service worker (mapa inyectado desde `payloads.service_worker_kinds()`, con el icono de la app como respaldo para tipos desconocidos, así una carga antigua sigue funcionando).
- `image` y `actions` son opcionales. Como mucho 2 botones; sus textos van traducidos al idioma de la suscripción.
- `notificationclick`: si se pulsa un botón, abre su `url`; si se toca el aviso, la `url` principal. Si ya hay una ventana de PhotoTag abierta, la reutiliza y navega en ella.
- **Vibración** en Android: un patrón alegre en los cumpleaños (`[100, 50, 100, 50, 200]`), suave en los de quienes ya no están (`[200]`) y el del sistema en el resto.
- `renotify` solo en los cumpleaños, los vídeos y las novedades; el resto, sin volver a sonar si sustituyen a uno anterior con el mismo `tag`.
- La carga cabe en el límite de Web Push (unos 4 KB): nunca se mandan imágenes dentro, solo URLs; si un texto fuera demasiado largo, se recorta.

## Preferencias y privacidad

- Preferencia por usuario: **«Mostrar imágenes en los avisos»** (activada por defecto). Desactivada, los avisos llevan emoji, icono y botones, pero nunca imagen.
- En la pantalla de preferencias, una nota: «Las imágenes pueden verse en la pantalla de bloqueo. En Android puedes ocultar el contenido de los avisos con el móvil bloqueado desde los ajustes del sistema».
- Las anécdotas y los retos nunca llevan caras.
- La regla de [notificaciones](notifications.md) sobre nombres no cambia: los textos siguen sin nombres salvo en los cumpleaños, en quien cuenta las historias y en el título de un vídeo nuevo.

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `NOTIFY_IMAGE_TTL_HOURS` | `72` | Validez de las URLs de imagen de los avisos |

## Tests

`tests/test_rich_notifications.py`: emoji, `kind`, botones y tamaño de cada carga; tokens (válido sin sesión; caducado, manipulado o de otro tipo → 404); imágenes 2:1 y < 150 KB, cumpleaños con una y tres caras, blanco y negro, caras vetadas difuminadas, fallo → aviso sin imagen; preferencia de imágenes; vídeos nuevos (agrupado, nunca al creador, sin cumpleaños, vetos); anécdotas y retos sin imagen; service worker (todos los tipos, respaldo del icono, URL de los botones); iconos presentes; limpieza de `/data/cache/notify/`.

## Criterios de aceptación

1. En Android, el aviso de un vídeo nuevo muestra su miniatura al desplegarlo y un botón «Ver vídeo».
2. El aviso de cumpleaños muestra la cara de quien los cumple al desplegarlo, con 🎂 en el título, y en iPhone se ve con su 🎂.
3. Cada tipo de aviso tiene su emoji y, donde la plataforma lo admite, su icono propio.
4. Las imágenes de los avisos no son accesibles sin un enlace firmado y dejan de funcionar a los 3 días.
5. Quien desactiva «Mostrar imágenes en los avisos» no recibe imágenes.
6. Los avisos de anécdotas no enseñan ninguna cara.

## Fuera de alcance

- Responder desde el propio aviso (por ejemplo, votar sin abrir la app).
- Avisos con sonido propio.
- Imágenes en los avisos de iOS (la plataforma no lo permite).
