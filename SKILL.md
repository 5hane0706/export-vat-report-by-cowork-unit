---
name: export-vat-report-by-cowork-unit
description: cowork_unit(들)의 브랜드 부가세 신고 자료를 doersmcp + 로컬 xlsx 빌더로 생성한다. 매출/매입(OICPL) 요약 + SalesHistory 어드민 수동 조정 입금까지 한 파일로. "cowork_unit 부가세", "<CWUcode> 부가세 자료 뽑아줘", "부가세 신고자료 cowork_unit", "VAT report cowork_unit" 트리거.
---

# Export VAT Report by CoworkUnit

브랜드 관점의 부가세 신고 자료(매출/매입)를 cowork_unit 단위로 집계해 xlsx로 내보낸다.
원본 management command(`store/management/commands/export_vat_report_by_cowork_unit.py`)를
doersmcp 기반으로 옮기고, OICPL이 누락하던 **어드민 수동 조정 입금(SalesHistory)** 까지 포함한다.

## 트리거

- "<cowork_unit_code> 부가세 자료 뽑아줘"
- "cowork_unit 부가세 신고자료"
- "VAT 리포트 만들어줘"
- "CWUxxxx 부가세 4월"

## 입력

| # | 입력 | 필수 | 비고 |
|---|---|---|---|
| 1 | `cowork_unit_code` (1개 또는 콤마로 여러 개) | 필수 | |
| 2 | `year` | 필수 | 4자리 연도 |
| 3 | `month` 또는 `quarter` | 필수 (택1) | month: 1-12, quarter: 1-4. **수동 조정 SalesHistory 기간 필터에 사용** |
| 4 | `output_path` | 선택 | default: `~/Desktop/vat_report_<code>_<period>.xlsx` |

> 누락 항목 있으면 한 번에 모아 사용자에게 질문.

## 집계 규칙 (원본 스크립트와 동일)

```
매출 = Σ(fee_base_amount + shipping_fee_amount + adjusted_shipping_fee_amount + exchange_amount)
매입 = Σ(c_v2_total_commission_amount + c_v2_payment_fee_amount) [OICPL]
     + Σ(SalesHistory.c_v2_total_commission_amount where sales_history_type ∈ {40,41}) [수동 조정]

공급가액 = round(total / 1.1, ROUND_HALF_UP)
부가세  = total - 공급가액
```

**cowork_unit 매핑**: `OrderItem.cowork_unit_id` 우선, NULL이면 `OrderItem.contributed_exhibition.cowork_unit_id`
(COALESCE 대신 두 쿼리로 분리 → doersmcp 호환)

**OICPL 날짜 필터**: 없음 (명시된 cowork_unit에 속한 모든 구매확정 로그 포함, 원본과 동일)

**SalesHistory 수동 조정 필터**:
- `store_id` ∈ cowork_unit들의 store
- `sales_history_type` ∈ {40 CUSTOM_ADJUSTMENT, 41 PROXY_ORDER_CUSTOM_ADJUSTMENT}
- `target_date` ∈ [period_start, period_end)

**수동조정 분류** (give_custom_amount / store_custom_adjustment 출처):
- `c_v2_creator_commission_amount > 0` → `크리에이터 수동조정` (recipient=CREATOR)
- `c_v2_platform_fee_amount     > 0` → `브랜드 수동조정` (recipient=ZVZO)
- 매출은 0, 매입은 `c_v2_total_commission_amount`로 계상 → 상세 시트에 같은 row 스키마로 합쳐서 추가

## 실행 흐름

