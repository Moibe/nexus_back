-- 0032 · Documento sin tipo: campos DETECTADOS, «Aceptar como genérico» y «Separar por páginas» (HU 4 de HITL, NEX-621, entrega 3; Moibe,
-- 2026-12-14: «si, adelante»).
--
-- La historia pide:
--
--   «Dado un documento cuyo tipo no está configurado, cuando abro el panel, entonces veo los campos que el sistema detectó y tres opciones: aceptar lo
--    detectado como genérico, configurar el tipo y continuar, o descartar.»
--   «Dado que acepto como genérico, cuando confirmo, entonces el documento queda Revisado y marcado como “Genérico”, y sus valores se usan tal como el
--    sistema los sugirió, sin poder editarse.»
--   «Dado un archivo que contiene más de un documento […] puedo indicar las páginas de cada documento para que se procesen por separado.»
--
-- `genericExtractions`: cada vez que alguien pide «Detectar campos» sobre un documento sin tipo, lo que Gemini leyó (`fieldsJson`, una lista
-- `[{"nombre", "valor", "pagina"}]`), con qué modelo, quién y cuándo. Nada se detecta solo: cuesta, y solo pasa con el botón. «Aceptar como genérico»
-- pone `acceptedAt`/`acceptedBy` en la ÚLTIMA detección: desde ahí el documento está «Revisado · Genérico» y esos valores no se editan. Si el documento
-- recibe un tipo después (se reclasifica, se elige uno), lo genérico deja de aplicar: vale solo mientras no tenga tipo.
--
-- `caseDocumentDiscards` admite un cuarto motivo, `separado`: el archivo se partió por páginas en varios documentos nuevos, que entran al expediente;
-- el original sale de él a favor del primero de ellos (los demás los dice la bitácora).

IF OBJECT_ID('nexus.caseDocumentDiscards', 'U') IS NULL
    THROW 51032, 'Falta nexus.caseDocumentDiscards: la crea la migración 0030.', 1;
GO

CREATE TABLE [nexus].[genericExtractions] (
    [genericId] bigint IDENTITY(1,1) NOT NULL,
    [documentId] bigint NOT NULL,
    [fieldsJson] nvarchar(max) NOT NULL,
    [model] varchar(80) NOT NULL,
    [detectedAt] datetime2(7) NOT NULL CONSTRAINT [DF_genericExtractions_detectedAt] DEFAULT (sysutcdatetime()),
    [detectedBy] varchar(254) NOT NULL,
    [acceptedAt] datetime2(7) NULL,
    [acceptedBy] varchar(254) NULL,
    CONSTRAINT [PK_genericExtractions] PRIMARY KEY CLUSTERED ([genericId]),
    CONSTRAINT [FK_genericExtractions_document] FOREIGN KEY ([documentId]) REFERENCES [nexus].[documents] ([documentId]) ON DELETE CASCADE,
    CONSTRAINT [CK_genericExtractions_fields] CHECK (ISJSON([fieldsJson]) = 1),
    CONSTRAINT [CK_genericExtractions_accepted] CHECK (([acceptedAt] IS NULL AND [acceptedBy] IS NULL) OR ([acceptedAt] IS NOT NULL AND [acceptedBy] IS NOT NULL))
);
GO

CREATE NONCLUSTERED INDEX [IX_genericExtractions_document] ON [nexus].[genericExtractions] ([documentId], [genericId]);
GO

ALTER TABLE [nexus].[caseDocumentDiscards] DROP CONSTRAINT [CK_caseDocumentDiscards_kind];
GO

ALTER TABLE [nexus].[caseDocumentDiscards] ADD CONSTRAINT [CK_caseDocumentDiscards_kind]
    CHECK ([discardKind] COLLATE Latin1_General_BIN2 IN ('manual', 'otro_elegido', 'reemplazado', 'separado'));
GO
