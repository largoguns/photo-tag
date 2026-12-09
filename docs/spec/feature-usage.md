# Uso de funcionalidades y preguntas a quien no las usa

> Especificación de funcionalidad. Mide qué funcionalidades de PhotoTag se usan, por quién y cuánto, para decidir cuáles mejorar y cuáles retirar; y pregunta a quien no ha usado una por qué. Se apoya en la [auditoría](administration.md#auditoría) y en las [novedades](whats-new.md).

## Objetivo

PhotoTag tiene ya muchas funcionalidades y no se sabe cuáles se usan. La auditoría registra lo que cambia datos (votos, propuestas, subidas), pero no lo que solo se mira o se toca: abrir el árbol, jugar al quiz, el fundido de color, la pantalla completa, reproducir un vídeo.

Se quiere:

1. **Medir** el uso de cada funcionalidad: cuántas personas, cuántas veces, tendencia y último uso, en total y **por persona**.
2. Un **panel** en Administración para ver de un vistazo qué triunfa y qué es candidato a retirar.
3. **Preguntar** a quien no ha usado nunca una funcionalidad por qué, con una tarjeta discreta, para distinguir «no la conocía» de «no me hace falta» o «no la entiendo».

## Principios

- **Transparente**: en Mi perfil, una línea explica que PhotoTag registra qué funcionalidades se usan para mejorarla, y lo ven los administradores.
- **Barato**: registrar un uso no puede ralentizar nada. Una escritura pequeña por pantalla (o agrupada), nunca por cada foto deslizada.
- **Sin contenido**: se registra qué funcionalidad se usó, quién y cuándo; nunca qué foto, qué texto ni qué búsqueda.
- **Temporal**: el detalle se guarda 180 días; después solo quedan totales mensuales.
- Solo cuentan los **colaboradores** (el superadmin y los administradores también, pero se pueden filtrar).

## Catálogo de funcionalidades

Fichero **`phototag/features.json`** en el repositorio (como `whats_new.json`), con una entrada por funcionalidad:

```json
{
  "key": "then_now",
  "name": {"es": "Antes y ahora", "en": "Then and now"},
  "icon": "compare",
  "since": "2026-11-20",
  "area": "explore",
  "views": ["then_now_capture", "then_now_detail"],
  "events": ["then_now.fade"],
  "whats_new": 4,
  "ask": true
}
```

- `views`: nombres de URL de Django cuyas visitas cuentan como uso.
- `events`: eventos del navegador (ver abajo) que cuentan como uso.
- `since`: fecha de estreno (para las preguntas y para no marcar como «sin uso» lo recién llegado).
- `whats_new`: `seq` de su entrada de novedades, si la tiene.
- `ask`: si se puede preguntar por ella (no tiene sentido preguntar por «Inicio»).
- `area`: para agrupar en el panel (catalogar, explorar, jugar, recordar, administrar).

Contenido inicial: el agente lo elabora a partir de las pantallas y las especificaciones existentes (unas 30 entradas: Galería, Vista inmersiva, Fundido de color, Árbol, Mapa, Personas, Quiz, Anécdotas, Retos, Historias de voz, Preguntas, Antes y ahora, Vídeos, Música en los vídeos, Cumpleaños, Recuerdo del día, Escanear con el móvil, Subir, Restaurar, Colorear, Novedades, Notificaciones, Mi progreso y logros, etc.) y lo deja para que el propietario lo revise.

**Validación** (test, como el de novedades): JSON válido, `key` únicas, nombres en los dos idiomas, iconos del sprite, `views` que existen en las URL, `events` declarados en el JS, `whats_new` que existe.

Un test adicional comprueba que **toda vista con nombre** de la aplicación pertenece a alguna funcionalidad o a una lista explícita de excluidas (login, estáticos, APIs internas…), para que una pantalla nueva no quede sin medir.

## Registro

### En el servidor

Un middleware, tras cada respuesta correcta (2xx) a un usuario con sesión, resuelve el nombre de la URL y, si pertenece a una funcionalidad, registra el uso:

- Las peticiones HTMX cuentan igual que las de página completa.
- **Una vez por funcionalidad, usuario y día como máximo** en la tabla de detalle (se guarda la primera y se incrementa un contador), para que deslizar 50 fotos no escriba 50 filas.
- La escritura no debe fallar la petición: si falla, se registra en el log y se sigue.

### En el navegador

Para lo que no pasa por el servidor (fundido de color, pantalla completa, reproducir un vídeo, deslizar en la vista inmersiva, abrir una tarjeta…):

- `PhotoTag.track("then_now.fade")` en `static/js/app.js` acumula los eventos en memoria y los envía en lote con `navigator.sendBeacon` a `POST /usage/` (con sesión y CSRF) cada 30 s y al ocultar la página.
- El servidor solo acepta eventos declarados en `features.json`, como mucho 50 por envío.

### Datos

- `FeatureUsage`: usuario, `feature` (key), día, `count`, primera y última hora del día. Única por (usuario, feature, día).
- `FeatureUsageMonthly`: usuario, feature, mes, días con uso, usos. Lo rellena una tarea nocturna al pasar los 180 días, y entonces se borra el detalle.
- Índices por `feature` y día.

## Panel «Uso de funcionalidades»

**Administración → Sistema → «Uso de funcionalidades»** (administradores: el bloque Sistema se les muestra solo con esta fila; el superadmin ve además Archivo y copias, Usuarios y Auditoría). Periodo: 30 días (por defecto), 90 días, 12 meses. «Incluir administradores» suma también su uso (por defecto solo cuentan los colaboradores).

### Vista general

Una fila por funcionalidad, agrupadas por área y ordenadas de más a menos usada, con:

- icono y nombre;
- **personas que la usan** en el periodo sobre el total de colaboradores activos, con una barra («4 de 7»);
- **usos** (suma de contadores) y **días con uso**;
- **tendencia** frente al periodo anterior (↑ ↓ =, con el porcentaje);
- **último uso** («hace 3 días»);
- etiqueta **«Candidata a retirar»** si, con más de 60 días desde su estreno, la ha usado como mucho 1 persona en los últimos 90 días;
- etiqueta **«Nueva»** si tiene menos de 30 días.

Arriba, tres cifras: funcionalidades usadas por todos, por la mitad o más, y candidatas a retirar.

### Una funcionalidad

Al pulsar una fila:

- gráfico de usos por semana (12 meses; las semanas que ya solo están en los totales mensuales reparten el mes por días), con su tabla;
- **por persona**: quién la usa, cuántas veces, último uso; y quién **nunca** la ha usado;
- **respuestas a las preguntas** (ver abajo): recuento por respuesta y las respuestas «Otra cosa» con su texto, con quién respondió;
- enlace a su entrada de Novedades.

### Una persona

Desde la ficha de usuario (y desde la vista de una funcionalidad), su uso: qué funcionalidades usa más, cuáles nunca, días activos y su última actividad.

## Preguntas a quien no la usa

### Cuándo se pregunta

A cada colaborador, como mucho **una pregunta a la semana** (`USAGE_ASK_INTERVAL_DAYS`, 7), por una funcionalidad que cumpla todo esto:

- `ask: true` en el catálogo;
- estrenada hace más de **21 días** (`USAGE_ASK_AFTER_DAYS`);
- esa persona **nunca** la ha usado;
- esa persona ha estado activa al menos 5 días desde el estreno (no se pregunta a quien casi no entra);
- no se le ha preguntado antes por ella (nunca se repite la misma pregunta).

Si hay varias, se elige la más antigua sin preguntar.

### Cómo se pregunta

Una **tarjeta pequeña en Inicio**, debajo de «Tu siguiente paso», nunca una ventana:

> **¿Has probado Antes y ahora?** (icono de la funcionalidad)
> Vimos que todavía no la has usado. ¿Por qué?
> [No sabía que existía] [No me hace falta] [No entiendo cómo funciona] [Otra cosa…]
> ✕

- Un toque responde. «Otra cosa…» abre un campo de texto de una línea (hasta 200 caracteres) con «Enviar».
- **«No sabía que existía»**: tras responder, la tarjeta muestra la entrada de Novedades de esa funcionalidad con su botón «Probar».
- **«No entiendo cómo funciona»**: tras responder, «Gracias, lo revisaremos» y el enlace a la funcionalidad.
- La ✕ la cierra sin responder (cuenta como preguntada, respuesta «sin respuesta»).
- No aparece en la primera semana de uso de un colaborador nuevo ni si tiene pendiente una celebración o novedades (las novedades primero).

### Datos

- `UsageQuestion`: usuario, feature, fecha, respuesta (`unknown`, `not_needed`, `confusing`, `other`, `dismissed`), texto (para `other`).
- Si alguien responde y después usa la funcionalidad, se apunta (`used_after`): sirve para saber si la pregunta ayudó a descubrirla.

## Mantenimiento

- Tarea nocturna: agrega a mensual y borra el detalle de más de 180 días (`USAGE_DETAIL_DAYS`).
- `python manage.py usage_report [--days 90]`: el resumen del panel en texto, para la consola.
- Al retirar una funcionalidad, se quita del catálogo; sus datos se conservan en la tabla mensual con la `key` (el panel la muestra en «Retiradas» si tiene datos).

## Variables de entorno

| Variable | Defecto | Descripción |
|---|---|---|
| `USAGE_TRACKING` | `true` | Registrar el uso |
| `USAGE_ASK` | `true` | Hacer preguntas |
| `USAGE_ASK_AFTER_DAYS` | `21` | Días desde el estreno antes de preguntar |
| `USAGE_ASK_INTERVAL_DAYS` | `7` | Días mínimos entre preguntas a una persona |
| `USAGE_DETAIL_DAYS` | `180` | Días que se guarda el detalle |

## Tests

- Middleware: una visita a una vista del catálogo crea o incrementa su fila del día; una respuesta 4xx/5xx o sin sesión no cuenta; un fallo al escribir no rompe la petición.
- `/usage/`: acepta eventos declarados, rechaza los desconocidos, limita a 50, exige sesión y CSRF.
- Validación de `features.json` y el test de vistas sin funcionalidad.
- Panel: personas, usos, tendencia, último uso, «Candidata a retirar» y «Nueva» con datos de prueba; solo administradores.
- Preguntas: se elige la funcionalidad correcta según las reglas; como mucho una por semana; nunca se repite; no a colaboradores nuevos ni con novedades pendientes; cada respuesta se guarda; «No sabía que existía» muestra la novedad; `used_after` se marca al usarla después.
- Agregado mensual y borrado del detalle.
- Rendimiento: el middleware añade como mucho una consulta por petición.
- Revisión visual del panel y de la tarjeta de pregunta en 390 px y 1440 px.

## Criterios de aceptación

1. En el panel se ve qué funcionalidades usa toda la familia y cuáles casi nadie, con el detalle por persona.
2. Las funcionalidades poco usadas aparecen marcadas como candidatas a retirar.
3. Quien no ha probado una funcionalidad recibe, como mucho una vez por semana, una pregunta de un toque, y sus respuestas se ven en el panel.
4. Registrar el uso no se nota en la velocidad de la aplicación.

## Fuera de alcance

- Preguntas abiertas o encuestas largas.
- Medir tiempos de permanencia o recorridos entre pantallas.
- Analítica externa (nada sale de PhotoTag).

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `whats-new.md`: el catálogo de funcionalidades enlaza con las entradas; al añadir una funcionalidad nueva se añade también a `features.json`.
- `admin-home-redesign.md`: la fila «Uso de funcionalidades» en el bloque Sistema (icono `monitoring`, porque el paquete de iconos no trae `insights`; dato: «N candidatas a retirar»).
- `home.md`: la tarjeta de pregunta en Inicio.
- `AGENTS.md`: toda funcionalidad nueva se da de alta en `features.json` (lo comprueba el test de vistas).

## Implementación

- Catálogo y validación: `phototag/features.json` y `phototag/features.py` (`EXCLUDED_VIEWS` es la lista de vistas que no son una funcionalidad: acceso, imágenes, sondeos y la administración interna).
- Registro: `catalog.middleware.FeatureUsageMiddleware` y `catalog/services/feature_usage.py`. Cada uso es una sola sentencia (`INSERT … ON CONFLICT … DO UPDATE … RETURNING`); solo el primer uso del día de esa funcionalidad mira las preguntas para apuntar `used_after`.
- Navegador: `PhotoTag.track()` en `static/js/app.js`; eventos actuales: `photo.fullscreen`, `photo.version`, `immersive.swipe`, `then_now.compare`, `home.memory` y `home.birthday`.
- Tarea nocturna `feature_usage_fold` (04:50) en el `worker`.
