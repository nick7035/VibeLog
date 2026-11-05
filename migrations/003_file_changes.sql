-- 003: 턴별 파일 변경과 귀속 등급 (PRD 6장, 8장).
-- path: 프로젝트 루트 기준 상대 경로('/' 구분자). 프로젝트 밖 파일은 절대 경로('/' 구분자).
-- attribution: observed(AI가 수정) / correlated(이 작업 중 변경) / uncertain(관련 추정) / user(턴 사이 사용자 수정).
-- user 행은 그 수정 뒤에 시작한 턴에 붙는다.

CREATE TABLE file_changes (
    id          TEXT PRIMARY KEY,
    turn_id     TEXT NOT NULL REFERENCES turns (id),
    path        TEXT NOT NULL,
    change_type TEXT NOT NULL CHECK (change_type IN ('added', 'modified', 'deleted')),
    patch       TEXT,
    attribution TEXT NOT NULL CHECK (attribution IN ('observed', 'correlated', 'uncertain', 'user'))
);
CREATE INDEX idx_file_changes_turn ON file_changes (turn_id);
