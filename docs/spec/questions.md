# Preguntas

Durante la catalogación surgen dudas («¿quién es la cara 3?», «¿es del 92 o del 93?»). Las **preguntas** sirven para resolverlas entre la familia. No es un chat: cada pregunta va ligada a **una foto** y tiene un **tema**, respuestas en hilo y un estado.

- **Modelo:**
  - `Question`: foto, cara (opcional), tema (`face`, `event`, `date`, `location` o `general`), texto (hasta 1000 caracteres), autor, destinatarios (ninguno = para todos), estado (`open` / `resolved`), resuelta_por y resuelta_en, creada_en y actualizada_en;
  - `Answer`: pregunta, autor, texto y fecha.
- **Preguntar** desde la vista de foto, en el panel **«Preguntas»**, que está plegado salvo que haya preguntas abiertas:
  - se elige el tema («Cara 1 (Tito Paco)», Evento, Fecha, Ubicación o General) y se escribe la pregunta;
  - «¿A quién?»: por defecto **para todos**, o se eligen usuarios concretos; todos pueden leerla y contestar igualmente;
  - en el panel de cada cara, **«Preguntar sobre esta cara»** abre el formulario con esa cara ya elegida.
- **Responder y cerrar:**
  - cualquiera responde y las respuestas se ven en hilo bajo la pregunta;
  - **el autor o un administrador** la marca **«Resuelta»** o la reabre;
  - responder a una resuelta la **reabre**, porque hay algo nuevo.
  - Todo queda en la auditoría (`question.create`, `question.answer`, `question.resolve`, `question.reopen`).
- **Bandeja «Preguntas»** (`/questions/`, desde el menú del avatar con un contador):
  - pestañas **Para mí** (abiertas dirigidas a mí, y las de «para todos» que no he hecho ni contestado), **Mías** y **Todas**, con un filtro Abiertas o Resueltas;
  - cada fila muestra la cara o la foto, el tema, el texto, el autor, la antigüedad, las respuestas y los destinatarios, y abre la foto con el panel desplegado;
  - una columna en móvil y dos en escritorio.
- **Aviso en la app:** si hay alguna «para mí», el avatar lleva un punto y en Inicio aparece la tarjeta «N preguntas para ti».
- **Galería:**
  - las fotos con preguntas abiertas llevan un icono `help` arriba a la izquierda (el estado va a la derecha);
  - en la hoja «Estado», **«Con preguntas abiertas»** (`?status=questions`) las filtra.
- **[Avisos push](notifications.md):** preferencia «Preguntas y respuestas». Va en el resumen agrupado: «N preguntas nuevas para ti sobre las fotos», que abre la bandeja, y «N respuestas nuevas a tus preguntas», que abre «Mías».
- **Implementación:** la lógica está en `catalog/services/questions.py` y las vistas en `catalog/question_views.py`. Sin dependencias nuevas.
