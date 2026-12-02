-- Modulo trasparenza: modello del verbale di validazione proprio dell'ente (Amministrazione ->
-- Verbale della trasparenza), in HTML con le immagini incorporate. Vuoto: si usa il modello
-- predefinito. Aggiunge solo una colonna vuota; si può rieseguire.

SET @manca := (SELECT COUNT(*) = 0 FROM information_schema.COLUMNS
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'enti' AND COLUMN_NAME = 'verbale_trasparenza');
SET @sql := IF(@manca, 'ALTER TABLE enti ADD COLUMN verbale_trasparenza LONGTEXT NULL AFTER logo', 'DO 0');
PREPARE passo FROM @sql; EXECUTE passo; DEALLOCATE PREPARE passo;
