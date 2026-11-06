-- 005: Notion 동기화 (PRD 8장, 9장).
-- notion_page_id: 페이지를 만들면 바로 저장한다. Notion이 파생본이라 페이지 내용은 저장하지 않는다.
-- synced_hash: 끝까지 올린 content_hash. content_hash와 다르면 다음 게시 대상이다 (충돌 판단에는 쓰지 않는다).
-- sync_error, sync_attempts: 재시도 상태. 성공하면 NULL, 0으로 돌아간다.

ALTER TABLE notes ADD COLUMN notion_page_id TEXT;
ALTER TABLE notes ADD COLUMN synced_hash TEXT;
ALTER TABLE notes ADD COLUMN sync_error TEXT;
ALTER TABLE notes ADD COLUMN sync_attempts INTEGER NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX idx_notes_notion_page ON notes (notion_page_id);

ALTER TABLE projects ADD COLUMN notion_page_id TEXT;
