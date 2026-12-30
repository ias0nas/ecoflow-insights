-- Remember that a tariff uses imported prices, even before any have been imported.
ALTER TABLE tariff ADD COLUMN dynamic INTEGER NOT NULL DEFAULT 0 CHECK (dynamic IN (0, 1));
UPDATE tariff SET dynamic = 1
WHERE id IN (SELECT tariff_id FROM tariff_price) OR id NOT IN (SELECT tariff_id FROM tariff_rate);
