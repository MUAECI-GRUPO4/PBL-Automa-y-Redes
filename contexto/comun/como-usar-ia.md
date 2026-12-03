# Cómo trabajar con la IA en estos repos (común)

Vale para cualquier asistente (Claude Code, Antigravity, Gemini, Codex, Cursor…). `AGENTS.md` de la raíz es la entrada; `CLAUDE.md` y `GEMINI.md` solo lo importan.

## Al empezar
1. Leer `AGENTS.md` y `contexto/comun/equipo-y-normas.md`.
2. Leer solo lo que el índice de `AGENTS.md` indique para la tarea (arquitectura, trampas, estado). No cargar todo el repo.
3. Crear la rama `pbl1/<ID>-tema` o `pbl2/<ID>-tema` desde `main`.

## Al terminar: cada IA actualiza el contexto por su cuenta
No hace falta que nadie lo pida. Antes de dar la tarea por cerrada, la IA hace el **cierre** (`contexto/comun/cierre.md`, o `/cierre` en Claude Code): escribe lo aprendido en los ficheros de `contexto/` y lo incluye en el mismo commit y PR que el código.

## Qué no guardar
Claves, contraseñas, `.env`, certificados, DNI, correos, rutas personales, ni texto de enunciados con derechos. Lo que ya está en código o en Git no se repite: se enlaza.

## Formato y tamaño
Un hecho por apartado, ≈2 KB por fichero; si crece, partirlo. Enlazar a `docs/contratos.md` y al código en vez de copiarlos: **el contrato manda**; si el contexto lo contradice, se corrige el contexto y se avisa.

## Núcleo común
`contexto/comun/` es idéntico en los dos repos y cualquier IA puede ampliarlo cuando lo aprendido vale para ambos (normas, estilo, glosario). Se edita en el repo donde se trabaja, y luego se ejecuta `tools/sync-contexto.sh <ruta del otro clon>` para copiarlo al otro; se hace commit en cada repo. Antes de editar, `git pull` en el otro clon: la copia se sobrescribe entera. Una GitHub Action avisa si divergen.

## Límites de la IA
Preguntar antes de: tocar código de otro compañero (cada app de la estación es suya), cambiar un contrato, subir a `main` o abrir un PR, borrar algo, o publicar material de la universidad. No inventar datos que no estén en el repo.
