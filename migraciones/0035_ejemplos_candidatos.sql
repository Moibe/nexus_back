-- 0035 · Aprender de las correcciones (HU 8 de HITL, NEX-625; Moibe, 2026-12-16: «podemos hacer la de HITL que nos falta?»).
--
-- La historia pide (y conserva el texto de HU-074, NEX-504):
--
--   «Dado un valor corregido en una revisión, cuando se guarda, entonces el documento puede registrarse como ejemplo candidato.»
--   «Dado un documento reclasificado, cuando se guarda, entonces puede registrarse como ejemplo candidato del tipo elegido.»
--   «Dado un valor solo confirmado sin cambios, cuando se guarda, entonces no se registra como corrección.»
--   HU-074: el candidato conserva los valores corregidos o confirmados y de dónde salió (documento, quién, cuándo); queda INACTIVO (no cambia nada de
--   la extracción) hasta que quien administra lo activa con el mismo mecanismo de los demás ejemplos; y no se puede registrar un documento sin tipo
--   reconocido, procesado como genérico o con campos todavía por revisar.
--
-- `exampleCandidates`: UN renglón por documento que una persona registró como ejemplo candidato de su tipo documental. Es una FOTO de ese momento:
-- el archivo (su objeto en el almacén, por sha256), la revisión del tipo y `labelsJson` con cada campo vigente —su valor validado, lo que la
-- extracción había leído y si se CORRIGIÓ, se CONFIRMÓ («Está bien») o nadie lo tocó—. `correctedCount` cuenta solo las correcciones: un valor
-- confirmado sin cambios no es una corrección (`confirmedCount`). `reclassified`: una persona le cambió el tipo que había dicho el clasificador
-- (`reclassifiedFrom`: cuál decía; null si no reconocía ninguno).
--
-- `statusCode`: `candidato` (espera a quien administra), `activado` (ya es un documento de ejemplo del tipo: `exampleId`, con estas etiquetas en
-- `exampleLabels`) o `descartado`. Mientras está en `candidato` nada lo lee: ni la medición ni la extracción. Un documento tiene a lo más UN
-- candidato vivo por tipo; descartado, se puede volver a registrar.

IF OBJECT_ID('nexus.exampleLabels', 'U') IS NULL
    THROW 51035, 'Falta nexus.exampleLabels: la crea la migración 0016.', 1;
GO

CREATE TABLE [nexus].[exampleCandidates] (
    [candidateId] bigint IDENTITY(1, 1) NOT NULL,
    [publicId] varchar(63) NOT NULL,
    [tenant] varchar(63) NOT NULL,
    [documentTypeId] bigint NOT NULL,
    [documentId] bigint NOT NULL,
    [extractionPublicId] varchar(63) NULL,
    [sha256] char(64) NOT NULL,
    [relativePath] nvarchar(400) NOT NULL,
    [mime] varchar(100) NOT NULL,
    [originalName] nvarchar(400) NOT NULL,
    [sizeBytes] bigint NOT NULL,
    [documentTypeRevision] int NOT NULL,
    [labelsJson] nvarchar(MAX) NOT NULL,
    [correctedCount] int NOT NULL,
    [confirmedCount] int NOT NULL,
    [reclassified] bit NOT NULL CONSTRAINT [DF_exampleCandidates_reclassified] DEFAULT (0),
    [reclassifiedFrom] nvarchar(200) NULL,
    [statusCode] varchar(10) NOT NULL CONSTRAINT [DF_exampleCandidates_statusCode] DEFAULT ('candidato'),
    [exampleId] varchar(100) NULL,
    [createdAt] datetime2(3) NOT NULL CONSTRAINT [DF_exampleCandidates_createdAt] DEFAULT (sysutcdatetime()),
    [createdBy] varchar(254) NOT NULL,
    [resolvedAt] datetime2(3) NULL,
    [resolvedBy] varchar(254) NULL,
    CONSTRAINT [PK_exampleCandidates] PRIMARY KEY CLUSTERED ([candidateId]),
    CONSTRAINT [UQ_exampleCandidates_publicId] UNIQUE NONCLUSTERED ([publicId]),
    CONSTRAINT [FK_exampleCandidates_documentType] FOREIGN KEY ([documentTypeId]) REFERENCES [nexus].[documentTypes] ([documentTypeId]) ON DELETE CASCADE,
    CONSTRAINT [FK_exampleCandidates_document] FOREIGN KEY ([documentId]) REFERENCES [nexus].[documents] ([documentId]) ON DELETE CASCADE,
    CONSTRAINT [CK_exampleCandidates_publicId] CHECK ([publicId] LIKE 'candidato-%' AND [publicId] COLLATE Latin1_General_BIN2 = lower([publicId]) AND len([publicId]) = (42)),
    CONSTRAINT [CK_exampleCandidates_tenant] CHECK (len(ltrim(rtrim([tenant]))) > (0) AND [tenant] COLLATE Latin1_General_BIN2 = lower([tenant]) AND NOT [tenant] LIKE '% %'),
    CONSTRAINT [CK_exampleCandidates_sha256] CHECK ([sha256] COLLATE Latin1_General_BIN2 = lower([sha256]) AND NOT [sha256] LIKE '%[^0-9a-f]%'),
    CONSTRAINT [CK_exampleCandidates_revision] CHECK ([documentTypeRevision] >= (1)),
    CONSTRAINT [CK_exampleCandidates_labelsJson] CHECK (isjson([labelsJson]) = (1)),
    CONSTRAINT [CK_exampleCandidates_counts] CHECK ([correctedCount] >= (0) AND [confirmedCount] >= (0) AND [sizeBytes] >= (0)),
    CONSTRAINT [CK_exampleCandidates_statusCode] CHECK ([statusCode] COLLATE Latin1_General_BIN2 IN ('candidato', 'activado', 'descartado')),
    -- Un candidato espera sin resolver; activado o descartado dice quién y cuándo, y solo el activado apunta a su documento de ejemplo.
    CONSTRAINT [CK_exampleCandidates_resolved] CHECK (
        ([statusCode] = 'candidato' AND [resolvedAt] IS NULL AND [resolvedBy] IS NULL AND [exampleId] IS NULL)
        OR ([statusCode] = 'activado' AND [resolvedAt] IS NOT NULL AND [resolvedBy] IS NOT NULL AND [exampleId] IS NOT NULL)
        OR ([statusCode] = 'descartado' AND [resolvedAt] IS NOT NULL AND [resolvedBy] IS NOT NULL AND [exampleId] IS NULL)
    ),
    CONSTRAINT [CK_exampleCandidates_createdBy] CHECK (len(ltrim(rtrim([createdBy]))) > (0))
);
GO

-- A lo más un candidato vivo (esperando o ya activado) por documento y tipo.
CREATE UNIQUE NONCLUSTERED INDEX [UX_exampleCandidates_vivo] ON [nexus].[exampleCandidates] ([documentTypeId], [documentId])
    WHERE [statusCode] IN ('candidato', 'activado');
GO

CREATE NONCLUSTERED INDEX [IX_exampleCandidates_tipo] ON [nexus].[exampleCandidates] ([tenant], [documentTypeId], [statusCode], [candidateId]);
GO

CREATE NONCLUSTERED INDEX [IX_exampleCandidates_documento] ON [nexus].[exampleCandidates] ([documentId], [candidateId]);
GO
