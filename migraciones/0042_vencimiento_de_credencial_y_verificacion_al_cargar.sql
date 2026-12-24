-- 0042 · La fecha de vencimiento de la credencial de un conector (NEX-679) y el documento que verifica una ejecución (NEX-678).
-- Moibe, 2026-12-24: «Quiero que ahora hagas las historias B, C y D».
--
-- Historia C (NEX-679): «Como administrador, quiero que las credenciales se renueven o avisen antes de vencer, para que los procesos no fallen sin
-- aviso». Un token de OAuth2 ya se renueva solo (0036). Lo que faltaba es la credencial FIJA (una llave, un token, un usuario y su contraseña), que no
-- se puede renovar: quien administra anota hasta qué día sirve y Biblioratum le avisa desde tres días antes; pasada la fecha, un proceso que use el
-- conector termina en «Faltan datos» con «Credencial vencida» y a la API ya no se le llama.
--
--   connectors.authExpiresOn        hasta qué día sirve la credencial, ese día incluido (es un día del calendario de México, sin hora). NULL = no se
--                                   anotó, que es como quedan todos los conectores de antes: nada cambia para ellos. Sin autenticación no hay fecha.
--
-- Historia B (NEX-678): «Como analista, quiero recibir un veredicto al cargar un documento, para no ejecutar pasos por separado». Un tipo documental
-- puede decir qué proceso se corre solo cuando un documento suyo termina de extraerse al subirlo a un expediente (va en los datos del tipo, no en
-- una columna). Esa corrida es una ejecución como las demás, y aquí se anota sobre qué documento fue:
--
--   processRuns.verifiedDocumentId  el documento que se verificó (su id público, `documento-…`), en las ejecuciones que nacen de cargar un documento o
--                                   de pedir su verificación. NULL en todas las demás, y en las de antes. Va como texto y SIN llave foránea, igual que
--                                   el expediente y el proceso de la misma tabla: el historial es una foto y no depende de lo que pase después.
--
-- Nada de lo guardado cambia. No toca el esquema [consulta].

IF COL_LENGTH('nexus.connectors', 'authTokenUrl') IS NULL
    THROW 51042, 'Faltan las columnas de OAuth2 de nexus.connectors: las crea la migración 0036.', 1;
GO
IF COL_LENGTH('nexus.processRuns', 'decisionRequired') IS NULL
    THROW 51042, 'Falta processRuns.decisionRequired: la crea la migración 0034.', 1;
GO

ALTER TABLE [nexus].[connectors] ADD [authExpiresOn] date NULL;
GO
ALTER TABLE [nexus].[connectors] ADD
    CONSTRAINT [CK_connectors_authExpiresOn] CHECK ([authExpiresOn] IS NULL OR [authType] <> 'none');
GO

ALTER TABLE [nexus].[processRuns] ADD [verifiedDocumentId] varchar(63) NULL;
GO
ALTER TABLE [nexus].[processRuns] ADD
    CONSTRAINT [CK_processRuns_verifiedDocumentId] CHECK ([verifiedDocumentId] IS NULL OR [verifiedDocumentId] LIKE 'documento-%');
GO
-- El expediente pregunta por la verificación más reciente de cada uno de sus documentos.
CREATE NONCLUSTERED INDEX [IX_processRuns_verifiedDocument] ON [nexus].[processRuns] ([tenant], [verifiedDocumentId], [processRunId]);
GO
