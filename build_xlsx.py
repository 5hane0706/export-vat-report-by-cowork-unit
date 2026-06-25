"""
doersmcp 결과 CSV(detail/meta) → xlsx 3시트 리포트 빌드

원본: store/management/commands/export_vat_report_by_cowork_unit.py 의 _build_summary/_build_purchase/_build_detail

상세 시트는 OICPL 로그 + 수동조정 SalesHistory를 같은 row 스키마로 묶어서 보여준다.
구분 컬럼이 "구매확정"/"취소"이면 OICPL, "크리에이터 수동조정"/"브랜드 수동조정"이면 수동조정.

집계식:
  매출 = Σ(상품주문액 + 배송비 + 조정(반품) 배송비 + 교환 배송비)
       (수동조정은 모두 0이라 자연스럽게 0 기여)
  매입 = Σ(_purchase_total)
       OICPL:  _total_commission + _payment_fee
       MANUAL: c_v2_total_commission_amount

분할:
  공급가액 = round(total / 1.1)
  부가세  = total - 공급가액
  결제수단 4분류 매출: 카드 / 간편결제 / 현금영수증 / 기타

Usage:
    python build_xlsx.py \\
        --detail-csv /tmp/detail.csv \\
        --meta-csv /tmp/meta.csv \\
        --output /tmp/vat_report.xlsx
"""

from __future__ import annotations

import argparse
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

_VAT = Decimal("1.1")
_INTERNAL_COLS = ("_pg_sales_amount", "_total_commission", "_payment_fee", "_purchase_total", "_source")


def split_vat(total: int) -> tuple[int, int]:
    t = Decimal(total)
    supply = (t / _VAT).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(supply), int(t - supply)


def build_summary(detail_df: pd.DataFrame, period_label: str) -> pd.DataFrame:
    if detail_df.empty:
        매출_total = 0
        카드 = 간편 = 현금 = 기타 = 0
        총수량 = 0
    else:
        detail_df = detail_df.copy()
        detail_df["__매출__"] = (
            detail_df["상품주문액"].fillna(0).astype(int)
            + detail_df["배송비"].fillna(0).astype(int)
            + detail_df["조정(반품) 배송비"].fillna(0).astype(int)
            + detail_df["교환 배송비"].fillna(0).astype(int)
        )
        매출_total = int(detail_df["__매출__"].sum())
        총수량 = int(detail_df["수량"].fillna(0).astype(int).sum())

        method = detail_df["결제수단"].fillna("기타")
        카드 = int(detail_df.loc[method == "카드", "__매출__"].sum())
        간편 = int(detail_df.loc[method == "간편결제", "__매출__"].sum())
        현금 = int(detail_df.loc[method == "현금영수증", "__매출__"].sum())
        기타 = int(detail_df.loc[~method.isin(["카드", "간편결제", "현금영수증"]), "__매출__"].sum())

    supply, vat = split_vat(매출_total)
    return pd.DataFrame([{
        "정산월": period_label,
        "총 수량": 총수량,
        "매출 합계": 매출_total,
        "매출 공급가액": supply,
        "매출 부가세": vat,
        "카드_매출": 카드,
        "간편결제_매출": 간편,
        "현금영수증_매출": 현금,
        "기타_매출": 기타,
    }])


def build_purchase(detail_df: pd.DataFrame, period_label: str) -> pd.DataFrame:
    if detail_df.empty or "_purchase_total" not in detail_df.columns:
        total_purchase = 0
    else:
        total_purchase = int(detail_df["_purchase_total"].fillna(0).astype(int).sum())

    total_supply, total_vat = split_vat(total_purchase)
    return pd.DataFrame([{
        "정산월": period_label,
        "매입 합계 (VAT 포함)": total_purchase,
        "매입 공급가액": total_supply,
        "매입 부가세": total_vat,
    }])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--detail-csv", required=True)
    ap.add_argument("--meta-csv", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    detail_df = pd.read_csv(args.detail_csv) if Path(args.detail_csv).stat().st_size > 0 else pd.DataFrame()
    meta_df = pd.read_csv(args.meta_csv)
    period_label = str(meta_df.iloc[0]["period_label"])

    summary_df = build_summary(detail_df, period_label)
    purchase_df = build_purchase(detail_df, period_label)

    detail_out = detail_df.drop(
        columns=[c for c in _INTERNAL_COLS if c in detail_df.columns],
        errors="ignore",
    )

    out = Path(args.output).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        summary_df.to_excel(writer, sheet_name="매출_요약", index=False)
        purchase_df.to_excel(writer, sheet_name="매입_요약", index=False)
        detail_out.to_excel(writer, sheet_name="상세", index=False)

    manual_count = 0
    if "_source" in detail_df.columns:
        manual_count = int((detail_df["_source"] == "MANUAL").sum())

    print(f"saved: {out}")
    print(f"  매출_요약: {len(summary_df)} rows")
    print(f"  매입_요약: {len(purchase_df)} rows")
    print(f"  상세:     {len(detail_out)} rows (수동조정 {manual_count}건 포함)")


if __name__ == "__main__":
    main()
