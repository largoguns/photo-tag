@AGENTS.md

## Claude Code

### Plan o implementación directa
- **Si te paso un `.md`** (change request o spec): ya está refinado. Impleméntalo directamente, sin modo plan, sin resumir el documento y sin pedir confirmación.
  - Si algo del documento no cuadra con el código (un fichero, una función o una línea que no existe), adáptalo a lo que haya y anótalo en una línea en el resumen final.
  - Pregunta solo si te impide seguir.
- **Si te pido algo sin `.md`**: entra en modo plan y espera mi aprobación antes de tocar código.
  - Plan de 15 líneas como máximo: ficheros a tocar, enfoque y tests. Sin código.
  - Excepción: preguntas o cambios triviales (una errata, un texto, un comando) se hacen o responden directamente.

### Cómo responder
- Sin preámbulos ni repetir la petición. No narres lo que vas a hacer; hazlo.
- No pegues en el chat código que ya está en un fichero ni diffs: cita `fichero:línea`.
- Resumen final de 5 líneas como máximo: qué cambió (ficheros), qué tests pasaron, lo que no cuadraba con el `.md` (si hubo algo) y los commits propuestos.

### Leer poco
- Antes de abrir un fichero, localiza con `grep -n` / `rg` y lee solo el rango que necesitas (offset/limit). No releas un fichero que acabas de editar.
- De `docs/spec/` lee solo el índice y el fichero de la tarea, nunca la carpeta entera.
- Para búsquedas amplias por el repo usa un subagente Explore y quédate con su conclusión.

### Salidas cortas
- Tests: `pytest -x <ficheros>` mientras desarrollas; la suite sin argumentos solo al final. Si falla, muestra solo el fallo.
- `ruff check . -q && ruff format --check . -q`.
- Comandos con salida larga (logs, `makemigrations`, `collectstatic`, docker): limítala con `| tail -n 30`.
- `ui_check.mjs`: solo las pantallas tocadas, en 390 y 1440. Abre las capturas solo si el script avisa de un fallo o si el cambio es visual y necesitas comprobarlo; cada imagen cuesta tokens.

### Commit, push y deploy
- **Si al pedirte la tarea te digo explícitamente que hagas commit y push** (o «commit, push y deploy»): al terminar, y solo si pasan los tests que tocan y `ruff`, haz los commits propuestos, `git push` y `scripts/agents/deploy.sh`. Sin preguntar.
- **Si no te lo digo:** al terminar, propón los comandos git como siempre y pregúntame en una línea: «¿Hago yo el commit, push y deploy?». Actúa solo si respondo que sí; si digo que no, no hagas nada más.
- Antes de hacer commit:
  - `git status` para comprobar que solo van los ficheros de la tarea; nada sin seguimiento que no sea de la tarea;
  - nunca `.env*` ni `.claude/settings.local.json`.
- Si `git push` falla porque el remoto va por delante: `git pull --rebase` y otra vez `push`. **Nunca `--force`.** Si el rebase da conflictos, para y avísame.
- Si el deploy falla, dime el código o el error en una línea y no reintentes más de una vez.
- Commits sin `Co-Authored-By`, `Claude-Session` ni ninguna línea de atribución (ver `AGENTS.md`).
- Resumen final: los commits hechos (hash corto + mensaje) y «Deploy solicitado» o el error.
