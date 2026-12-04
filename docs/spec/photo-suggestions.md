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
- **Implementación:** `scanner/services/scene.py` (huellas), `catalog/services/photo_suggestions.py` (índice cargado una vez por petición y puntuación) y `catalog/services/batch_tagging.py` (lote). Sin dependencias Python nuevas.

## Fecha por quién sale

Además de las fotos parecidas, el panel de fecha de una foto sin fecha sugiere un año o un rango por las fechas de nacimiento y fallecimiento (y la edad aparente, si hay modelo) de quien sale en ella ([fechas de vida](life-dates.md)).
