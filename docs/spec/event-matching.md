# Fotos del mismo evento por lo que las rodea (v2)

**Amplía:** [sugerencias por fotos parecidas](photo-suggestions.md) (incluido «Mismo momento») y [detalle de evento](event-detail-redesign.md).
**Código:** `scanner/services/scene_v2.py` (huellas DINOv2), `scanner/services/geo_match.py` («mismo sitio»), `catalog/services/event_match_eval.py` y `event_match_eval` (evaluación), `catalog/services/event_candidates.py` (candidatas en la página del evento).

Objetivo: reconocer las fotos de un mismo evento no solo por quién sale, sino por el entorno: el sitio (paredes, azulejos, muebles, cuadros, árboles, la piscina), el color y el revelado de las copias, la ropa y la situación. Todo en el NAS (i3, CPU) con modelos locales; ninguna foto sale de casa.

**Orden:** fase 1 → decidir con números → fase 2 → fase 3. Las candidatas de la página del evento (3.2) valen ya con las señales de hoy.

**Estado:** fase 1 y la sección 3.2 (con las señales de hoy) hechas. La fase 2 y «Posibles eventos» (3.1) esperan al resultado de `event_match_eval` sobre las fotos del NAS.

## Fase 1 · Medir antes de cambiar

### 1.1 Señales nuevas (calculadas, aún sin usar en las sugerencias)

**Modelo:** DINOv2 ViT-S/14 (`facebook/dinov2-small`, Apache-2.0) exportado a ONNX por `onnx-community/dinov2-small` (revisión `8b1f705`), `models/scene_dinov2_small.onnx` (88,5 MB, sha256 en `models/remote.json`; origen y licencia en `models/NOTICE.md`). Se ejecuta con `onnxruntime` (ya era dependencia), 2 hilos, sobre la foto reducida a 224 × 224 (sin recortar) y normalizada con la media y la desviación de ImageNet. Sale `last_hidden_state` `[n, 257, 384]`: el token CLS y 16 × 16 parches. Ajuste `DINO_MODEL_PATH`.

| Campo | Qué es |
|---|---|
| `Photo.scene_v2` | Escena: el CLS (384 float16, norma 1) |
| `Photo.background_v2` | Fondo sin personas: media de los parches cuyo centro no cae en una persona (la caja de la cara y, debajo, una de ×3 su ancho y ×6 su alto, recortadas a la imagen); `null` si queda menos del 25 % |
| `Face.clothing_embedding`, `Face.clothing_color` | Ropa de cada cara con persona y de más de 40 px de ancho: CLS de la caja bajo la barbilla (×2,2 el ancho, ×2,5 el alto) y su color Lab medio |

Las calcula el `worker`: 20 fotos por pasada (las nuevas en minutos) y el resto de noche a las 4:40 (2000 por noche); también las caras a las que se les pone nombre después. Al recortar o girar se vuelven a calcular. A mano: `python manage.py scene_v2 --missing [--limit N]` o `--photo ID`, que dice los segundos por foto (caras incluidas). En el equipo de desarrollo, unos 0,2 s por pasada del modelo; en el NAS lo dirá ese informe.

### 1.2 «Mismo sitio» (solo en la evaluación y en 3.2)

ORB con 2000 puntos en copias de 800 px, emparejamiento con la prueba de Lowe (0,75) y homografía con RANSAC (5 px). Con **25 inliers o más** y una proporción de inliers de **0,25 o más** es «mismo sitio»: `geo` vale 0,5 y sube hasta 1 con 120 inliers; por debajo, 0. Solo para los **20 mejores** candidatos de cada foto, nunca para todos los pares.

### 1.3 La evaluación: `python manage.py event_match_eval [--sample 400] [--report ruta.md] [--no-geo]`

