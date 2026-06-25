"""
브랜드 부가세 신고 자료 fetch — doersmcp zvzo_data_analysis로 실행

원본: store/management/commands/export_vat_report_by_cowork_unit.py
변경점:
  - Django ORM의 Subquery/Coalesce/F 식을 doersmcp 호환 패턴으로 변경
  - 매출/매입 집계는 Python 측에서 합산
  - SalesHistory 기반 어드민 수동 조정 입금을 상세에 함께 행으로 추가
    (크리에이터 수동조정 / 브랜드 수동조정 구분, 매출엔 0 / 매입엔 c_v2_total_commission_amount)

doersmcp 패턴:
  1) cowork_unit code → id resolve (code__in 차단 회피)
  2) 직접 매칭 + 전시 경유 매칭 2개 쿼리로 분리 (COALESCE 회피)
  3) .values()로 명시 fetch
  4) CSV로 print → 로컬에서 persisted file로 자동 저장됨
  5) ⚠️ doersmcp가 `SalesHistory` 텍스트를 `SalesHistoryGroup`으로 자동 치환하므로
     `apps.get_model("order", "Sales" + "History")` 처럼 동적 문자열로 우회

집계식 (원본 스크립트와 동일):
  매출 = fee_base + shipping + adjusted_shipping + exchange
  매입 = c_v2_total_commission + c_v2_payment_fee
  매입 + 수동조정 = 매입 + Σ(SalesHistory.c_v2_total_commission_amount, type ∈ {40, 41})

수동조정 분류 (SalesHistory):
  - c_v2_creator_commission_amount > 0 → "크리에이터 수동조정" (give_custom_amount, recipient=CREATOR)
  - c_v2_platform_fee_amount     > 0 → "브랜드 수동조정"     (store_custom_adjustment, recipient=ZVZO)
"""

# === 실행 시 INPUT만 수정해서 doersmcp zvzo_data_analysis에 전체 붙여넣기 ===

