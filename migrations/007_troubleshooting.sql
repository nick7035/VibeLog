-- 007: Troubleshooting (PRD v1.5 7장 "트러블슈팅", 8장, 9장)
-- 노트의 troubleshooting[] 항목 하나가 한 행이다. 노트를 다시 만들면 (note_id, position)으로 같은 행을 고쳐 쓴다.
-- body_json: {"issue": 검사한 항목, "note_title", "tool", "refs": {"E3": 설명}}. status는 body_json의 issue.status와 같다.
-- removed: 다시 만든 노트에서 빠졌지만 Notion 페이지가 남은 항목. 다음 게시가 페이지를 휴지통으로 보내고 행을 지운다.
-- notion_page_id, synced_hash, sync_error, sync_attempts: notes와 같은 동기화 규칙.

CREATE TABLE troubleshooting (
    id             TEXT PRIMARY KEY,
    note_id        TEXT NOT NULL REFERENCES notes (id) ON DELETE CASCADE,
    project_id     TEXT NOT NULL REFERENCES projects (id),
    position       INTEGER NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('해결', '미해결')),
    body_json      TEXT NOT NULL,
    content_hash   TEXT NOT NULL,
    removed        INTEGER NOT NULL DEFAULT 0,
    notion_page_id TEXT,
    synced_hash    TEXT,
    sync_error     TEXT,
    sync_attempts  INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (note_id, position)
);
CREATE UNIQUE INDEX idx_troubleshooting_notion_page ON troubleshooting (notion_page_id);
