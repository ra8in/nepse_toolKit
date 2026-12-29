"""Core NEPSE financial calculations, validation schemas, and fee schedule."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FACE_VALUE = Decimal("100.00")
MIN_COMMISSION = Decimal("10.00")
SEBON_FEE_RATE = Decimal("0.00015")  # 0.015%
DP_CHARGE = Decimal("25.00")
INDIVIDUAL_SHORT_CGT = Decimal("0.05")    # <= 365 days
INDIVIDUAL_LONG_CGT = Decimal("0.0375")  # > 365 days
INSTITUTIONAL_CGT = Decimal("0.10")      # 10%
SHORT_TERM_DAYS_LIMIT = 365
DIVIDEND_TAX_RATE = Decimal("0.05")      # 5%

# Each tuple: (upper_bound_inclusive_or_None, rate_decimal, human_label)
COMMISSION_SLABS: tuple[tuple[Decimal | None, Decimal, str], ...] = (
    (Decimal("50000"), Decimal("0.0036"), "Up to Rs 50,000"),
    (Decimal("500000"), Decimal("0.0033"), "Rs 50,001 - Rs 5,00,000"),
    (Decimal("2000000"), Decimal("0.0031"), "Rs 5,00,001 - Rs 20,00,000"),
    (Decimal("10000000"), Decimal("0.0027"), "Rs 20,00,001 - Rs 1,00,00,000"),
    (None, Decimal("0.0024"), "Above Rs 1,00,00,000"),
)

MAX_SHARES = 1_000_000_000
MAX_MONEY = Decimal("100000000000")
MAX_PCT = Decimal("100000")
MAX_AVG_ROWS = 50


def round_money(value: Decimal) -> Decimal:
    """Round a monetary value to 2 decimal places (paisa) using half-up rounding."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def ceil_money(value: Decimal) -> Decimal:
    """Round a monetary value up to the nearest paisa (0.01)."""
    return value.quantize(Decimal("0.01"), rounding=ROUND_CEILING)


def round_qty(value: Decimal) -> Decimal:
    """Round a fractional share quantity to 4 decimal places."""
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _parse_whole_int(
    value: Any,
    field_label: str,
    minimum: int,
    maximum: int,
) -> int:
    """Parse strict whole integer inputs while rejecting booleans, NaNs, and decimals."""
    if isinstance(value, bool):
        raise ValueError(f"{field_label} must be a whole number.")

    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{field_label} must be a whole number (no decimals).")
        parsed = int(value)
    elif isinstance(value, str):
        stripped = value.strip().replace(",", "")
        if not stripped:
            raise ValueError(f"{field_label} is required.")
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise ValueError(f"{field_label} must be a valid whole number.") from exc
        if not dec.is_finite() or dec != dec.to_integral_value():
            raise ValueError(f"{field_label} must be a whole number (no decimals).")
        parsed = int(dec)
    elif isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise ValueError(f"{field_label} must be a whole number (no decimals).")
        parsed = int(value)
    else:
        raise ValueError(f"{field_label} must be a whole number.")

    if parsed < minimum:
        if minimum == 0:
            raise ValueError(f"{field_label} cannot be negative.")
        raise ValueError(f"{field_label} must be at least {minimum}.")
    if parsed > maximum:
        raise ValueError(f"{field_label} cannot exceed {maximum:,}.")
    return parsed


def _parse_decimal(
    value: Any,
    field_label: str,
    allow_zero: bool,
    maximum: Decimal,
) -> Decimal:
    """Parse finite numeric input into Decimal with friendly domain errors."""
    if isinstance(value, bool):
        raise ValueError(f"{field_label} must be a valid number.")

    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            raise ValueError(f"{field_label} is required.")
        raw = cleaned
    else:
        raw = value

    try:
        dec = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field_label} must be a valid number.") from exc

    if not dec.is_finite():
        raise ValueError(f"{field_label} must be a finite number.")
    if allow_zero:
        if dec < 0:
            raise ValueError(f"{field_label} cannot be negative.")
    else:
        if dec <= 0:
            raise ValueError(f"{field_label} must be greater than 0.")
    if dec > maximum:
        raise ValueError(f"{field_label} is too large.")
    return dec


