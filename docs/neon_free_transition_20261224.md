# Neon Free 전환 준비 (2026-12-24)

## 현재 상태와 보존 범위

- Supabase Free DB size quota 초과 경고(500 MB), 인프라 DB 1.8 GB, disk 1.93/2 GB 및 100% 도달 이력.
- Supabase SQL Editor 연결도 `FATAL 57P03` 오류로 거부되므로 원본 DB의 복구/덤프 및 내부 테이블별 용량 검증은 아직 불가능하다.
- 원본 Supabase 프로젝트는 그대로 보존한다. 삭제/재시작/업그레이드하지 않는다.
- 공개 GitHub 데이터 스냅샷(commit `26222f40863ac799a075a7d966b7bc857b80eece`)을
  `dashboard/archive/pre-neon/` 아래 별도 동결했다. SHA-256 manifest로 63개 데이터 파일을 확인한다.
  현재 Polygon 15,574개, Point 20,545개, 최근 이벤트 500개, 타임라인 2,086개,
  월별 통계 6개월은 사용자에게 계속 열람 가능하도록 한다. 이는 **공개 export**이며,
  원래 DB 전체 이력·원본·hash·run 상태의 정확한 복구본은 아니다.
- 로컬 `exports/monthly_raw_archive/`와 PostGIS 운영 DB/pg_dump 파일을 우선 확인한다. 연결 가능할
  때만 백업으로부터 복원하고, 원본 데이터가 없는 기간을 임의로 복원하지 않는다.

## 목표

Neon Free 1 GB (project 단위), PostGIS + existing GitHub Actions / Pages 유지.
월별 compute/transfer 제한도 확인. DB 용량이 750 MiB 이상이면 수집 시작을 차단하며,
PostGIS/시스템 테이블을 포함한 전체 DB 크기를 보고한다. 이 값은 안전 여유를 확보하는
운영 목표이며 Neon 측의 실제 계량값과 같다고 가정하지 않는다.

- [Neon 요금 및 제한](https://neon.com/docs/introduction/plans)
- [Supabase 디스크 장애](https://supabase.com/docs/guides/platform/database-size)

## 단계별 전환

1. 사용자 승인으로 **새 Neon Free 프로젝트**를 만든다. 프로덕션 Supabase는 손대지 않는다.
   PostGIS 지원 버전, Free 플랜, direct TLS 연결, region/DB 이름을 확인한다.
2. 신규 전용 secret `NEON_STAGING_DATABASE_URL`을 설정한다 (GitHub Secrets).
   기존 `DATABASE_URL`은 그대로 둔다. 비밀번호/연결 문자열을 채팅, 로그 또는 커밋에 쓰지 않는다.
3. `scripts/neon_preflight.py --initialize`로 신규 DB에만 PostGIS 및 ops schema를 설치하고
   `audit_operational_contract`, 전체 용량, 운영 테이블 개수를 확인한다. 별도 dry-run 환경에서만
   수행하며 production secret를 참조하지 않는다.
4. `Neon staging preflight` 워크플로우에서 `initialize=true`, `chunk=none`을 먼저 실행한다.
   다음 한 개 지역 chunk만 `baseline` 모드로 수집 및 품질검증, local-only export, prune 검증한다.
   staging은 GitHub commit/push, Pages 배포, 알림을 수행하지 않는다.
5. 실제 데이터 한 chunk씩 크기 증가량을 측정한다. 정상인 경우 여섯 전국 chunk 전체(269개 코드)를
   분리해서 기준선으로 채우고 중복 없는 커버리지 및 row counts를 검증한다. 백업이 없다면
   신규 기준선과 기존 마지막 관측 사이의 공백은 미관측 기간으로 표시한다.
   공개 archive를 현재 원본 row로 역변환하거나 old/new change event로 만들어내지 않는다.
6. 기존 GitHub Pages와 마지막 공개 archive를 보존한 상태에서 폐기 가능한 테스트 DB로
   실제 geometry 변화/삭제 및 월별 집계 테스트를 시행한다. 스냅샷 prune 전후 같은 geometry와
   현재/이벤트 row count가 유지되어야 한다. 원본/현재 DB 백업 생성 및 재복원 테스트 후 진행한다.
7. 별도 승인 후 production `DATABASE_URL`을 새 Neon direct URL로 교체하고
   `MAX_DATABASE_MIB=750`, `SNAPSHOT_RETENTION_DAYS=0` 적용. archive 링크 확인 후
   1개 chunk만 production test, 사용자 확인 후 여섯 예약 실행/Pages 및 알림 검증.
   기존 월별 통계와 새 DB의 통계를 섞어 재구성하지 않는다. 기존 기간은 archive에서 확인 가능하다.
8. 실제 Neon Console의 size, transfer 및 compute 사용량을 모니터링하고 정기 off-site pg_dump
   (private/local, 로그/비밀값 공개 금지)와 restore 검증을 수행한다.

## 보존/재발방지 정책

- 기존 prune은 이벤트의 old/new geom_hash와 동일한 **모든** 반복 Polygon 스냅샷을 보존할 수 있었다.
  새 정책은 geometry hash당 대표 행 하나, 현재 상태 대표 행, 실제 이벤트 export에 쓰인 exact/fallback
  snapshot만 보호한다. Point도 현재 좌표 대표 및 이벤트 fallback을 보호한다. 실패 실행은 보존한다.
- 원본/이력에서 안전하게 삭제할 수 있는 payload를 dry-run 검증 후 정리한다.
  기존 Supabase에서는 실행하지 않는다. 타 DB에서 기존 이력을 복원하는 경우 원본 dump를 먼저 보존한다.
- 현재/이벤트/실행/알림 테이블은 prune으로 삭제하지 않는다.
- Postgres의 DELETE가 물리 파일 크기를 즉시 줄인다고 가정하지 않는다. `VACUUM FULL`은 추가
  공간과 lock이 필요하므로, 여유가 있는 격리 DB에서 백업 및 복원 검증 후 수동 계획한다.
- 운영 DB는 750 MiB guard로 수집을 중단하고 알림/상태를 표시한다. 필요하면 더 묵은 이벤트를
  백업으로 이관하는 별도 정책을 승인받는다.
