# Celebraciones: pantalla al subir de nivel o conseguir un logro

> Especificación de funcionalidad. Amplía [gamificación](gamification.md): además del aviso push, una **pantalla completa** de celebración, como la de los juegos, que el colaborador acepta. Usa los niveles con cinturón y estrellas de la petición de cambio «niveles hasta el 21» (debe estar implementada antes).

## Objetivo

Hoy, subir de nivel o conseguir un logro solo genera un aviso push, que se pierde entre los demás o ni llega (avisos desactivados, iPhone sin la PWA instalada). Se quiere que se **vea** dentro de la aplicación, con una pantalla de celebración que ocupa toda la pantalla, con la **foto del colaborador en el centro**, y que hay que aceptar.

## Principios

- Solo **colaboradores** (los únicos que puntúan).
- Cada celebración se muestra **una vez** y queda marcada como vista al aceptarla.
- **Nunca interrumpe** lo que se está haciendo: espera a una pantalla normal (ver «Cuándo se muestra»).
- Nunca dos ventanas a la vez: la celebración va **antes** que la ventana de [novedades](whats-new.md), y las novedades esperan a que se cierre.
- Sin dependencias nuevas: animaciones con CSS y un JS propio pequeño; respeta `prefers-reduced-motion`.
- El aviso push no cambia: sigue sirviendo para enterarse fuera de la aplicación.

## Cuándo se crea

Modelo **`Celebration`**: usuario, tipo (`level` o `achievement`), nivel alcanzado o código del logro, fecha de creación y `seen_at`.

- Se crea donde hoy se envía el push: al cruzar un umbral de nivel (`scoring`, `announcements.level_up`) y al desbloquear un logro (`Achievement`).
- **Varios niveles de golpe**: una sola celebración, la del nivel más alto. Si ya había una de nivel sin ver, se sustituye por la nueva (solo interesa el último nivel).
- **Estreno de los nuevos niveles** (`announce_new_levels`): crea también una celebración de nivel para cada colaborador que suba, con el texto especial de estreno (ver «Contenido»).
- `rebuild_scores` no crea celebraciones (como no envía avisos).
- Si se retiran puntos y se baja de nivel, la celebración de nivel sin ver de un nivel que ya no se tiene se borra.
- Las celebraciones sin ver de **más de 30 días** se descartan, salvo la de nivel más reciente (quien vuelve tras mucho tiempo ve su nivel, no una cola de logros antiguos).

## Cuándo se muestra

- Al cargar una **página completa**, si el usuario tiene celebraciones sin ver. El servidor las incluye en la plantilla base (como las novedades) y el JS abre la ventana al cargar.
- **Tras una acción propia que la provoca** (votar, proponer, responder un quiz, publicar una anécdota…), aunque sea una petición HTMX: la respuesta lleva la cabecera `HX-Trigger: celebration` cuando el usuario tiene una celebración nueva, y el JS pide el fragmento a `/celebrations/next/` y la muestra en cuanto termine el intercambio. Así, el logro aparece justo después de conseguirlo.
- **No se muestra** (espera a la siguiente página normal) en: inicio de sesión, cambio obligatorio de contraseña, la pantalla de escaneo, el modo de vista inmersivo, «Antes y ahora» al hacer la foto, la grabación de historias, y **durante una partida del quiz**. En el quiz se muestra en la pantalla de resultados, al acabar la partida.
- Con varias pendientes, se muestran **en secuencia** en la misma ventana: primero el nivel y después los logros, del más antiguo al más reciente, con «Siguiente» entre ellas y un indicador de pasos (● ○ ○). Como mucho 3 logros; con más, la última pantalla añade «y N logros más», que lleva a Mi perfil → «Tu progreso».

## Contenido

Ventana a **pantalla completa** en el móvil y en el ordenador: fondo oscuro del tema con un resplandor radial del color del cinturón, contenido centrado en una columna de unos 480 px como máximo.

### Subida de nivel

De arriba abajo:

1. **Foto del colaborador en el centro**, grande (unos 180 px en el móvil, 220 px en el ordenador): su `avatar_face` o, si no tiene, un círculo con sus iniciales.
2. Alrededor, el **anillo del cinturón**, animado: parte del color del nivel anterior lleno y se rellena con el del nuevo (1 s). Si el nivel nuevo trae estrella (8 o 15), la insignia ★ aparece con un pequeño rebote al terminar el anillo.
3. **«¡Nivel 9!»** en grande.
4. El nombre del nivel: **«Restaurador de recuerdos»**.
5. **«Cinturón amarillo ★»**.
6. Una línea de progreso: «6 520 puntos · Siguiente: Historiador de la familia, a 8 000». En el nivel 21: «Has llegado al nivel máximo».
7. Botón principal **«¡Genial!»** y enlace secundario «Ver mi progreso» (Mi perfil → «Tu progreso»).

En el estreno de los nuevos niveles, el título es «¡Hay nuevos niveles!» y el texto añade «Con tus puntos ya eres nivel 9».

