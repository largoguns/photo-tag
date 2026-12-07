# Notificaciones push (app `notifications`)

Avisos Web Push (estándar VAPID) en los dispositivos que cada usuario active desde «Mi perfil». En Android funcionan desde el navegador; en iOS/iPadOS ≥ 16.4 solo con la app instalada ([diseño responsive](ui.md)) y activándolos desde un botón dentro de ella.

- Tres tipos, activables por usuario: **fotos nuevas para catalogar**, **propuestas pendientes de mi voto** (de otros autores y no votadas) y **mis propuestas aceptadas o rechazadas**.
- **Resumen agrupado**: el `worker` revisa cada `NOTIFY_POLL_MINUTES` (10) lo ocurrido desde el último aviso de cada tipo y envía como mucho uno por tipo cada `NOTIFY_MIN_INTERVAL_MINUTES` (60). En las horas de silencio `NOTIFY_QUIET_HOURS` (`22-9`, zona `TZ`) no se envía nada; lo acumulado se avisa al terminar.
- **Preguntas y respuestas** ([preguntas](questions.md), preferencia propia): mismo resumen agrupado, con las preguntas nuevas para mí y las respuestas nuevas a mis preguntas.
- **Historias nuevas** ([historias contadas](voice-stories.md), preferencia propia, activada por defecto): mismo resumen agrupado, nunca a su autor; abre la foto de la primera en sus historias.
- **Cumpleaños** ([fechas de vida](life-dates.md)): «Cumpleaños» (activada por defecto), «Cumpleaños de quienes ya no están» (desactivada) e «Incluir mascotas en los cumpleaños» (desactivada). Un aviso al día, tras las horas de silencio, con los cumpleaños del día agrupados; nunca el propio.
- **Novedades de PhotoTag** ([novedades](whats-new.md), solo colaboradores, activada por defecto): un único aviso por versión desplegada con las entradas nuevas («Novedad en PhotoTag: Fotos en color» o «3 novedades en PhotoTag»), respetando las horas de silencio; abre la página «Novedades». Nunca se repite ni llega a quien ya las vio en la ventana.
- **Eventos y lugares nuevos para revisar** (solo administradores, preferencia propia): mismo resumen agrupado; abre Administración → Tipos de evento (o Ubicaciones si solo hay lugares).
- Al activar los avisos no se notifica el histórico anterior.
- Textos genéricos, sin nombres de personas (salvo el de quien cuenta las historias nuevas, si es una sola, y el de quien cumple años), en el idioma con el que se suscribió cada dispositivo. Al tocar el aviso se abre la pantalla correspondiente (siguiente foto sin catalogar, galería «pendientes de mi voto» o, para las propuestas resueltas, Inicio).
- **Escaneos terminados** (preferencia «Mis escaneos terminados», activada por defecto): quien pulsa «Escanear» recibe un aviso **inmediato**, sin agrupar ni horas de silencio, cuando el escaneo ya está procesado («4 fotos listas del escaneo de las 13:10», que abre la primera foto), si era un duplicado o si falló (con el motivo, abre la pantalla de escaneo). No se muestra si la pantalla de escaneo está a la vista, porque ya enseña el resultado.
- Las suscripciones caducadas (respuesta 404/410 del servicio push) se eliminan. Sin claves VAPID configuradas la función queda desactivada.
- Envío con `pywebpush`. Las claves se generan con `python manage.py generate_vapid_keys`.