def get_commission_slab(amount: Decimal) -> tuple[Decimal, str]:
    """Return the (rate, slab_label) matching the whole transaction amount."""
    for upper, rate, label in COMMISSION_SLABS:
        if upper is None or amount <= upper:
            return rate, label
    return COMMISSION_SLABS[-1][1], COMMISSION_SLABS[-1][2]


def calculate_leg_charges(amount: Decimal) -> dict[str, Any]:
    """Compute broker commission, SEBON fee, DP charge, and slab rate for one trade leg."""
    rate, slab_label = get_commission_slab(amount)
    raw_commission = round_money(amount * rate)
    commission = max(MIN_COMMISSION, raw_commission)
    min_commission_applied = raw_commission < MIN_COMMISSION
    sebon_fee = round_money(amount * SEBON_FEE_RATE)
    dp_charge = DP_CHARGE
    total_charges = commission + sebon_fee + dp_charge
    return {
        "amount": round_money(amount),
        "commission_rate_pct": float(round_money(rate * Decimal("100"))),
        "commission_slab": slab_label,
        "min_commission_applied": min_commission_applied,
        "broker_commission": commission,
        "sebon_fee": sebon_fee,
        "dp_charge": dp_charge,
        "total_charges": total_charges,
    }


def _sell_net_before_cgt(shares: int, sell_price: Decimal) -> Decimal:
    """Return gross sell receivable (before CGT) for a specific per-share sell price."""
    sell_amount = Decimal(shares) * sell_price
    charges = calculate_leg_charges(sell_amount)
    return round_money(sell_amount) - charges["total_charges"]


