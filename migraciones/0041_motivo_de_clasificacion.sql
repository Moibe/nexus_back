-- 0041 · Por qué un documento quedó sin tipo aunque el clasificador lo reconoció (Moibe, 2026-12-21).
--
-- El caso: en staging se subió por error el PDF del «Registro de OT» de un pasaporte (la hoja que baja la propia aplicación, con «Documento detectado:
-- Pasaporte» y sus campos) y el clasificador lo reconoció como Pasaporte. Desde ahora, cuando el clasificador reconoce un tipo se comprueba que el
-- archivo sea el documento y no una hoja que solo transcribe sus datos (`servicios/comprobar_documento.py`). Si es una hoja, la clasificación queda
-- SIN tipo (`category = 'otro'`), el tipo que se había reconocido queda como el más cercano (`alternativesJson`) y aquí se guarda por qué:
--
--   documentClassifications.reason   el texto que ve la persona («Parece una hoja que solo transcribe los datos de un «Pasaporte», no el documento
--                                    mismo»). Lo escribimos nosotros, nunca lo que contestó un proveedor. NULL en todas las demás clasificaciones.
--
-- No se rellena nada hacia atrás: las clasificaciones de antes no pasaron por la comprobación.

IF OBJECT_ID('nexus.documentClassifications', 'U') IS NULL
    THROW 51041, 'Falta nexus.documentClassifications: la crea la migración 0007.', 1;
GO

ALTER TABLE [nexus].[documentClassifications] ADD
    [reason] nvarchar(300) NULL
        CONSTRAINT [CK_documentClassifications_reason] CHECK ([reason] IS NULL OR len(ltrim(rtrim([reason]))) > (0));
GO
