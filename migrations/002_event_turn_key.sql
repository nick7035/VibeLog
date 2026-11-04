-- 002: 이벤트의 턴 식별자(Claude prompt_id)를 컬럼으로 둔다.
-- 백그라운드 작업 완료 알림처럼 새 prompt_id로 오지만 직전 턴에 속하는 이벤트를 같은 턴으로 찾기 위해 쓴다.

ALTER TABLE events ADD COLUMN external_turn_id TEXT;
UPDATE events SET external_turn_id = json_extract(payload_json, '$.prompt_id') WHERE payload_json IS NOT NULL;
CREATE INDEX idx_events_turn_key ON events (session_id, external_turn_id);
