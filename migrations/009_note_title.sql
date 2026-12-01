-- 009: Notion에서 고친 노트 제목 (PRD v1.9 9장 "동기화 규칙"의 제목)
-- title: Dev Notes의 Title을 직접 고쳤을 때 `vibelog sync`가 저장한다. NULL이면 AI 제목(body_json의 note.title)을 쓴다.
-- 노트를 다시 만들어도 같은 행을 쓰므로 고친 제목이 남는다.

ALTER TABLE notes ADD COLUMN title TEXT;