### Logro conseguido

1. **Foto del colaborador en el centro**, igual que en el nivel, con el **medallón del logro** superpuesto abajo a la derecha (unos 72 px, con su icono `Badge.icon` del sprite, fondo dorado y borde de la superficie del tema). El medallón entra con un giro corto.
2. **«¡Logro conseguido!»**.
3. Nombre del logro: **«Detective»**.
4. Lo que lo ha desbloqueado (`Badge.requirement`): «Identifica a 50 personas».
5. En los logros por grados, el grado: «Grado 2 de 3».
6. Botón **«¡Genial!»** (o «Siguiente» si quedan más pantallas) y enlace secundario «Ver mis logros».

### Animación

- **Confeti** dibujado en un `<canvas>` con JS propio (sin librerías): unas 120 piezas con los colores del cinturón y dorado, durante 2,5 s, solo al abrir cada pantalla.
- Entrada de la ventana con fundido y una ligera escala (250 ms).
- Vibración corta (`navigator.vibrate(60)`) en los dispositivos que la admitan.
- Sin sonido.
- Con `prefers-reduced-motion`: sin confeti, sin giros ni rebotes; el anillo aparece ya lleno y solo hay fundido.

## Aceptar

- La ventana es un `<dialog>` modal con el foco en el título y `aria-live` para el texto.
- Se cierra con **«¡Genial!»**, con **Esc** o con la ✕ de la esquina. Tocar fuera no la cierra (no hay «fuera»: ocupa toda la pantalla).
- Cerrarla o pasar a la siguiente **marca como vista** esa celebración: `POST` a `/celebrations/<id>/seen/` con CSRF (`sendBeacon` si se cambia de página). «Ver mi progreso» también la marca como vista.
- Si la ventana se cierra sin llegar a la última, las que no se vieron se muestran en la siguiente página normal.

## Preferencia

En Mi perfil, junto a «Mis niveles y logros» (el push): **«Celebrar en pantalla mis niveles y logros»**, activada por defecto. Desactivada, las celebraciones se crean igual pero se marcan como vistas sin mostrarse.

## Rendimiento

- Una sola consulta por página completa para saber si hay celebraciones sin ver (índice por usuario y `seen_at`), y solo para colaboradores.
- La cabecera `HX-Trigger` se añade en el mismo punto donde se crea la celebración (sin consultas extra en cada petición HTMX).
- La foto del avatar usa la URL versionada de siempre (con sesión, nunca estática pública).

## Tests

- Subir un nivel crea una celebración; subir dos de golpe, una sola del más alto; una de nivel sin ver se sustituye por la nueva.
- Desbloquear un logro crea una celebración; `rebuild_scores` no crea ninguna.
- Bajar de nivel borra la celebración sin ver de ese nivel.
- Las de más de 30 días se descartan salvo la de nivel más reciente.
- La página completa incluye la ventana si hay pendientes, y no en las pantallas excluidas ni durante una partida del quiz (sí en sus resultados).
- Una respuesta HTMX que provoca un logro lleva `HX-Trigger: celebration`; `/celebrations/next/` devuelve el fragmento de la siguiente pendiente.
- Orden: nivel primero, luego logros del más antiguo al más reciente; como mucho 3 logros y «y N logros más».
- Marcar como vista solo funciona con la celebración del propio usuario (404 con la de otro) y con CSRF.
- Con la preferencia desactivada no se muestra nada.
- Las novedades no se abren mientras hay una celebración pendiente, y se abren al cerrarla.
- Administradores y superadmin no tienen celebraciones.
- Revisión visual de las dos pantallas (con y sin avatar, con estrella nueva, nivel 21, estreno, secuencia de varias) en 390 px y 1440 px, y con `prefers-reduced-motion`.

## Criterios de aceptación

1. Al votar una propuesta que hace subir de nivel, en cuanto se vota aparece la pantalla con la foto en el centro, el anillo llenándose con el color nuevo y el confeti; al pulsar «¡Genial!» no vuelve a salir.
2. Quien consigue un logro mientras no estaba en la aplicación lo ve al abrirla.
3. Al llegar al nivel 8 se ve cómo el cinturón vuelve a blanco y aparece la primera estrella.
4. Una partida del quiz nunca se interrumpe; los logros del quiz aparecen en la pantalla de resultados.
5. Con «Reducir movimiento» activado en el sistema, la pantalla aparece sin animaciones.

## Fuera de alcance

- Compartir la celebración como imagen.
- Sonidos.
- Celebraciones colectivas (por ejemplo, al llegar al 50 % del álbum catalogado).

## Cambios en otros ficheros

- `README.md`: fila para este fichero.
- `gamification.md`: las celebraciones en «Avisos» y la preferencia nueva.
- `whats-new.md`: las novedades esperan a que se cierre la celebración.
- `notifications.md`: la preferencia «Celebrar en pantalla mis niveles y logros» junto a «Mis niveles y logros».
