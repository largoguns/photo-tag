# Calidad y criterios de aceptación

- Tests unitarios del recorte con escaneos sintéticos generados en los tests (rectángulos de colores girados sobre fondo blanco): detectar el número correcto de fotos y su ángulo con tolerancia de ±2°.
- Tests de las reglas de votación: aceptación, rechazo, propuestas concurrentes, reapertura y decisión de administrador.
- Tests de relaciones ([árbol genealógico](family-tree.md)): forma canónica y reciprocidad de etiquetas, votación (aceptar, rechazar, sustituir, quitar y decisión de administrador), cada validación, deducciones, fusión de personas, limpieza de provisionales y disposición del árbol sin solapes (varias parejas, exparejas y medio hermanos).
- Tests de gestión de usuarios: cambio obligatorio de contraseña, restablecimiento, desactivación y protección del último superadmin.
- Test de exportación que verifique con `exiftool` que el XMP generado contiene las regiones MWG con coordenadas normalizadas correctas.
- `ruff` para estilo y linting.
- Criterios de aceptación de extremo a extremo:
  1. Dejar un escaneo con 4 fotos en `inbox` produce 4 fotos visibles en la web en menos de 2 minutos.
  2. Dos usuarios votando a favor del mismo nombre para una cara la dejan aceptada.
  3. Una foto catalogada y exportada aparece en Immich con las personas etiquetadas tras reescanear la biblioteca externa.
  4. Un usuario no autenticado no puede acceder a ninguna página ni imagen.
  5. Un usuario nuevo no puede usar la aplicación hasta cambiar la contraseña genérica.
  6. Todas las pantallas se pueden usar sin scroll horizontal a 360 px de ancho y aprovechan el espacio a 1440 px; seleccionar, votar y dibujar caras funciona con el dedo en móvil.
