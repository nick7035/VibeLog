-- 008: 보관한 노트 (PRD v1.8 9장 "동기화 규칙"의 보관)
-- archived: Notion에서 Status를 Archived로 바꿨거나 페이지를 휴지통으로 보낸 노트. `vibelog sync`가 표시하고 푼다.
-- status(draft/published)는 그대로 두므로 보관을 풀면 승인 상태가 돌아온다.

ALTER TABLE notes ADD COLUMN archived INTEGER NOT NULL DEFAULT 0;
