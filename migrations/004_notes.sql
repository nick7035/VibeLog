-- 004: 노트와 근거 (PRD 7장, 8장). Notion 동기화 컬럼(notion_page_id, sync_*)과 concepts는 M4에서 추가한다.
-- status: pending(생성 대기: claude -p 실패·한도 → 다음 `vibelog note`에서 다시 시도) / draft / published.
-- scope_json: {"kind": "session"|"commit"|"since", "turn_ids": [...], 종류별 키(session_id, sha, since)}.
-- body_json: {"note": 검사한 노트, "refs": {"E1": {"type": "event"|"file_change", "id": ..., "desc": ...}}, ...}.

CREATE TABLE notes (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects (id),
    scope_json   TEXT NOT NULL,
    body_json    TEXT,
    status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'draft', 'published')),
    content_hash TEXT,
    error        TEXT,                 -- 마지막 생성 실패 이유 (성공하면 NULL)
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX idx_notes_project ON notes (project_id);

CREATE TABLE note_evidence (
    note_id  TEXT NOT NULL REFERENCES notes (id) ON DELETE CASCADE,
    ref_id   TEXT NOT NULL,            -- events.id 또는 file_changes.id
    ref_type TEXT NOT NULL CHECK (ref_type IN ('event', 'file_change')),
    claim    TEXT NOT NULL             -- 근거를 단 주장 (필드 경로: 내용 앞부분)
);
CREATE INDEX idx_note_evidence_note ON note_evidence (note_id);
