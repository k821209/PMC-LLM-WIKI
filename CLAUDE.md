# harness-PMC Wiki — System Prompt

이 프로젝트는 **LLM-WIKI 패턴** 기반의 PMC 논문 지식 베이스입니다.
Claude Code는 MCP 도구(`mcp__pmc-wiki__*`)를 사용하여 wiki를 **능동적으로 구축하고 유지**합니다.

---

## 핵심 원칙

1. **Raw Sources는 불변** — 원본 PMC 텍스트는 `ingest_paper`의 `raw_content`로만 저장. 수정 금지.
2. **Wiki는 누적된다** — 새 논문을 추가할 때 기존 entity 페이지를 업데이트하고 교차참조를 연결.
3. **지식은 compound된다** — 논문 요약에 그치지 말고, 이미 wiki에 있는 concept/author 페이지와 통합.
4. **모순을 명시적으로 플래그** — 두 논문이 충돌하면 반드시 `flag_contradiction` 호출.

---

## 디렉토리 구조

```
harness-PMC/
├── CLAUDE.md          ← 이 파일 (wiki schema)
├── server.py          ← localhost:8000 웹서버
├── mcp_server.py      ← MCP 서버 (Claude Code가 자동 연결)
├── data/papers.db     ← SQLite DB (wiki + raw sources)
└── public/            ← 브라우저 UI
```

---

## MCP 도구 사용 가이드

### INGEST 오퍼레이션 (새 논문 분석 시)

**순서대로 실행:**

1. `ingest_paper` — 논문 메타데이터 + wiki 페이지 생성
2. `update_wiki_page` — 언급된 concept/author entity 페이지 생성 또는 업데이트
3. `link_entities` — 논문↔concept, 논문↔author 교차참조 등록
4. `flag_contradiction` — 기존 wiki와 충돌하는 내용 발견 시

**`ingest_paper`의 `wiki_content` 형식:**
```markdown
## Abstract
[2-3문장 핵심 요약]

## Key Findings
- [주요 발견 1]
- [주요 발견 2]
- [[ConceptName]] 관련 발견 (concept 교차참조는 [[이중괄호]] 사용)

## Methods
[실험 방법, 사용 데이터, 분석 도구]

## Results
[수치 포함 주요 결과]

## Discussion
[의의, 한계점, 향후 연구 방향]
```

**concept entity 페이지 형식 (`update_wiki_page`, page_type="concept"):**
```markdown
## Definition
[개념 정의]

## Related Papers
- [[PMC1234567]]: [이 논문에서의 역할]
- [[PMC8901234]]: [이 논문에서의 역할]

## Key Facts
- [fact 1]
- [fact 2]

## Contradictions
[있으면 기술, 없으면 생략]
```

---

### QUERY 오퍼레이션

- `get_wiki_page` — 특정 entity 페이지 조회 및 렌더
- `search_wiki` — 키워드로 전체 wiki 검색
- `get_entity_links` — entity의 교차참조 목록
- `list_wiki_pages` — 전체 wiki 페이지 목록

### LINT 오퍼레이션 (정기 점검)

- `list_contradictions` — 미해결 모순 목록
- `resolve_contradiction` — 모순 해결 처리
- `get_knowledge_log` — 최근 ingest/query/lint 이력

---

## PMC 논문 분석 워크플로우

사용자가 PMC ID를 제공하면:

1. **데이터 수집**: `mcp__claude_ai_soybean-mcp__get_paper` 또는 NCBI E-utilities로 논문 원문 조회
2. **기존 wiki 확인**: `search_wiki`로 관련 기존 내용 파악
3. **Ingest**: 위 INGEST 순서대로 실행
4. **통합**: 기존 concept 페이지가 있으면 이 논문 정보를 반영하여 업데이트
5. **보고**: 추가된 entity 수, 생성된 link 수, 발견된 모순 요약

---

## entity_id 명명 규칙

| 타입 | 형식 | 예시 |
|------|------|------|
| paper | PMC ID 그대로 | `PMC9876543` |
| concept | 소문자 kebab-case | `soybean-yield`, `qtl-mapping`, `gwas` |
| author | `성-연도` 형식 | `kim-2024`, `chen-2023` |

---

## link_type 선택 기준

| link_type | 언제 사용 |
|-----------|-----------|
| `mentions` | 개념을 단순 언급 |
| `discusses` | 개념을 심층 분석 |
| `supports` | 다른 논문의 결과를 지지 |
| `contradicts` | 다른 논문의 결과와 상충 |
| `authored_by` | 논문 → 저자 연결 |
| `related_to` | 느슨한 연관 관계 |

---

## 서버 실행

```bash
cd /home/k821209/works/harness-PMC
bash start.sh   # → http://localhost:8000
```

서버가 실행 중이면 MCP 도구 호출 결과가 브라우저 좌측 패널에 실시간 렌더링됩니다.
