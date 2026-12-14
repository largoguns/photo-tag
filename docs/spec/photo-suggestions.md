# Sugerencias de evento, fecha y ubicación

Igual que con las caras ([sugerencias de identidad](scanner.md#sugerencias-de-identidad)), el sistema **sugiere** el evento, el año y la ubicación de una foto a partir de las fotos ya catalogadas que más se le parecen, pero **nunca los asigna**: pulsar una sugerencia crea una propuesta normal con el voto del usuario, o la guarda al momento si es administrador.

- **Señales**, entre la foto y cada foto con evento, fecha o ubicación aceptados:
  - **parecido visual**: coseno de las huellas de escena ([huella de escena](scanner.md#huella-de-escena-y-rasgos-de-la-copia)). Por debajo de 0,55 no cuenta y desde 0,85 cuenta entero;
  - **copia parecida**: distancia entre los rasgos de la copia ([huella de escena](scanner.md#huella-de-escena-y-rasgos-de-la-copia)), cada uno dividido por su escala;
  - **mismo escaneo**: las fotos de una misma página del álbum suelen ser del mismo momento;
  - **mismas personas**: proporción de personas aceptadas en común (Jaccard).
- **Combinación** por campo con un «o» ruidoso, `1 − Π(1 − wᵢ·sᵢ)`: una señal fuerte basta y varias se refuerzan. Los pesos dependen del campo. En el evento cuentan sobre todo el parecido visual, el escaneo y las personas. En la fecha cuentan el escaneo, el parecido y la copia; la copia sola nunca basta, porque muchas fotos comparten tipo de copia. En la ubicación manda el parecido visual.
- **Evento**: los pares (tipo, descripción) de las fotos de referencia (todos los eventos de cada una), puntuados por la foto más parecida que lo tenga; así «Boda de Luis y Ana» pasa a sus hermanas de escaneo. **Ubicación**: igual, con las ubicaciones activas y aceptadas.
- **Fecha**: se toman las 7 fotos fechadas más parecidas por encima del umbral y se calcula la mediana ponderada de sus años (las fechadas solo por década cuentan como su año central, con la mitad de peso). Si la dispersión media no pasa de 3 años y no dominan las fechadas por década, se sugiere el **año** y después su **década**. Si no, solo la **década**.
- Se sugiere a partir de `SCENE_MATCH_THRESHOLD` (0,5) y es «muy probable» desde `SCENE_MATCH_STRONG` (0,75). Cada sugerencia muestra su motivo principal («Mismo escaneo», «Se parece», «Copia parecida», «Mismas personas») y la miniatura de la foto en que se basa.
- Solo en los campos **sin valor aceptado**; en el evento, mientras la foto tenga hueco, sin los eventos que ya tiene ni los tipos sin protagonistas que ya tiene ([varios eventos por foto](multiple-events.md)). No se sugieren valores con propuesta abierta en la foto ni tipos de evento o ubicaciones provisionales o inactivos. Una foto nunca se sugiere a sí misma y las descartadas no cuentan.
- **En lote** ([pantallas](screens.md)): para la selección se promedia, por cada valor, lo bien que encaja con cada foto. Una foto seleccionada que ya lo tiene cuenta como encaje completo («Ya la tienen 2 de las seleccionadas»).
- **Calibración**: `python manage.py evaluate_suggestions [--signals] [--limit N]` hace una validación *leave-one-out* sobre las fotos catalogadas. Da el acierto en primera posición y entre las tres primeras por campo, con todas las señales y con cada una sola, para ajustar pesos y umbrales con los datos reales.
- **Comparar con tu foto**: ver la [sección propia](#comparar-con-tu-foto).
- **Implementación:** `scanner/services/scene.py` (huellas), `catalog/services/photo_suggestions.py` (índice cargado una vez por petición y puntuación) y `catalog/services/batch_tagging.py` (lote). Sin dependencias Python nuevas.

## Fecha por quién sale

Además de las fotos parecidas, el panel de fecha de una foto sin fecha sugiere un año o un rango por las fechas de nacimiento y fallecimiento (y la edad aparente, si hay modelo) de quien sale en ella ([fechas de vida](life-dates.md)).

## Comparar con tu foto

Para confirmar una sugerencia hay que ver la foto **al lado** de la parecida, a buen tamaño.

- **Dónde se abre**: en cada sugerencia de evento, fecha y ubicación, la miniatura de la foto de referencia es un botón propio, «Comparar con tu foto», con un icono ⇆ en su esquina; el resto de la tarjeta propone, como siempre. En las [sugerencias de identidad](scanner.md#sugerencias-de-identidad), la cara de la sugerencia.
- **La hoja** (`photo_compare`, parcial cargado con HTMX en un `<dialog>` fuera de las pestañas del panel): desde 840 px, dos columnas iguales, «Tu foto» a la izquierda y «Foto parecida» a la derecha, cada foto encajada (`object-fit: contain`) sobre fondo oscuro y hasta 70vh de alto; en el móvil, una encima de otra, de hasta 40vh.
- **Debajo de cada foto**, lo que ayuda a decidir: las personas identificadas (sin las vetadas), sus eventos, su fecha y su ubicación aceptados y, en la de referencia, lo sugerido destacado («Sugerido: Boda · Luis y Ana»).
- **Más fotos** (eventos y ubicaciones): con ‹ › se pasan hasta **8 fotos** que ya tienen ese evento o esa ubicación aceptados, la de referencia primero y después las más parecidas a tu foto según el índice de sugerencias (a igualdad, las más recientes), con «2 de 6». En las fechas, solo la de referencia.
- **Caras**: a la izquierda la cara de tu foto, grande; a la derecha la cara que coincidió y, con ‹ ›, hasta **6 caras más de esa persona**, las más parecidas primero (las edades cambian y así se elige una parecida).
- **Zoom**: tocar una foto la abre a pantalla completa con el zoom del visor de la foto (en las caras, la foto entera de esa cara). Sin zoom sincronizado.
- **Acciones**: «Sí, es este evento», «Sí, es esta fecha», «Sí, es este lugar» o «Sí, es <persona>» envían el mismo formulario que la sugerencia (propone, o guarda al momento si es administrador), y «Cerrar».
- **Permisos**: requiere sesión; la foto de referencia y las que se pasan son fotos visibles como en la galería (no descartadas y de escaneos revisados); una referencia o una cara que el usuario no puede ver (descartada o vetada) responde 404. Las imágenes van por `photo_image` (1600 px, el tamaño más cercano a 1200 que existe, con carga diferida, nunca el original) y `face_image`, con la clave de imagen del usuario.
- **Implementación**: `catalog/services/compare.py`; una consulta para las demás fotos más la ordenación con el índice, como mucho 8.

## Mismo momento

Al catalogar, las fotos **del mismo momento** (el mismo baño, los mismos niños, unos minutos de diferencia) acaban en un evento cajón de sastre o sin descripción. El sistema las reconoce y ofrece **crear un evento concreto para todas**.

- **Candidatas** (`photo_suggestions.same_moment`): otra foto visible (no descartada, de escaneo revisado) con la **misma escena** (coseno de las huellas ≥ 0,85) o del **mismo escaneo** con coseno ≥ 0,7. El grupo crece por enlace simple: se añaden las candidatas de las candidatas, como mucho **2 saltos** y **30 fotos** con la de partida. Se excluyen las que ya tienen un **evento concreto distinto** de los de la foto. Cada candidata lleva su parecido, si es **fuerte** (≥ 0,9 o del mismo escaneo) y su evento, fecha y lugar aceptados. Se usa el índice de las sugerencias; la matriz de huellas se recorre una sola vez y el segundo salto solo compara las filas que aún pueden estar a dos pasos. Los vetos no ocultan fotos (solo difuminan caras): las miniaturas van con la clave de imagen del usuario.
- **Tipo cajón de sastre y evento concreto**: `EventType.is_catch_all` («Tipo cajón de sastre», editable en Administración › Tipos de evento; una migración lo marca en «Misceláneo»). Un evento **no es concreto** si su tipo es cajón de sastre o no tiene descripción.
- **Sustitución**: al **aceptar** la propuesta de un evento concreto en una foto cuyo único evento no es concreto y es del mismo tipo o de un tipo cajón de sastre, ese evento **se sustituye** (la propuesta pasa a «cambiar» ese evento) en lugar de añadirse otro; queda en la auditoría como `event.superseded`. Las fotos con varios eventos concretos siguen igual ([varios eventos por foto](multiple-events.md)).
- **Dónde se ofrece**:
  1. en el panel de evento de la foto (editando y con hueco), una tarjeta sobre las sugerencias: «N fotos parecen del mismo momento», sus miniaturas apiladas y «Crear evento para este momento»;
  2. en la comparación de un evento (`photo_compare`), el botón secundario «Crear evento para este momento» junto a «Sí, es este evento» si la foto de referencia es candidata;
  3. tras proponer o aceptar una sugerencia de evento no concreto («¿Misceláneo?»), un aviso «Hay N fotos del mismo momento» con «Crear un evento para ellas».
- **La hoja** (`<dialog class="sheet sheet-wide">`, fuera de las pestañas): la foto actual fija; las candidatas fuertes marcadas y el resto sin marcar bajo «Quizá también», cada una con su evento actual en pequeño («Misceláneo», «—»); tocar una miniatura la compara sin cerrar la hoja. Tipo (el de la primera sugerencia de evento o el más repetido entre las candidatas; si es cajón de sastre, sin elegir y con «Elige un tipo más concreto si lo hay»; nunca tipos con protagonistas) y descripción obligatoria. Si alguna candidata tiene fecha o lugar aceptados, «Poner también la fecha 1978 a las que no la tienen» y lo mismo con el lugar, marcados si todas las que lo tienen coinciden. «Crear evento para N fotos» y «Cancelar».
- **Al guardar** (`moment_event`, `catalog/services/moments.py`, en una transacción): una propuesta `EVENT` por foto marcada, por el mismo camino que a mano (`voting.create_proposal`, con el voto del usuario; un administrador la guarda al momento y se aplica la sustitución), y las de `DATE` y `LOCATION` marcadas solo en las fotos que no las tienen; `event.moment_created` en la auditoría con el número de fotos. El panel se refresca con «Propuesto el evento "…" para N fotos» («Guardado» para un administrador), diciendo cuántas se saltaron y por qué. Las notificaciones de votos pendientes ya van agrupadas en un resumen: uno, no N.
- **Límites**: 30 fotos por acción; se salta la foto con una propuesta abierta del mismo evento (tipo y descripción). Permisos y votos, los de siempre.

La versión 2, con el entorno (escena, fondo y ropa con DINOv2, «mismo sitio») y las candidatas en la página de cada evento, está en [event-matching.md](event-matching.md).