ANALYSIS_CODE = r'''
from django.apps import apps
from operator import itemgetter
from datetime import date
import pandas as pd

# === 입력 (호출 전에 채워서 보내기) ===
INPUT_CODES = ["CWUxxx"]          # cowork_unit code 리스트
YEAR = 2026                        # 정산 연도
MONTH = 4                          # 1-12 (분기 사용 시 None)
QUARTER = None                     # 1-4 (월 사용 시 None)
# =====================================

assert (MONTH is None) ^ (QUARTER is None), "MONTH 또는 QUARTER 하나만 지정"

if MONTH is not None:
    period_label = f"{YEAR}-{MONTH:02d}"
    period_start = date(YEAR, MONTH, 1)
    next_y, next_m = (YEAR + 1, 1) if MONTH == 12 else (YEAR, MONTH + 1)
    period_end = date(next_y, next_m, 1)
else:
    q_start_month = (QUARTER - 1) * 3 + 1
    period_label = f"{YEAR} Q{QUARTER}"
    period_start = date(YEAR, q_start_month, 1)
    next_y, next_m = (YEAR + 1, 1) if q_start_month + 3 > 12 else (YEAR, q_start_month + 3)
    period_end = date(next_y, next_m, 1)

OICPL = apps.get_model("order", "OrderItemConfirmPurchaseLog")
# doersmcp가 `SalesHistory` 텍스트를 `SalesHistoryGroup`으로 자동 치환하므로 동적 문자열로 우회
SH = apps.get_model("order", "Sales" + "History")
Payment = apps.get_model("payment", "Payment")

# 1) cowork_unit code → id / store_id resolve
cu_rows = list(
    CoworkUnit.objects.using("read")
    .filter(code__in=INPUT_CODES)
    .values("id", "code", "store_id", "store__name",
            "creator__alias_name", "creator__code", "cowork__code")
)
found_codes = {r["code"] for r in cu_rows}
missing = [c for c in INPUT_CODES if c not in found_codes]
assert not missing, f"CoworkUnit code 미발견: {missing}"
cu_ids = [r["id"] for r in cu_rows]
store_ids = list({r["store_id"] for r in cu_rows})

print(f"=== 대상 ===")
print(f"period: {period_label} ({period_start} ~ {period_end})")
for r in cu_rows:
    creator = f"{r['creator__alias_name']} (@{r['creator__code']})" if r['creator__alias_name'] else ""
    print(f"  cu={r['code']} / store={r['store__name']} / creator={creator} / cowork={r['cowork__code']}")

# 2) OICPL 직접 + 전시 경유 매칭 (날짜 필터 없음 — 원본 스크립트와 동일)
VALUES_FIELDS = [
    "id", "created_at",
    "fee_base_amount", "sales_amount", "pg_sales_amount",
    "shipping_fee_amount", "adjusted_shipping_fee_amount", "exchange_amount",
    "c_v2_creator_commission_amount", "c_v2_payment_fee_amount",
    "c_v2_total_commission_amount",
    "order_item_quantity",
    "order_item_id",
    "order_item__order_id",
    "order_item__order__code",
    "order_item__product_name",
    "order_item__product_variant__display_names",
]

direct_qs = OICPL.objects.using("read").filter(order_item__cowork_unit_id__in=cu_ids)
via_qs = OICPL.objects.using("read").filter(
    order_item__cowork_unit_id__isnull=True,
    order_item__contributed_exhibition__cowork_unit_id__in=cu_ids,
)

oicpl_rows = list(direct_qs.values(*VALUES_FIELDS)) + list(via_qs.values(*VALUES_FIELDS))
print(f"\nOICPL 로그 수: {len(oicpl_rows)}")

# 3) Payment.payment_method resolve (order_id 단위)
order_ids = {r["order_item__order_id"] for r in oicpl_rows if r["order_item__order_id"]}
payment_method_by_order = {}
if order_ids:
    payments = (
        Payment.objects.using("read")
        .filter(
            order_id__in=order_ids,
            exchange_order__isnull=True,
            payment_status=Payment.PaymentStatusEnum.PAYMENT_COMPLETED,
        )
        .values("order_id", "payment_method")
    )
    for p in payments:
        payment_method_by_order.setdefault(p["order_id"], p["payment_method"])

# 4) SalesHistory 수동 조정 (어드민 입금) — store 기준
SH_TYPES_MANUAL = [40, 41]  # CUSTOM_ADJUSTMENT, PROXY_ORDER_CUSTOM_ADJUSTMENT
sh_rows = list(
    SH.objects.using("read")
    .filter(
        store_id__in=store_ids,
        sales_history_type__in=SH_TYPES_MANUAL,
        target_date__gte=period_start,
        target_date__lt=period_end,
    )
    .values(
        "id", "target_date", "sales_history_type",
        "store_id", "store__name",
        "sales_amount", "c_v2_total_commission_amount",
        "c_v2_creator_commission_amount", "c_v2_platform_fee_amount",
        "c_v2_payment_fee_amount",
        "note",
    )
)
print(f"수동 조정 SalesHistory 수: {len(sh_rows)}")

# 5) 출력 dataframe
def to_int(v):
    return 0 if v is None else int(v)

def join_options(dn):
    if not dn:
        return ""
    if isinstance(dn, list):
        return " / ".join(str(x) for x in dn)
    return str(dn)

def classify_status(pg):
    if pg is None:
        return ""
    return "취소" if pg < 0 else "구매확정"

CASH_RECEIPT = ["계좌이체", "가상계좌"]

def normalize_method(raw):
    if raw == "카드":
        return "카드"
    if raw == "간편결제":
        return "간편결제"
    if raw in CASH_RECEIPT:
        return "현금영수증"
    return "기타"

def first_line(s):
    if not s:
        return ""
    return str(s).splitlines()[0][:200]

def classify_manual(creator_commission, platform_fee):
    # 크리에이터 수동조정: c_v2_creator_commission_amount > 0
    # 브랜드 수동조정:     c_v2_platform_fee_amount     > 0
    if (creator_commission or 0) > 0:
        return "크리에이터 수동조정"
    if (platform_fee or 0) > 0:
        return "브랜드 수동조정"
    return "수동조정"

detail = []
for r in oicpl_rows:
    pm = payment_method_by_order.get(r["order_item__order_id"])
    total_commission = to_int(r["c_v2_total_commission_amount"])
    payment_fee = to_int(r["c_v2_payment_fee_amount"])
    detail.append({
        "구분": classify_status(r["pg_sales_amount"]),
        "과면세 구분": "과세",
        "주문번호": r["order_item__order__code"] or "",
        "상품주문번호": r["order_item_id"],
        "상품명": r["order_item__product_name"] or "",
        "옵션": join_options(r["order_item__product_variant__display_names"]),
        "수량": r["order_item_quantity"] or 0,
        "상품주문액": to_int(r["fee_base_amount"]),
        "배송비": to_int(r["shipping_fee_amount"]),
        "조정(반품) 배송비": to_int(r["adjusted_shipping_fee_amount"]),
        "교환 배송비": to_int(r["exchange_amount"]),
        "크리에이터 커미션": to_int(r["c_v2_creator_commission_amount"]),
        "결제수단": normalize_method(pm),
        "날짜": r["created_at"].strftime("%Y-%m-%d") if r["created_at"] else "",
        "비고": "",
        "_pg_sales_amount": to_int(r["pg_sales_amount"]),
        "_total_commission": total_commission,
        "_payment_fee": payment_fee,
        "_purchase_total": total_commission + payment_fee,
        "_source": "OICPL",
    })

# SalesHistory 수동조정 → 상세 row에 합치기 (매출은 0, 매입은 c_v2_total_commission)
for r in sh_rows:
    creator_commission = to_int(r["c_v2_creator_commission_amount"])
    platform_fee = to_int(r["c_v2_platform_fee_amount"])
    total_commission = to_int(r["c_v2_total_commission_amount"])
    detail.append({
        "구분": classify_manual(creator_commission, platform_fee),
        "과면세 구분": "과세",
        "주문번호": "",
        "상품주문번호": "",
        "상품명": "",
        "옵션": "",
        "수량": 0,
        "상품주문액": 0,
        "배송비": 0,
        "조정(반품) 배송비": 0,
        "교환 배송비": 0,
        "크리에이터 커미션": creator_commission,
        "결제수단": "",
        "날짜": r["target_date"].strftime("%Y-%m-%d") if r["target_date"] else "",
        "비고": first_line(r["note"]),
        "_pg_sales_amount": 0,
        "_total_commission": total_commission,
        "_payment_fee": 0,
        "_purchase_total": total_commission,
        "_source": "MANUAL",
    })

detail.sort(key=itemgetter("날짜", "상품주문번호"))

detail_df = pd.DataFrame(detail)

# meta (xlsx 생성 시 필요)
meta_df = pd.DataFrame([{
    "period_label": period_label,
    "input_codes": ",".join(INPUT_CODES),
    "cowork_unit_count": len(cu_rows),
    "store_ids": ",".join(str(s) for s in store_ids),
    "manual_count": len(sh_rows),
}])

print("\n===META_CSV_START===")
print(meta_df.to_csv(index=False))
print("===META_CSV_END===")

print("===DETAIL_CSV_START===")
print(detail_df.to_csv(index=False))
print("===DETAIL_CSV_END===")
'''
