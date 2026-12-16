-- 0039 · Un documento que ni siquiera se pudo leer al clasificarlo (NEX-664, NEX-665 y NEX-667; Moibe, 2026-12-16: «si, empieza con las cinco INC»).
--
-- El reporte: un PDF dañado subido a un expediente se quedaba «Sin clasificar», sin decir «No se pudo leer» ni por qué; el expediente decía «Listo» sin
-- contarlo entre los que necesitan revisión, y el orden «Motivo» lo mandaba al final.
--
-- Las tres cosas salían de lo mismo: si la CLASIFICACIÓN fallaba (el archivo no abre, el servicio no contestó, tardó demasiado) no se guardaba nada, y sin
-- rastro ese documento era igual a uno que nunca se intentó procesar. De la EXTRACCIÓN fallida sí quedaba su corrida (`extractionRuns.status = 'error'`), y
-- por eso un documento con tipo sí llegaba a «No se pudo leer».
--
--   documentReadFailures   UN renglón por intento de clasificar que falló: por qué (`reason`, el texto que se le enseña a la persona; nunca lo que contestó
--                          el proveedor), cuándo y quién lo pidió. Es historial: solo se agrega. El vigente es el último, y solo cuenta mientras el documento
--                          no tenga ninguna clasificación ni extracción: en cuanto una sale bien, el archivo sí se puede leer.
--
-- Va aparte de `documentClassifications` a propósito: ahí la última fila dice de qué tipo es el documento, y una falla no es una opinión sobre su tipo.
--
-- Hacia atrás se rellena SOLO lo que con seguridad se intentó: un archivo subido a mano que está en un expediente, sin clasificación ni extracción, cuya
-- organización ya clasificaba antes de recibirlo. Subir a un expediente clasifica siempre que la organización tenga tipos activos, así que si no hay
-- clasificación es que falló. Al 2026-12-16 eso es un documento en staging y ninguno en dev.

IF OBJECT_ID('nexus.documentClassifications', 'U') IS NULL
    THROW 51039, 'Falta nexus.documentClassifications: la crea la migración 0007.', 1;
GO

CREATE TABLE [nexus].[documentReadFailures] (
    [failureId] bigint IDENTITY(1,1) NOT NULL,
    [documentId] bigint NOT NULL,
    [reason] nvarchar(500) NOT NULL,
    [failedAt] datetime2(7) NOT NULL CONSTRAINT [DF_documentReadFailures_failedAt] DEFAULT (sysutcdatetime()),
    [failedBy] varchar(254) NOT NULL,
    CONSTRAINT [PK_documentReadFailures] PRIMARY KEY CLUSTERED ([failureId]),
    CONSTRAINT [FK_documentReadFailures_document] FOREIGN KEY ([documentId]) REFERENCES [nexus].[documents] ([documentId]) ON DELETE CASCADE,
    CONSTRAINT [CK_documentReadFailures_reason] CHECK (len(ltrim(rtrim([reason]))) > (0)),
    CONSTRAINT [CK_documentReadFailures_failedBy] CHECK (len(ltrim(rtrim([failedBy]))) > (0))
);
GO

CREATE NONCLUSTERED INDEX [IX_documentReadFailures_document] ON [nexus].[documentReadFailures] ([documentId], [failureId]);
GO

INSERT INTO [nexus].[documentReadFailures] ([documentId], [reason], [failedAt], [failedBy])
SELECT d.[documentId], N'No se pudo leer cuando se subió. Vuelve a procesarlo para ver el motivo', d.[receivedAt], 'migracion-0039'
FROM [nexus].[documents] d
WHERE d.[channel] = 'MANUAL'
    AND EXISTS (SELECT 1 FROM [nexus].[caseDocuments] cd WHERE cd.[documentId] = d.[documentId])
    AND NOT EXISTS (SELECT 1 FROM [nexus].[documentClassifications] c WHERE c.[documentId] = d.[documentId])
    AND NOT EXISTS (SELECT 1 FROM [nexus].[extractionRuns] r WHERE r.[documentId] = d.[documentId])
    AND EXISTS (
        SELECT 1 FROM [nexus].[documentClassifications] c
        JOIN [nexus].[documents] x ON x.[documentId] = c.[documentId]
        WHERE x.[tenant] = d.[tenant] AND c.[source] = 'modelo' AND c.[classifiedAt] < d.[receivedAt]
    );
GO
