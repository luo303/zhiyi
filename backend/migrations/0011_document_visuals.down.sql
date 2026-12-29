ALTER TABLE chunks DROP COLUMN visual_id, DROP COLUMN kind, DROP COLUMN source_span;
DROP TABLE document_visuals;
ALTER TABLE documents DROP COLUMN vision_stats, DROP COLUMN vision_status, DROP COLUMN vision_mode;
DROP TABLE vision_model_settings;
