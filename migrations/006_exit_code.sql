-- 006_exit_code: 명령 종료 코드 (P1 Codex, PRD 5장)
-- Codex PostToolUse에는 종료 코드가 없어 ingest가 transcript JSONL에서 읽어 넣는다. 모르면 NULL.
-- payload_json 밖에 두어 중복 제거 지문에 영향을 주지 않는다.

ALTER TABLE events ADD COLUMN exit_code INTEGER;
