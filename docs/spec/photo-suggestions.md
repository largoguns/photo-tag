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
