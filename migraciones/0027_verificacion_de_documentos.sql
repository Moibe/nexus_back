-- 0027 · Verificar un documento (Moibe, 2026-12-08: «dame una columna de verificación, en la que nos indique ya sea que requiere verificación, ya fue
-- verificado, o verificado sin petición de verificación»).
--
-- Hasta aquí solo se guardaban las CORRECCIONES campo por campo (`fieldCorrections`, 0007). Ahora una persona puede dar por verificado el documento
-- entero, haya corregido algo o no: un renglón aquí, de solo agregar. Va pegado a la EXTRACCIÓN que se verificó (`runId`): si el documento se vuelve a
-- extraer, lo nuevo no está verificado y la verificación de antes se queda como historia.
--
--   requested       1 si la extracción PEDÍA verificación: algún campo salió sin valor o con confianza menor a su umbral (aunque ya se haya corregido:
--                   corregir es atender la petición). 0 si nadie la pedía y alguien lo verificó igual («verificado sin petición de verificación»).
--   pendingFields   cuántos campos la pidieron, abiertos o ya corregidos (0 si `requested` = 0).
--
-- El estado que enseña la pantalla se calcula al leer (`servicios/datos_extraidos.verificaciones_de`), no se guarda.

IF OBJECT_ID('nexus.extractionRuns', 'U') IS NULL
    THROW 51027, 'Falta nexus.extractionRuns: la crea la migración 0007.', 1;
GO

CREATE TABLE [nexus].[documentVerifications] (
    [verificationId] bigint IDENTITY(1,1) NOT NULL,
    [documentId] bigint NOT NULL,
    [runId] bigint NOT NULL,
    [requested] bit NOT NULL,
    [pendingFields] int NOT NULL,
    [verifiedAt] datetime2(7) NOT NULL CONSTRAINT [DF_documentVerifications_verifiedAt] DEFAULT (sysutcdatetime()),
    [verifiedBy] varchar(254) NOT NULL,

    CONSTRAINT [PK_documentVerifications] PRIMARY KEY CLUSTERED ([verificationId]),
    -- Sin cascada desde el documento: ya la tiene la corrida (borrar el documento borra sus corridas, y éstas sus verificaciones). SQL Server no deja
    -- dos caminos de cascada al mismo renglón.
    CONSTRAINT [FK_documentVerifications_document] FOREIGN KEY ([documentId]) REFERENCES [nexus].[documents] ([documentId]),
    CONSTRAINT [FK_documentVerifications_run] FOREIGN KEY ([runId]) REFERENCES [nexus].[extractionRuns] ([runId]) ON DELETE CASCADE,
    CONSTRAINT [CK_documentVerifications_pending] CHECK ([pendingFields] >= (0) AND (([requested] = (1) AND [pendingFields] > (0)) OR ([requested] = (0) AND [pendingFields] = (0))))
);
GO

-- La última verificación de un documento es la que manda.
CREATE NONCLUSTERED INDEX [IX_documentVerifications_document] ON [nexus].[documentVerifications] ([documentId], [verificationId]) INCLUDE ([runId]);
GO