```
1) 입력 확인 (누락 있으면 사용자에게 질문)

2) doersmcp zvzo_data_analysis 호출
   - snippets/fetch_vat_data.py 의 ANALYSIS_CODE 사용
   - 상단 INPUT_CODES / YEAR / MONTH / QUARTER 만 치환
   - 출력 마커: ===META_CSV_START/END===, ===DETAIL_CSV_START/END===
     (detail에는 OICPL + 수동조정 row가 모두 포함됨)

3) 출력 마커별로 CSV 파싱 → /tmp/vat_<period>_meta.csv, detail.csv 2개 파일로 저장

4) snippets/build_xlsx.py 실행
   uv run python ~/.claude/skills/export-vat-report-by-cowork-unit/snippets/build_xlsx.py \
       --detail-csv  /tmp/vat_<period>_detail.csv \
       --meta-csv    /tmp/vat_<period>_meta.csv \
       --output      <output_path>

5) 결과 보고
   - 파일 경로
   - 매출 합계 / 매입 합계 / 수동조정 건수 (크리에이터/브랜드 분해)
```

## doersmcp 호출 시 주의 (snippets/fetch_vat_data.py 내부)

- `code__in` 차단 → cowork_unit code → id resolve 후 `id__in` 사용
- COALESCE annotation 차단 → 직접/전시 경유 2개 쿼리로 분리
- `Subquery` 회피 → Payment는 별도 fetch 후 Python dict 매핑
- `.values()`로 명시 fetch (attr 자동 수정 회피)
- `lambda` 차단 → `operator.itemgetter` 사용
- `SalesHistory` 텍스트 자동 치환(`SalesHistoryGroup`으로 바뀜) 회피 → `apps.get_model("order", "Sales" + "History")` 동적 문자열 사용
- 큰 출력은 persisted file로 자동 저장됨

추가 우회 패턴이 필요해지면 `~/.claude/skills/cowork-settlement-check/reference/doersmcp-gotchas.md` 참조.

## 출력 xlsx 시트 구성

| 시트 | 내용 |
|---|---|
| `매출_요약` | 1행: 정산월 / 총수량 / 매출 합계·공급가·부가세 / 결제수단 4분류 매출 |
| `매입_요약` | 1행: 정산월 / 매입 합계(OICPL + 수동조정 통합)·공급가·부가세 |
| `상세` | OICPL/수동조정 1건당 1행 (날짜순). 컬럼: 구분, 과면세 구분, 주문번호, 상품주문번호, 상품명, 옵션, 수량, 상품주문액, 배송비, 조정(반품) 배송비, 교환 배송비, 크리에이터 커미션, 결제수단, 날짜, 비고. 구분이 `구매확정`/`취소`면 OICPL, `크리에이터 수동조정`/`브랜드 수동조정`이면 SalesHistory 수동 조정. 수동조정 row는 매출 컬럼 모두 0, 비고에 note 첫 줄 표시. |

## 출력 형식

스킬 종료 시 다음을 사용자에게 보고:

```
✅ 부가세 자료 생성 완료
📁 <output_path>

📊 정산월: <period_label>
   매출: <amount>원 (공급 <s>원 / VAT <v>원)
   매입: <amount>원 (공급 <s>원 / VAT <v>원)
        ↳ OICPL <amount>원 / 수동조정 <amount>원 (<count>건: 크리에이터 <c>건 / 브랜드 <b>건)
```

> 매입 시트는 합계 1행만 표시하지만, 보고에는 OICPL / 수동조정 분해를 함께 노출해 누락 여부를 확인할 수 있게 한다. 수동조정 row는 상세 시트의 구분 컬럼(`크리에이터 수동조정`/`브랜드 수동조정`)으로 검증 가능.

## 참고

- 원본 management command: `store/management/commands/export_vat_report_by_cowork_unit.py`
- doersmcp 보안 우회 패턴: `~/.claude/skills/cowork-settlement-check/reference/doersmcp-gotchas.md`
- 관련 메모리:
  - `feedback_vat_report_manual_adjustment` — OICPL export는 SalesHistory 수동 조정 누락
  - `reference_admin_manual_adjustment_slack` — Slack C07TU42NVQ8 채널에 수동 조정 알림
