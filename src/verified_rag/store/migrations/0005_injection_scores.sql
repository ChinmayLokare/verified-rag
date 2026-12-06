-- M6: prompt-injection scores on passages (docs/adr/0014).
--
-- The local classifier scores each chunk at ingestion (`vrag scan-injection` scores old ones).
-- Flagged chunks disappear from v_chunks, so search, the agent and the verifier never see them;
-- they stay in `chunks` for review. NULL score = not scanned yet (visible, as before M6).

ALTER TABLE chunks ADD COLUMN injection_score real;
ALTER TABLE chunks ADD COLUMN injection_model text;

CREATE INDEX chunks_unscanned_idx ON chunks (chunk_id) WHERE injection_score IS NULL;

CREATE OR REPLACE VIEW v_chunks AS
SELECT ch.chunk_id,
       ch.pack_id,
       ch.document_id,
       d.entity_id,
       e.name           AS entity_name,
       d.external_id    AS document_external_id,
       d.doc_type,
       d.filed_at,
       d.source_uri,
       t.fiscal_year,
       ch.section,
       ch.section_title,
       ch.table_id,
       ch.ordinal,
       ch.text,
       ch.context_header,
       ch.embedding,
       ch.embedding_model,
       ch.injection_flagged,
       ch.tsv,
       ch.injection_score
FROM chunks ch
JOIN documents d       ON d.document_id = ch.document_id
JOIN entities e        ON e.entity_id = d.entity_id
JOIN document_texts t  ON t.document_id = ch.document_id
WHERE t.status = 'indexed'
  AND NOT ch.injection_flagged;
