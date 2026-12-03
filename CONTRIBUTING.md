# Cómo contribuir

Normas de Git del grupo (commits de control, fechas y contenido en el documento *Seguimiento y control de versiones PBL Redes*).

- **Ramas.** `main` solo recibe fusiones por pull request. Una rama por tarea: `pbl2/2.3-udp`, `pbl2/2.6-mqtt`...
- **Mensajes.** `tipo(ID): descripción`, con `feat`, `fix`, `docs`, `test` o `chore`; el ID es la tarea del reparto. Ejemplo: `feat(2.3): conector UDP con simulador de PLC`. Plantilla activable con `git config commit.template .gitmessage`.
- **Ritmo.** Un commit por persona y semana como mínimo, y un commit de control cada lunes y jueves a las 20:00.
- **Revisión.** Cada pull request lo revisan los otros tres compañeros: todos deben entender todo el código. Cada revisor deja una frase con lo que entiende que hace y una duda. Se fusiona cuando el revisor principal aprueba y los otros dos lo han leído y comentado.
- **Etiquetas.** `h1`, `h2`, `h3` tras cada seguimiento y `v1.0` en la entrega.
- **Nunca en el repositorio:** claves privadas, contraseñas ni `.env`. La configuración real va en ficheros ignorados; solo se versiona el ejemplo.
- **Contexto para IA y personas.** `AGENTS.md` y `contexto/` guardan lo que todos (y sus asistentes) deben saber: normas, arquitectura, decisiones, trampas y estado. Al acabar algo duradero, actualízalo en el mismo PR (`contexto/comun/como-usar-ia.md`).
