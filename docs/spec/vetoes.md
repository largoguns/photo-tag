# Vetar personas

> Especificación de funcionalidad. Complementa al resto de la especificación ([índice](README.md)).

## Objetivo

Que un miembro de la familia pueda dejar de ver a una persona (por ejemplo, una expareja) sin borrarla del archivo familiar. El veto es **personal**: solo afecta a quien veta; el resto de usuarios la sigue viendo igual y la exportación no cambia.

## Vetar y quitar el veto

- **Vetar**: en la ficha de la persona, menú ⋮ → «Vetar», con una confirmación que explica sus efectos. Después se vuelve a Personas.
- No se puede vetar a la persona con la que uno se ha identificado («Soy yo»).
- **Quitar el veto**: en Mi perfil, sección «Personas vetadas», con la lista de personas vetadas (solo el nombre) y «Quitar veto» en cada una. Es el único sitio donde quien veta ve su nombre.
- **Auditoría**: vetar (`person.veto`) y quitar el veto (`person.unveto`) quedan registrados con quién y a quién. Los administradores lo ven en el inicio de Administración y el superadmin en la auditoría completa. La persona vetada no recibe ningún aviso.
- Al **fusionar** una persona vetada con otra, el veto pasa a la persona que queda.

## Efectos para quien veta

**Caras difuminadas.** En toda imagen que se le sirve, sus caras salen difuminadas:
- miniaturas, foto ampliada y original;
- recorte de cara;
- descarga y ZIP;
- imágenes del quiz.

Se difuminan las caras aceptadas como esa persona y las que tienen una propuesta de identidad abierta con su nombre. El recuadro se amplía un 35 % (pelo incluido) y se difumina con fuerza y borde suave en elipse.

El difuminado se hace en el servidor, en memoria, al servir la imagen. Así no se puede quitar desde el navegador ni al descargar, y no ocupa disco (el volumen de fotos es de solo lectura para `web`).

Las URL de imágenes llevan una marca que cambia con cada veto (`?v=<versión de imagen>-k<versión de vetos>`). Así el navegador no reutiliza una imagen guardada antes del veto.

**Desaparece de toda la app:**
- **Árbol**: ella y sus relaciones no se dibujan, y no se deduce nada a través de ella. Los hijos en común cuelgan solo del otro progenitor. Tampoco sale en el selector de persona central.
- **Personas**: lista, búsqueda, mascotas y su ficha, que da «no encontrada». Tampoco en las relaciones de otras fichas, en el autocompletado de nombres ni en el filtro de personas de la galería.
- **Página de la foto**: sus caras no tienen recuadro, nombre, panel ni propuestas. No sale en «Quién sale» ni en las sugerencias «¿Es…?».
- **Inicio y avisos**: las propuestas pendientes que la nombran no se le piden ni cuentan para los avisos.
- **Preguntas** sobre sus caras.
- **Quiz**: sus caras, apodos, emojis y los parentescos que pasan por ella. La disponibilidad de cada quiz se cuenta sin ella.
- **Ranking**: si la persona vetada es usuaria de la app, su fila no se muestra.
- **Vídeos**: los suyos (de persona, combinados y «Todas sus fotos») no salen en «Vídeos», «Vídeos nuevos» ni en las páginas de temática, y su detalle da «no encontrado».

## Límites

- Solo se difuminan las caras **identificadas o propuestas** como esa persona. Si sale en una foto sin etiquetar, se ve.
- Los vídeos de eventos o temáticas se generan una vez para todos. Puede salir en ellos de fondo.
- No cambian:
  - la exportación al NAS;
  - las pantallas de administración (fusionar, revisión, recorte del escaneo);
  - los textos de autoría con su nombre de usuario.
- Escribir datos no se filtra: si quien veta escribe su nombre exacto al etiquetar una cara, se la reconoce, y las validaciones del árbol la tienen en cuenta.

## Modelo

`PersonVeto(user, person, created_at)`, único por pareja. `User.veto_version` sube con cada veto o retirada: si es 0, no se consulta nada, y además va en la marca de las URL de imágenes. La lógica está en `catalog/services/vetoes.py`.
