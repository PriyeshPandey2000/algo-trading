"""Corporate-action interface, price views, lineage, coverage/eligibility, guard and the data-integrity gate."""

from india_algo.adjustments.actions import (
    ActionKind,
    CorporateAction,
    CsvActionSource,
    adjust_daily,
    allocate_cost_basis,
)
from india_algo.adjustments.coverage import BlockReason, CoverageRecord, Eligibility, compute_eligibility, load_coverage
from india_algo.adjustments.gate import DataStatus, GateResult, assess_data, banner_for
from india_algo.adjustments.guard import CorporateActionGuard
from india_algo.adjustments.lineage import Continuity, LineageError, LineageLink, LineageMap, load_lineage, stitch
from india_algo.adjustments.verification import (
    EventEvidence,
    VerificationReport,
    load_verification,
    merge_pipeline_verification,
    save_verification,
    verify_all,
    verify_event,
    verify_pipeline,
)
from india_algo.adjustments.views import DividendEntitlement, PriceViews, build_views, point_in_time_views

__all__ = [
    "ActionKind",
    "BlockReason",
    "Continuity",
    "CorporateAction",
    "CorporateActionGuard",
    "CoverageRecord",
    "CsvActionSource",
    "DataStatus",
    "DividendEntitlement",
    "Eligibility",
    "EventEvidence",
    "GateResult",
    "LineageError",
    "LineageLink",
    "LineageMap",
    "PriceViews",
    "VerificationReport",
    "adjust_daily",
    "allocate_cost_basis",
    "assess_data",
    "banner_for",
    "build_views",
    "compute_eligibility",
    "load_coverage",
    "load_lineage",
    "load_verification",
    "merge_pipeline_verification",
    "point_in_time_views",
    "save_verification",
    "stitch",
    "verify_all",
    "verify_event",
    "verify_pipeline",
]