def calculate_break_even_price(shares: int, total_buy_cost: Decimal) -> Decimal:
    """Find the lowest paisa-rounded sell price per share yielding net profit >= 0."""
    shares_dec = Decimal(shares)
    candidates: list[Decimal] = []

    need_min_comm = total_buy_cost + DP_CHARGE + MIN_COMMISSION
    s_min_comm = need_min_comm / (Decimal("1") - SEBON_FEE_RATE)
    candidates.append(ceil_money(s_min_comm / shares_dec))

    need_slab = total_buy_cost + DP_CHARGE
    for upper, rate, _ in COMMISSION_SLABS:
        s_slab = need_slab / (Decimal("1") - rate - SEBON_FEE_RATE)
        candidates.append(ceil_money(s_slab / shares_dec))
        if upper is not None:
            s_threshold = upper + Decimal("0.01")
            candidates.append(ceil_money(s_threshold / shares_dec))

    valid_prices: list[Decimal] = []
    for candidate in candidates:
        price = max(Decimal("0.01"), candidate)
        for _ in range(5):
            if _sell_net_before_cgt(shares, price) >= total_buy_cost:
                for _ in range(5):
                    if price > Decimal("0.01") and _sell_net_before_cgt(shares, price - Decimal("0.01")) >= total_buy_cost:
                        price -= Decimal("0.01")
                    else:
                        break
                valid_prices.append(price)
                break
            price += Decimal("0.01")

    if valid_prices:
        return min(valid_prices)

    low = Decimal("0.01")
    high = max(Decimal("1.00"), ceil_money((total_buy_cost * Decimal("2") + DP_CHARGE + MIN_COMMISSION) / shares_dec))
    while _sell_net_before_cgt(shares, high) < total_buy_cost:
        high *= Decimal("2")
    while low < high:
        mid = ((low + high) / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if mid == high:
            mid = high - Decimal("0.01")
        if _sell_net_before_cgt(shares, mid) >= total_buy_cost:
            high = mid
        else:
            low = mid + Decimal("0.01")
    return high


# --- 1. BUY / SELL CALCULATOR ---


class BuySellRequest(BaseModel):
    """Input payload for Buy / Sell NEPSE trade calculation."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["buy", "sell"]
    qty: int
    price: Decimal
    is_wacc_entry: bool = False
    purchase_price: Decimal | None = None
    investor_type: Literal["individual", "institutional"] = "individual"
    holding_period: Literal["short", "long"] = "short"

    @field_validator("qty", mode="before")
    @classmethod
    def validate_qty(cls, v: Any) -> int:
        return _parse_whole_int(v, "Quantity", minimum=1, maximum=MAX_SHARES)

    @field_validator("price", mode="before")
    @classmethod
    def validate_price(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Price", allow_zero=False, maximum=MAX_MONEY)

    @field_validator("purchase_price", mode="before")
    @classmethod
    def validate_purchase_price(cls, v: Any) -> Decimal | None:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return _parse_decimal(v, "Purchase price / WACC", allow_zero=False, maximum=MAX_MONEY)

    @model_validator(mode="after")
    def ensure_sell_has_cost_basis(self) -> "BuySellRequest":
        if self.mode == "sell" and self.purchase_price is None:
            label = "Your WACC" if self.is_wacc_entry else "Original buy price"
            raise ValueError(f"{label} is required in Sell mode.")
        return self


class BuySellResponse(BaseModel):
    """Output payload for Buy / Sell calculation."""

    mode: Literal["buy", "sell"]
    qty: int
    price: float
    share_amount: float
    commission: float
    commission_rate_pct: float
    commission_slab: str
    min_commission_applied: bool
    sebon_fee: float
    dp_fee: float
    total_charges: float
    # Buy mode fields
    total_cost: float | None = None
    effective_price: float | None = None
    # Sell mode fields
    is_wacc_entry: bool | None = None
    purchase_price: float | None = None
    total_cost_basis: float | None = None
    net_selling_amount: float | None = None
    gross_profit: float | None = None
    investor_type: str | None = None
    holding_period: str | None = None
    cgt_rate_pct: float | None = None
    cgt: float | None = None
    net_receivable: float | None = None
    net_profit: float | None = None
    is_profit: bool | None = None
    return_pct: float | None = None
    return_per_share: float | None = None
    break_even_price: float | None = None


def calculate_buy_sell(req: BuySellRequest) -> BuySellResponse:
    """Compute NEPSE Buy total cost or Sell net receivable, CGT, profit, and break-even."""
    qty_dec = Decimal(req.qty)
    share_amount = qty_dec * req.price
    leg = calculate_leg_charges(share_amount)

    if req.mode == "buy":
        total_cost = leg["amount"] + leg["total_charges"]
        effective_price = round_money(total_cost / qty_dec)
        return BuySellResponse(
            mode="buy",
            qty=req.qty,
            price=float(round_money(req.price)),
            share_amount=float(leg["amount"]),
            commission=float(leg["broker_commission"]),
            commission_rate_pct=leg["commission_rate_pct"],
            commission_slab=leg["commission_slab"],
            min_commission_applied=leg["min_commission_applied"],
            sebon_fee=float(leg["sebon_fee"]),
            dp_fee=float(leg["dp_charge"]),
            total_charges=float(leg["total_charges"]),
            total_cost=float(total_cost),
            effective_price=float(effective_price),
        )

    assert req.purchase_price is not None
    if req.is_wacc_entry:
        total_cost_basis = round_money(req.purchase_price * qty_dec)
    else:
        buy_leg = calculate_leg_charges(req.purchase_price * qty_dec)
        total_cost_basis = buy_leg["amount"] + buy_leg["total_charges"]

    net_selling_amount = leg["amount"] - leg["total_charges"]
    gross_profit = net_selling_amount - total_cost_basis

    if req.investor_type == "institutional":
        cgt_rate = INSTITUTIONAL_CGT
        period_label = "Institutional (10%)"
    elif req.holding_period == "long":
        cgt_rate = INDIVIDUAL_LONG_CGT
        period_label = "Long-term (> 365 days)"
    else:
        cgt_rate = INDIVIDUAL_SHORT_CGT
        period_label = "Short-term (≤ 365 days)"

    cgt = round_money(gross_profit * cgt_rate) if gross_profit > 0 else Decimal("0.00")
    net_receivable = net_selling_amount - cgt
    net_profit = net_receivable - total_cost_basis
    return_pct = round_money((net_profit / total_cost_basis) * Decimal("100"))
    return_per_share = round_money(net_receivable / qty_dec)
    break_even = calculate_break_even_price(req.qty, total_cost_basis)

    return BuySellResponse(
        mode="sell",
        qty=req.qty,
        price=float(round_money(req.price)),
        share_amount=float(leg["amount"]),
        commission=float(leg["broker_commission"]),
        commission_rate_pct=leg["commission_rate_pct"],
        commission_slab=leg["commission_slab"],
        min_commission_applied=leg["min_commission_applied"],
        sebon_fee=float(leg["sebon_fee"]),
        dp_fee=float(leg["dp_charge"]),
        total_charges=float(leg["total_charges"]),
        is_wacc_entry=req.is_wacc_entry,
        purchase_price=float(round_money(req.purchase_price)),
        total_cost_basis=float(total_cost_basis),
        net_selling_amount=float(net_selling_amount),
        gross_profit=float(gross_profit),
        investor_type=req.investor_type,
        holding_period=period_label,
        cgt_rate_pct=float(round_money(cgt_rate * Decimal("100"))),
        cgt=float(cgt),
        net_receivable=float(net_receivable),
        net_profit=float(net_profit),
        is_profit=net_profit >= 0,
        return_pct=float(return_pct),
        return_per_share=float(return_per_share),
        break_even_price=float(break_even),
    )


# --- 2. PRICE ADJUSTMENT CALCULATOR (BONUS OR RIGHT SEPARATELY) ---


class AdjustmentRequest(BaseModel):
    """Input payload for separate Bonus or Right Share book-closure price adjustment."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["bonus", "right"]
    ltp: Decimal
    percent: Decimal
    paid_up: Decimal = Field(default=Decimal("100"))

    @field_validator("ltp", mode="before")
    @classmethod
    def validate_ltp(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Market price (LTP)", allow_zero=False, maximum=MAX_MONEY)

    @field_validator("percent", mode="before")
    @classmethod
    def validate_percent(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Percentage", allow_zero=True, maximum=MAX_PCT)

    @field_validator("paid_up", mode="before")
    @classmethod
    def validate_paid_up(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Paid-up value", allow_zero=False, maximum=MAX_MONEY)


class AdjustmentResponse(BaseModel):
    """Output payload for Price Adjustment calculator."""

    type: Literal["bonus", "right"]
    ltp: float
    percent: float
    paid_up: float
    adjusted_price: float
    price_change: float
    price_change_pct: float


def calculate_adjustment(req: AdjustmentRequest) -> AdjustmentResponse:
    """Calculate NEPSE book-closure adjusted price for either Bonus OR Right share."""
    ratio = req.percent / Decimal("100")
    if req.type == "bonus":
        adjusted = round_money(req.ltp / (Decimal("1") + ratio))
    else:
        adjusted = round_money((req.ltp + req.paid_up * ratio) / (Decimal("1") + ratio))

    price_change = adjusted - round_money(req.ltp)
    price_change_pct = round_money((price_change / req.ltp) * Decimal("100"))

    return AdjustmentResponse(
        type=req.type,
        ltp=float(round_money(req.ltp)),
        percent=float(round_qty(req.percent)),
        paid_up=float(round_money(req.paid_up)),
        adjusted_price=float(adjusted),
        price_change=float(price_change),
        price_change_pct=float(price_change_pct),
    )


# --- 3. DIVIDEND & RIGHT SHARE CALCULATOR ---


class DividendRequest(BaseModel):
    """Input payload for NEPSE Dividend, Right Share & Tax calculator."""

    model_config = ConfigDict(extra="forbid")

    qty: int
    bonus_percent: Decimal = Field(default=Decimal("0"))
    cash_percent: Decimal = Field(default=Decimal("0"))
    right_percent: Decimal = Field(default=Decimal("0"))
    face_value: Decimal = Field(default=Decimal("100"))

    @field_validator("qty", mode="before")
    @classmethod
    def validate_qty(cls, v: Any) -> int:
        return _parse_whole_int(v, "Quantity held", minimum=1, maximum=MAX_SHARES)

    @field_validator("bonus_percent", mode="before")
    @classmethod
    def validate_bonus_percent(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Bonus share %", allow_zero=True, maximum=MAX_PCT)

    @field_validator("cash_percent", mode="before")
    @classmethod
    def validate_cash_percent(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Cash dividend %", allow_zero=True, maximum=MAX_PCT)

    @field_validator("right_percent", mode="before")
    @classmethod
    def validate_right_percent(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Right share %", allow_zero=True, maximum=MAX_PCT)

    @field_validator("face_value", mode="before")
    @classmethod
    def validate_face_value(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Face value", allow_zero=False, maximum=MAX_MONEY)


class DividendResponse(BaseModel):
    """Output payload for NEPSE Dividend, Right Share & Tax calculator."""

    qty: int
    bonus_percent: float
    cash_percent: float
    right_percent: float = 0.0
    face_value: float
    bonus_units: float
    whole_bonus_units: int
    fractional_bonus_units: float
    right_units: float = 0.0
    whole_right_units: int = 0
    fractional_right_units: float = 0.0
    right_shares_cost: float = 0.0
    total_shares_after: int = 0
    gross_cash: float
    tax_on_cash: float
    tax_on_bonus: float
    total_tax: float
    net_cash_receivable: float
    payable_by_user: float
    net_cash_after_right: float = 0.0
    total_cash_payable_with_right: float = 0.0


def calculate_dividend(req: DividendRequest) -> DividendResponse:
    """Calculate bonus shares, cash dividend, 5% tax, and eligible right-share entitlement/cost."""
    qty = req.qty
    qty_dec = Decimal(qty)

    bonus_units_exact = qty_dec * (req.bonus_percent / Decimal("100"))
    whole_bonus = int(bonus_units_exact)
    fractional_bonus = bonus_units_exact - Decimal(whole_bonus)

    # NEPSE/SEBON rule: right shares are allotted in whole units only (no fractional right application).
    right_units_exact = qty_dec * (req.right_percent / Decimal("100"))
    whole_right = int(right_units_exact)
    fractional_right = right_units_exact - Decimal(whole_right)
    right_shares_cost = round_money(Decimal(whole_right) * req.face_value)

    gross_cash = round_money(qty_dec * req.face_value * (req.cash_percent / Decimal("100")))
    tax_on_cash = round_money(gross_cash * DIVIDEND_TAX_RATE)
    tax_on_bonus = round_money(bonus_units_exact * req.face_value * DIVIDEND_TAX_RATE)
    total_tax = tax_on_cash + tax_on_bonus

    net_balance = gross_cash - total_tax
    net_cash_receivable = max(Decimal("0.00"), net_balance)
    payable_by_user = max(Decimal("0.00"), -net_balance)

    net_after_right_balance = net_balance - right_shares_cost
    net_cash_after_right = max(Decimal("0.00"), net_after_right_balance)
    total_cash_payable_with_right = max(Decimal("0.00"), -net_after_right_balance)
    total_shares_after = qty + whole_bonus + whole_right

    return DividendResponse(
        qty=qty,
        bonus_percent=float(round_qty(req.bonus_percent)),
        cash_percent=float(round_qty(req.cash_percent)),
        right_percent=float(round_qty(req.right_percent)),
        face_value=float(round_money(req.face_value)),
        bonus_units=float(round_qty(bonus_units_exact)),
        whole_bonus_units=whole_bonus,
        fractional_bonus_units=float(round_qty(fractional_bonus)),
        right_units=float(round_qty(right_units_exact)),
        whole_right_units=whole_right,
        fractional_right_units=float(round_qty(fractional_right)),
        right_shares_cost=float(right_shares_cost),
        total_shares_after=total_shares_after,
        gross_cash=float(gross_cash),
        tax_on_cash=float(tax_on_cash),
        tax_on_bonus=float(tax_on_bonus),
        total_tax=float(total_tax),
        net_cash_receivable=float(net_cash_receivable),
        payable_by_user=float(payable_by_user),
        net_cash_after_right=float(net_cash_after_right),
        total_cash_payable_with_right=float(total_cash_payable_with_right),
    )


# --- 4. SHARE AVERAGING (WACC) CALCULATOR ---


class AveragingRow(BaseModel):
    """One holding or purchase lot row in Share Averaging."""

    model_config = ConfigDict(extra="forbid")

    qty: int
    price: Decimal
    lot_type: Literal["buy", "par"] = "buy"

    @field_validator("qty", mode="before")
    @classmethod
    def validate_qty(cls, v: Any) -> int:
        return _parse_whole_int(v, "Quantity", minimum=1, maximum=MAX_SHARES)

    @field_validator("price", mode="before")
    @classmethod
    def validate_price(cls, v: Any) -> Decimal:
        return _parse_decimal(v, "Price", allow_zero=False, maximum=MAX_MONEY)


class AveragingRequest(BaseModel):
    """Input payload for multi-lot Share Averaging (WACC)."""

    model_config = ConfigDict(extra="forbid")

    rows: list[AveragingRow] = Field(min_length=1, max_length=MAX_AVG_ROWS)


class AveragingRowResult(BaseModel):
    """Calculated cost breakdown for one lot row."""

    qty: int
    price: float
    lot_type: Literal["buy", "par"]
    share_amount: float
    fees: float
    total_cost: float


class AveragingResponse(BaseModel):
    """Output payload for Share Averaging (WACC)."""

    total_qty: int
    total_investment: float
    average_wacc: float
    rows: list[AveragingRowResult]


def calculate_averaging(req: AveragingRequest) -> AveragingResponse:
    """Compute weighted average cost (WACC) across secondary buys and par/bonus/right lots."""
    total_qty = 0
    total_investment = Decimal("0.00")
    processed_rows: list[AveragingRowResult] = []

    for row in req.rows:
        qty_dec = Decimal(row.qty)
        if row.lot_type == "buy":
            leg = calculate_leg_charges(qty_dec * row.price)
            share_amount = leg["amount"]
            fees = leg["total_charges"]
            cost = share_amount + fees
        else:
            share_amount = round_money(qty_dec * row.price)
            fees = Decimal("0.00")
            cost = share_amount

        total_qty += row.qty
        total_investment += cost
        processed_rows.append(
            AveragingRowResult(
                qty=row.qty,
                price=float(round_money(row.price)),
                lot_type=row.lot_type,
                share_amount=float(share_amount),
                fees=float(fees),
                total_cost=float(cost),
            )
        )

    average_wacc = round_money(total_investment / Decimal(total_qty))
    return AveragingResponse(
        total_qty=total_qty,
        total_investment=float(total_investment),
        average_wacc=float(average_wacc),
        rows=processed_rows,
    )


def get_rates_metadata() -> dict[str, Any]:
    """Return authoritative rates and calculation rules used by the backend."""
    return {
        "currency": "NPR",
        "face_value": float(FACE_VALUE),
        "minimum_commission": float(MIN_COMMISSION),
        "sebon_fee_pct": float(round_qty(SEBON_FEE_RATE * Decimal("100"))),
        "dp_charge_per_leg": float(DP_CHARGE),
        "commission_slabs": [
            {
                "range": label,
                "max_amount": float(upper) if upper is not None else None,
                "rate_pct": float(round_money(rate * Decimal("100"))),
            }
            for upper, rate, label in COMMISSION_SLABS
        ],
        "capital_gains_tax": {
            "short_term_days_max": SHORT_TERM_DAYS_LIMIT,
            "short_term_rate_pct": float(round_money(INDIVIDUAL_SHORT_CGT * Decimal("100"))),
            "long_term_rate_pct": float(round_money(INDIVIDUAL_LONG_CGT * Decimal("100"))),
            "institutional_rate_pct": float(round_money(INSTITUTIONAL_CGT * Decimal("100"))),
            "note": "Applied only on net profit.",
        },
        "dividend_tax_pct": float(round_money(DIVIDEND_TAX_RATE * Decimal("100"))),
        "notes": [
            "Broker commission applies to the whole trade amount at the matching slab rate (minimum Rs 10).",
            "SEBON fee (0.015%) and DP charge (Rs 25) apply on both buy and sell trades.",
            "Individual CGT is 5% for short-term (≤ 365 days) and 3.75% for long-term (> 365 days); institutional CGT is 10%.",
            "Dividend tax (5%) applies to cash dividend and bonus shares at the company's face value (typically Rs 100).",
            "Price adjustments for Bonus Share and Right Share are calculated separately.",
            "Results are estimates, not investment advice. Confirm rates with your broker or official SEBON/CDSC notices.",
        ],
    }