- **Verdad de referencia:** dos fotos con el mismo evento **específico** aceptado (tipo + descripción, `is_catch_all = False`) son positivas; con eventos específicos distintos, negativas.
- **Muestreo:** `--sample` fotos con evento específico, cada una contra todas las demás con evento específico.
- **Señales:** las de hoy (MobileNet `visual`, `print`, `scan`, `people`) y las nuevas (`scene2`, `background`, `clothing`: el mejor coseno de ropa entre caras de la misma persona; `geo`: en los 20 más cercanos por `scene2`).
- **Combinaciones:** la de hoy (el noisy-OR actual) y regresiones logísticas (en numpy, sin dependencias nuevas, con pesos por clase) con validación cruzada de 5 particiones por foto: hoy, + escena, + fondo y ropa, y todo.
- **Métricas:** precision@5 (cuántos de los 5 más cercanos comparten evento), recall@20 y precisión media (área bajo la curva precisión-exhaustividad) sobre todos los pares.
- **Informe** en Markdown: una tabla de señales, otra de combinaciones, los pesos aprendidos y **los casos** de `catalog/fixtures/event_match_cases.json` («Cumpleaños de María» 1996, «Villa Guarra» 1989: las fotos de ese evento y las `photo_ids` que se añadan) con la puntuación de cada señal por par.
- **Puerta:** termina con la recomendación. Se pasa a la fase 2 si la mejor combinación mejora la precision@5 en **10 puntos** o más sobre la de hoy, **o** si encuentra al menos un **30 %** más de candidatos correctos entre los 20 más cercanos sin perder precisión.

## Fase 2 · Usar las señales que ganen (pendiente de la puerta)

1. `SceneIndex.signals` gana `scene2`, `background`, `clothing` y `geo` (este solo en los mejores candidatos); MobileNet queda para las fotos sin `scene_v2`.
2. `event_match_train`, de noche: la regresión logística sobre los pares confirmados guarda sus pesos en `CatalogSettings.event_match_weights` con su precision@5; solo se usan si no son peores que los vigentes.
3. «Mismo momento» acepta también `background ≥ 0.8 y geo ≥ 0.5`, o la ropa de la misma persona `≥ 0.85` el mismo día.
4. Motivos: «mismo sitio», «misma ropa», «mismo fondo», «mismo revelado», «mismas personas» en lugar de «Se parece».
5. Personas del mismo evento: +0,15 a la puntuación de la cara (+0,3 con la misma ropa), sin pasar de «posible» por debajo de `FACE_FLOOR`.

## Fase 3 · Mostrarlo

### 3.1 Administración → «Posibles eventos» (pendiente de la fase 2)

Grupos de 3 a 40 fotos sin evento específico unidos por las señales de la fase 2, con «Crear evento», «Separar», «Unir con…» y «No es un evento».

### 3.2 Página del evento: «Puede que también sean de este evento»

En `event_detail`, tras las fotos, si hay candidatas (`event_candidates.find`):

- **Candidatas:** fotos visibles sin este evento, puntuadas contra **todo el evento**: la media de sus 3 mejores puntuaciones contra las fotos del evento, con la combinación de hoy (la de la fase 2 cuando la haya). Hace falta llegar al umbral (`SCENE_MATCH_THRESHOLD`), tener al menos **2** fotos del evento por encima de «posible» o **1** en «mismo sitio» (`geo ≥ 0.5`, comprobado solo en las 20 mejores con un solo apoyo) y no tener ya otro evento **específico** aceptado (las que solo tienen uno comodín sí salen). Como mucho **12**, de mejor a peor. Fuera las descartadas («No son de este evento») y, para cada usuario, las fotos donde sale alguien que ha vetado.
- **Aspecto:** una cuadrícula (2 columnas en móvil, 3 en tableta, 6 en escritorio) con la miniatura, los motivos como chips («mismo fondo», «mismo revelado», «mismo escaneo», «mismas personas», «mismo sitio») y el año, y una casilla. Botones (fijos abajo en móvil):
  - **«Añadir N al evento»** (cuenta las marcadas): una propuesta `EVENT` por foto, por las votaciones como siempre (la de un administrador se guarda directamente); si la foto solo tenía un evento comodín, se **sustituye** (regla de `event-from-same-moment.md`). Los avisos van agrupados como siempre.
  - **«No son de este evento»**: guarda `EventCandidateSkip(event_type, description_key, photo)` y no se vuelve a sugerir a este evento.
- **La comparación:** tocar una miniatura abre la comparación (`photo_compare`) con esa foto junto a la foto del evento más parecida, y «Sí, es este evento», que vuelve a la página del evento (`next`).
- **Rendimiento:** las huellas de todas las fotos se cargan una vez por proceso cada 10 minutos y las candidatas de cada evento se guardan 10 minutos en caché; la clave cambia con las fotos del evento y sus descartes.
- **Quién lo ve:** cualquiera que pueda proponer eventos (todos los roles).
