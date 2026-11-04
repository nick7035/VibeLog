-- 001_init: M1 수집에 필요한 테이블 (PRD 8장)
-- file_changes(M2), notes·note_evidence(M3), concepts·note_concepts(M4)는 해당 단계의 마이그레이션에서 추가한다.
-- ID는 모두 ULID 문자열, 시각은 UTC ISO8601 문자열.

CREATE TABLE projects (
    id               TEXT PRIMARY KEY,
    root_path        TEXT NOT NULL UNIQUE,      -- 절대 경로
    repo_fingerprint TEXT,                      -- 첫 커밋 해시, Git이 아니거나 커밋이 없으면 NULL
    name             TEXT NOT NULL,
    capture_enabled  INTEGER NOT NULL DEFAULT 1 CHECK (capture_enabled IN (0, 1)),
    snapshot_enabled INTEGER NOT NULL DEFAULT 1 CHECK (snapshot_enabled IN (0, 1)),
    created_at       TEXT NOT NULL
);
CREATE INDEX idx_projects_repo_fingerprint ON projects (repo_fingerprint);

CREATE TABLE sessions (
    id                  TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES projects (id),
    provider            TEXT NOT NULL,
    external_session_id TEXT NOT NULL,
    started_at          TEXT NOT NULL,
    ended_at            TEXT,
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'ended')),
    UNIQUE (provider, external_session_id)
);

CREATE TABLE turns (
    id               TEXT PRIMARY KEY,
    session_id       TEXT NOT NULL REFERENCES sessions (id),
    ordinal          INTEGER NOT NULL,
    external_turn_id TEXT,
    prompt_text      TEXT,
    assistant_text   TEXT,
    tree_before      TEXT,
    tree_after       TEXT,
    status           TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'completed')),
    UNIQUE (session_id, ordinal)
);
CREATE INDEX idx_turns_external ON turns (session_id, external_turn_id);

CREATE TABLE events (
    id                 TEXT PRIMARY KEY,         -- 스풀 ULID (수집 순서)
    session_id         TEXT NOT NULL REFERENCES sessions (id),
    turn_id            TEXT REFERENCES turns (id),
    event_name         TEXT NOT NULL,
    tool_name          TEXT,
    payload_json       TEXT,                     -- 90일 뒤 NULL로 비운다 (PRD 8장 보존 기간)
    source_fingerprint TEXT NOT NULL UNIQUE,
    received_at        TEXT NOT NULL
);
CREATE INDEX idx_events_session ON events (session_id);
CREATE INDEX idx_events_turn ON events (turn_id);
