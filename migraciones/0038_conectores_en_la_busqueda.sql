-- 0038 · Los conectores en la Búsqueda (NEX-659; Moibe, 2026-12-16: «respecto a la 659 si, hazla también con tus propuestas»).
--
-- La historia: «Como analista, quiero que la Búsqueda pueda contestar con lo que trae un conector, para preguntar cosas como «¿qué contribuyentes de este
-- expediente no están al corriente?»». Quien administra elige qué operaciones de qué conectores puede usar; la respuesta dice cuál usó y con qué
-- parámetros, y cuándo se llegó a un tope.
--
--   connectors.searchOperationsJson   las operaciones que puede usar la Búsqueda y los datos que trae cada una según la especificación:
--                                     `[{id, datos: [{campo, tipo, descripcion, valores}]}]`. NULL = ninguna, y así quedan todos los de antes.
--   connectors.learnedFieldsJson      los datos que trajo cada operación la última vez que se probó y contestó bien, porque muchas especificaciones no
--                                     los declaran: `{operacion: [{campo, tipo}]}`. SOLO nombres y tipos, nunca lo que contestó la API.
--   searchQuestions.connectorJson     si la respuesta usó un conector, qué se consultó: `{plan, llamadas: [{parametros, ok, estatus}], combinaciones,
--                                     tope}`. Lo que contestó la API NO se guarda (propuesta que Moibe aceptó), como tampoco los renglones de una respuesta.
--   searchExamples.connectorJson      el plan (`{plan}`), para que el ejemplo aprobado se pueda repetir.
--
-- Nada de lo guardado cambia. No toca el esquema [consulta]: la búsqueda no lee estas columnas con su usuario de solo lectura.

IF COL_LENGTH('nexus.connectors', 'authTokenUrl') IS NULL
    THROW 51038, 'Faltan las columnas de OAuth2 de nexus.connectors: las crea la migración 0036.', 1;
GO
IF OBJECT_ID('nexus.searchExamples', 'U') IS NULL
    THROW 51038, 'Falta nexus.searchExamples: la crea la migración 0018.', 1;
GO

ALTER TABLE [nexus].[connectors] ADD
    [searchOperationsJson] nvarchar(MAX) NULL,
    [learnedFieldsJson] nvarchar(MAX) NULL;
GO
ALTER TABLE [nexus].[connectors] ADD
    CONSTRAINT [CK_connectors_searchOperations] CHECK ([searchOperationsJson] IS NULL OR isjson([searchOperationsJson]) = (1)),
    CONSTRAINT [CK_connectors_learnedFields] CHECK ([learnedFieldsJson] IS NULL OR isjson([learnedFieldsJson]) = (1));
GO

ALTER TABLE [nexus].[searchQuestions] ADD [connectorJson] nvarchar(MAX) NULL;
GO
-- Solo una respuesta que salió bien usó un conector.
ALTER TABLE [nexus].[searchQuestions] ADD
    CONSTRAINT [CK_searchQuestions_connector] CHECK ([connectorJson] IS NULL OR ([outcome] = 'ok' AND isjson([connectorJson]) = (1)));
GO

ALTER TABLE [nexus].[searchExamples] ADD [connectorJson] nvarchar(MAX) NULL;
GO
ALTER TABLE [nexus].[searchExamples] ADD
    CONSTRAINT [CK_searchExamples_connector] CHECK ([connectorJson] IS NULL OR isjson([connectorJson]) = (1));
GO
