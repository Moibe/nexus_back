-- 0043 · Conectores con «Token Bearer» (NEX-686).
--
-- La historia: «Como administrador, quiero elegir «Token Bearer» como tipo de autenticación de un conector y pegar solo el token, para que Biblioratum
-- arme la cabecera automáticamente y la conexión no falle por un error de captura.» Hasta hoy había que elegir «Una cabecera», escribir Authorization y
-- anteponer a mano la palabra «Bearer»; sin ella la API contesta 401.
--
--   authType   admite `bearer`. El token va cifrado en `authSecretEncrypted` y va SOLO: la palabra «Bearer» y el nombre de la cabecera los pone el
--              servidor al llamar. Por eso `authName` queda vacío, igual que en `oauth2`, y no hay dirección de token ni permisos.
--
-- Nada de lo guardado cambia: un conector que ya manda su token con «Una cabecera» sigue igual, con su credencial.

IF COL_LENGTH('nexus.connectors', 'authExpiresOn') IS NULL
    THROW 51043, 'Falta connectors.authExpiresOn: la crea la migración 0042.', 1;
GO

ALTER TABLE [nexus].[connectors] DROP CONSTRAINT [CK_connectors_auth];
GO
ALTER TABLE [nexus].[connectors] DROP CONSTRAINT [CK_connectors_authType];
GO

ALTER TABLE [nexus].[connectors] WITH CHECK ADD CONSTRAINT [CK_connectors_authType]
    CHECK ([authType] IN ('none', 'bearer', 'header', 'query', 'basic', 'oauth2'));
GO

-- Lo mismo que en la 0036, más el renglón de `bearer`: con él hay token y nada más.
ALTER TABLE [nexus].[connectors] WITH CHECK ADD CONSTRAINT [CK_connectors_auth] CHECK (
    ([authType] = 'none' AND [authName] IS NULL AND [authSecretEncrypted] IS NULL AND [authTokenUrl] IS NULL AND [authScopes] IS NULL)
    OR ([authType] = 'bearer' AND [authName] IS NULL AND [authSecretEncrypted] IS NOT NULL AND [authTokenUrl] IS NULL AND [authScopes] IS NULL)
    OR ([authType] IN ('header', 'query', 'basic') AND [authName] IS NOT NULL AND len(ltrim(rtrim([authName]))) > (0)
        AND [authTokenUrl] IS NULL AND [authScopes] IS NULL)
    OR ([authType] = 'oauth2' AND [authName] IS NULL AND [authSecretEncrypted] IS NOT NULL AND [authTokenUrl] IS NOT NULL
        AND [authTokenUrl] LIKE 'http%://%' AND ([authScopes] IS NULL OR len(ltrim(rtrim([authScopes]))) > (0)))
);
GO
