# Quiz familiar

Un juego para repasar el álbum: **10 preguntas con 4 opciones** (en «Emojis», un emparejamiento por foto) construidas solo con datos aceptados. Se entra desde una tarjeta en Inicio y desde el Ranking (`/ranking/quiz/`); no ocupa sitio en la barra de navegación. La página del quiz ordena las tarjetas por afinidad: ¿Quién es?, ¿Quién se esconde?, Apodos, Anécdotas, Emojis, Fechas, Edades, ¿Dónde es? y Parentescos.

| Tipo | Pregunta | Opciones incorrectas |
|---|---|---|
| **¿Quién es?** | Una cara recortada (su URL solo lleva el id de la cara) | Personas con cara, sobre todo de la misma época (año medio de sus fotos fechadas) |
| **Apodos** | «¿De quién es el apodo «Pico pata»?» (solo apodos de una única persona) | Otras personas, con su avatar |
| **Anécdotas** ([anécdotas](anecdotes.md)), solo con `ANECDOTE_GAME=true` (en modo historia el tipo no se ofrece) | El texto de una anécdota con los nombres de sus protagonistas ocultos, con su pregunta del juego arriba como titular si la tiene ([dictado y pregunta](anecdote-voice-and-question.md)): «¿De quién es esta anécdota?» o, con varios protagonistas, «¿Quiénes son? Elige N» (casillas; acierto solo si coinciden todas). Se activa con 10 anécdotas jugables para ese usuario (`QUIZ_ANECDOTES_MIN`) | 3 con un protagonista; con dos o tres, hasta completar 6 opciones; a partir de cuatro, 4 incorrectas; primero familiares cercanos y de la misma época |
| **Fechas** | Una foto con fecha: «¿De qué año es?» o, si la fecha es por década, «¿De qué década?» | Años cercanos (±8) o décadas vecinas, nunca futuros |
| **Parentescos** | «¿Qué es A de B?», con las dos caras; parentescos explícitos o deducidos de la familia ([árbol genealógico](family-tree.md)) | Otros parentescos familiares |
| **¿Dónde es?** | Una foto con ubicación aceptada (las fusionadas cuentan como la superviviente): «¿Dónde se hizo esta foto?». Las 10 fotos se reparten entre ubicaciones y solo se repite una cuando no hay bastantes | Siempre la más parecida (la de la misma localidad y, si no, la más cercana en el mapa) y otras dos sorteadas entre las siguientes |
| **Edades** ([fechas de vida](life-dates.md)) | Una foto fechada por año o mejor: «¿Cuántos años tenía Carmen en esta foto?» (persona con nacimiento de precisión año o mejor) | Rangos de 5 años vecinos («25–29 años») |
| **¿Quién se esconde?** (contrarreloj) | La foto entera, pixelada, con un marco en una cara: «¿Quién se esconde aquí?» | Como en «¿Quién es?», sin las personas que salen en la misma foto |
| **Emojis** (contrarreloj) | La foto entera, pixelada, con cada cara tapada por un emoji: el de un apodo de esa persona (si tiene varios, uno al azar) o 🙂 si no tiene o no está identificada. Las caras con emoji propio llevan un número (6 como mucho) y hay que decir quién es cada una | Los nombres que se ofrecen son los de las personas preguntadas y al menos 2 señuelos, primero personas con emoji, hasta un mínimo de 4 |

- **Cuándo se activa un tipo:** cuando hay datos para 10 preguntas distintas (10 personas identificadas, 10 apodos, 10 fotos con fecha, 10 parentescos, 10 fotos con ubicación y al menos 4 ubicaciones, o 10 fotos con una cara de alguien cuyo apodo tiene emoji). Mientras tanto, la tarjeta dice lo que falta («Faltan apodos: hay 4 de 10»).
- **Opciones sin ambigüedades:** las opciones son distintas; dos personas con el mismo nombre visible (o dos ubicaciones con el mismo nombre) nunca aparecen a la vez.
- **Fotos sin pistas:** las fotos de las preguntas se sirven con una vista propia del intento (`/ranking/quiz/<intento>/image/<pregunta>/<nivel>/`), solo para su dueño y solo para la pregunta actual o las ya contestadas. El id de la foto nunca llega al navegador (llevaría a su ficha y a la respuesta).
- **Contrarreloj** (¿Quién se esconde? y Emojis):
  - la foto empieza muy pixelada y se aclara un nivel cada 4 s (5 niveles, de unos 6 a 64 bloques a lo ancho); a los 20 s se ve nítida. No hay límite para responder;
  - el pixelado lo hace el servidor (Pillow) y la vista de la imagen rechaza (403) un nivel cuyo momento no ha llegado, así que la foto nítida no llega antes de tiempo;
  - el tiempo se mide en el servidor desde que la pregunta se muestra por primera vez (recargar no lo reinicia);
  - un acierto vale **3 puntos antes de 8 s, 2 antes de 16 s y 1 después**. La tarjeta lo indica («Si aciertas ahora: +3 puntos») y, al responder, muestra los puntos y el tiempo («+3 puntos · 5,2 s»);
  - en Emojis, tocar un emoji numerado de la foto abre su selector de nombres (un `<select>` nativo, que en el móvil se abre como selector del sistema). «Comprobar» envía todos los emparejamientos. La pregunta es un acierto solo si todos están bien, y al responder cada cara se marca en verde o en rojo con el nombre bueno. En escritorio la foto va a la izquierda y los emparejamientos a la derecha.
- **Flujo:**
  - al empezar se crea un `QuizAttempt` con las preguntas y la respuesta de cada una, que no llega al navegador hasta contestarla;
  - el intento guarda, por pregunta, cuándo se mostró y cuánto se tardó en responder (`timings`), y los puntos ganados (`points`);
  - cada respuesta se comprueba en el servidor y muestra la buena en verde y, si fallaste, la tuya en rojo;
  - al final aparecen los aciertos, los puntos y los logros nuevos, con «Otra vez».
  - Cada intento es solo de su dueño y no se puede volver a contestar una vez terminado.
- **Puntos** ([gamificación](gamification.md)): 1 por acierto (3, 2 o 1 en los de contrarreloj) y +10 por un pleno, solo para colaboradores. Cada día puntúan los **3 primeros quizzes de cada tipo**; se decide al empezar, así que abandonar uno no da otra oportunidad. Después se puede seguir jugando sin puntos, y la pantalla lo avisa. `rebuild_scores` conserva los puntos del quiz.
- **Logros:** Pleno (un 10/10), Memoria de elefante (10 plenos) y, por tipo, Fisonomista, Experto en apodos, Viajero en el tiempo, Raíces, Explorador, Ojo de lince, Emojiólogo y Confidente (3 plenos de ¿Quién es?, Apodos, Fechas, Parentescos, ¿Dónde es?, ¿Quién se esconde?, Emojis y Anécdotas).
- **Implementación:** la lógica está en `gamification/services/quiz.py` (disponibilidad, generación, respuesta y puntos) y reutiliza `scoring.award`, `achievements` y `kinship`. El pixelado está en `gamification/services/pixelate.py`. Sin dependencias nuevas.
