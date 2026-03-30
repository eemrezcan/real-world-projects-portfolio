from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from pydantic import BaseModel, Field
from uuid import UUID


class DashboardOut(BaseModel):
    summary: dict[str, Any]
    financial_summary: dict[str, Any]
    priority_breakdown: dict[str, Any]
    status_breakdown: dict[str, Any]
    recent_orders: list[dict[str, Any]]
    overdue_list: list[dict[str, Any]]
    today_production: list[dict[str, Any]]


class VolumeReportOut(BaseModel):
    period: str
    data: list[dict[str, Any]]
    totals: dict[str, Any]


class DeliveryTimeOut(BaseModel):
    overall: dict[str, Any]
    breakdown: list[dict[str, Any]]


class DealerPerformanceOut(BaseModel):
    dealers: list[dict[str, Any]]
    ranking: dict[str, Any]


class ProductSalesOut(BaseModel):
    by_system_type: list[dict[str, Any]]
    by_profile: list[dict[str, Any]]
    top_products: list[dict[str, Any]]
    by_direct_products: list[dict[str, Any]] = Field(default_factory=list)
    revenue_distribution: dict[str, Any]
    sales_summary: dict[str, Any] = Field(default_factory=dict)


class SalesOverviewOut(BaseModel):
    total_revenue: Decimal
    system_revenue: Decimal
    product_revenue: Decimal
    other_revenue: Decimal = Decimal("0")
    system_count: int
    product_count: int
    order_count: int
    period: dict[str, Any]


class SystemSalesItemOut(BaseModel):
    system_name: str
    variant_name: str
    total_sold: int
    total_revenue: Decimal
    avg_price: Decimal
    top_dealer: Optional[str] = None


class SystemSalesListOut(BaseModel):
    items: list[SystemSalesItemOut] = Field(default_factory=list)
    total: int
    period: dict[str, Any]


class ProductSalesItemOut(BaseModel):
    product_name: str
    variant_label: Optional[str] = None
    total_sold: Decimal
    unit: str
    total_revenue: Decimal
    avg_price: Decimal
    top_dealer: Optional[str] = None


class ProductSalesListOut(BaseModel):
    items: list[ProductSalesItemOut] = Field(default_factory=list)
    total: int
    period: dict[str, Any]


class StockConsumptionItemOut(BaseModel):
    item_name: str
    item_type: str
    total_consumed: Decimal
    unit: str
    by_system_optimization: Decimal
    by_direct_product_sale: Decimal
    by_manual_adjust: Decimal


class StockConsumptionOut(BaseModel):
    items: list[StockConsumptionItemOut] = Field(default_factory=list)
    total: int
    period: dict[str, Any]


class WasteItemOut(BaseModel):
    material_name: str
    optimization_input: Decimal
    optimization_output: Decimal
    waste_qty: Decimal
    waste_percentage: Decimal
    source: str = "system_optimization"


class WasteReportOut(BaseModel):
    items: list[WasteItemOut] = Field(default_factory=list)
    total: int
    total_waste_value: Decimal
    unallocated_material_waste_value: Decimal = Decimal("0")
    period: dict[str, Any]


class DealerBehaviorItemOut(BaseModel):
    dealer_name: str
    dealer_id: UUID
    total_orders: int
    system_only_orders: int
    product_only_orders: int
    mixed_orders: int
    system_revenue: Decimal
    product_revenue: Decimal
    total_revenue: Decimal
    avg_order_value: Decimal
    system_revenue_ratio: Decimal


class DealerBehaviorOut(BaseModel):
    items: list[DealerBehaviorItemOut] = Field(default_factory=list)
    total: int
    period: dict[str, Any]


class StockDiscrepancyItemOut(BaseModel):
    item_name: str
    expected_qty: Decimal
    actual_qty: Decimal
    discrepancy: Decimal
    discrepancy_source: str
    possible_cause: str


class StockDiscrepancyOut(BaseModel):
    items: list[StockDiscrepancyItemOut] = Field(default_factory=list)
    total: int
    period: dict[str, Any]


class BacklogOut(BaseModel):
    total_open_orders: int
    total_open_value: Decimal
    orders: list[dict[str, Any]]
    by_priority: dict[str, Any]


class CustomerOrderHistoryOut(BaseModel):
    customer: dict[str, Any]
    summary: dict[str, Any]
    orders: list[dict[str, Any]]
    status_breakdown: dict[str, Any]
