-- M3 text path: per-document text ingestion state, chunk ordering, and the read-only chunk view.

-- One row per document whose text has been parsed, chunked and embedded. Kept apart from
-- documents.content_hash, which tracks the facts path; the two are ingested independently.
CREATE TABLE document_texts (
    document_id      bigint      PRIMARY KEY REFERENCES documents ON DELETE CASCADE,
    pack_id          text        NOT NULL,
    fiscal_year      integer,                       -- of the document's period end
    content_hash     text        NOT NULL,          -- of the raw HTML
    parser_version   text        NOT NULL,          -- core text parser + pack parser version
    embedding_model  text        NOT NULL,
    status           text        NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'indexed', 'failed')),
    error            text,
    chunk_count      integer     NOT NULL DEFAULT 0,
    updated_at       timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE chunks ADD COLUMN ordinal integer NOT NULL DEFAULT 0;  -- position in the document
ALTER TABLE chunks ADD COLUMN section_title text;                  -- e.g. "Item 7. MD&A"
CREATE INDEX chunks_document_ordinal_idx ON chunks (document_id, ordinal);

-- Only chunks of documents whose text finished ingesting are visible.
CREATE VIEW v_chunks AS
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
       ch.tsv
FROM chunks ch
JOIN documents d       ON d.document_id = ch.document_id
JOIN entities e        ON e.entity_id = d.entity_id
JOIN document_texts t  ON t.document_id = ch.document_id
WHERE t.status = 'indexed';

GRANT SELECT ON v_chunks TO vrag_reader;
