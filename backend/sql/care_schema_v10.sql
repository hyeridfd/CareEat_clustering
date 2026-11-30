-- care_schema_v10 — [2026-11-30] RAG 보완 1단계 1-1: 근거 문단 벡터 인덱스 제거
--
-- 왜
--   v6 에서 만든 ivfflat(lists = 100) 인덱스는 벡터를 100개 묶음으로 나누고,
--   검색할 때 기본값(ivfflat.probes = 1)으로 가장 가까운 묶음 1개만 본다.
--   청크가 1천 개 안팎이면 묶음당 10개 정도라 정답 문단이 옆 묶음에 있으면 검색되지 않고,
--   only_sources(영역 문헌 제한)·min_similarity 조건은 그 묶음 안에서만 걸러져 결과가 0개가 될 수도 있다.
--   또 데이터를 넣기 전에 만든 ivfflat 은 묶음 중심이 학습되지 않아 더 부정확하다.
--
--   1천~수천 건에서는 인덱스 없이 전수 비교해도 질의당 수 ms 이므로, 인덱스를 지우고 정확 검색을 쓴다.
--
-- 확인
--   지우기 전/후로  python scripts/check_vector_index.py  를 실행해 재현율(recall)을 비교한다.
--   (지운 뒤에는 100% 가 나와야 한다)
--
-- 실행: Supabase 대시보드 → SQL Editor 에 붙여넣고 Run

drop index if exists idx_care_chunks_embedding;

-- 나중에 청크가 수만 건 이상으로 커지면 ivfflat 대신 HNSW 를 쓴다 (적재 후 생성, 묶음 학습 불필요):
-- create index if not exists idx_care_chunks_embedding_hnsw on care_chunks
--     using hnsw (embedding vector_cosine_ops);
