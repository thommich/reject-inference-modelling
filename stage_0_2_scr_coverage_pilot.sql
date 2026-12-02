-- STAGE 0.2: narrow SCR coverage pilot (AWS Athena / Trino SQL)
-- Replace ALL {{...}} placeholders before running.
-- This is NOT a valid full-history coverage estimate: it examines only the selected
-- ingestion partitions and deliberately excludes same-day data.
-- Use a pilot date present in the application's historical sample.
-- Example only: pilot application date 2026-11-26; SCR partitions 20261124-20261125.
-- Never use data from a later ingestion partition merely because its idmmbase is older.

WITH applications AS (
    SELECT
        CAST({{application_id_column}} AS varchar) AS application_id,
        CAST({{product_column}} AS varchar) AS product,
        CAST({{application_timestamp_column}} AS timestamp) AS application_time,
        LPAD(REGEXP_REPLACE(CAST({{cpf_column}} AS varchar), '[^0-9]', ''), 11, '0') AS person_cpf
    FROM {{application_table}}
    WHERE {{application_date_partition_or_timestamp_filter}}
      AND {{product_column}} IN ({{quoted_product_values}})
    LIMIT 500
),
valid_apps AS (
    SELECT * FROM applications
    WHERE LENGTH(person_cpf) = 11
      AND person_cpf <> '00000000000'
),
scr_slice AS (
    SELECT
        LPAD(REGEXP_REPLACE(idcpfcnp, '[^0-9]', ''), 11, '0') AS person_cpf,
        CAST(idmmbase AS varchar) AS reference_month,
        CAST(anomesdia AS integer) AS ingestion_day,
        dat_cslt_bace,
        cod_tipo_cslt
    FROM database_rt2.rt2_a16_cf2rba01_cf2_base_cf2002b_002
    WHERE anomesdia BETWEEN 20261124 AND 20261125
      -- For CPF-only matching, examine the exact identifier representation first.
      -- Remove this source-side normalization if idcpfcnp includes mixed CPF/CNPJ formats.
),
per_application AS (
    SELECT
        a.application_id,
        a.product,
        a.application_time,
        COUNT(s.reference_month) AS matching_scr_rows,
        COUNT(DISTINCT s.reference_month) AS distinct_reference_months,
        MIN(s.reference_month) AS oldest_reference_month,
        MAX(s.reference_month) AS newest_reference_month,
        MAX(s.ingestion_day) AS latest_ingestion_day
    FROM valid_apps a
    LEFT JOIN scr_slice s
      ON a.person_cpf = s.person_cpf
     AND s.ingestion_day < CAST(DATE_FORMAT(a.application_time, '%Y%m%d') AS integer)
     AND s.reference_month <= DATE_FORMAT(a.application_time, '%Y%m')
    GROUP BY a.application_id, a.product, a.application_time
)
SELECT
    product,
    COUNT(*) AS n_applications,
    COUNT_IF(matching_scr_rows > 0) AS n_matched_applications,
    ROUND(100.0 * COUNT_IF(matching_scr_rows > 0) / NULLIF(COUNT(*), 0), 2) AS pct_matched,
    ROUND(AVG(CAST(distinct_reference_months AS double)), 2) AS avg_reference_months_all,
    MAX(distinct_reference_months) AS max_reference_months,
    MAX(matching_scr_rows) AS max_matching_scr_rows
FROM per_application
GROUP BY product
ORDER BY product;
