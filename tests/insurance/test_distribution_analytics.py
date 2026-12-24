"""Tests for the insurance distribution analytics block."""

import pytest

from app.blocks.distribution_analytics import DistributionAnalyticsBlock


@pytest.fixture
def analytics_block():
    return DistributionAnalyticsBlock()


@pytest.mark.asyncio
async def test_distribution_analytics_summary_benchmark_and_trend(analytics_block):
    records = [
        {
            "policy_no": "POL-1001",
            "producer_code": "BRK-NY-01",
            "period": "2026-01",
            "premium": 120000,
            "channel": "broker",
            "commission": 14400,
            "expiring_premium": 100000,
            "renewal_premium": 120000,
        },
        {
            "policy_no": "POL-1002",
            "producer_code": "MGA-CA-09",
            "period": "2026-01",
            "premium": 80000,
            "channel": "mga",
            "commission": 12000,
            "expiring_premium": 100000,
            "renewal_premium": 80000,
        },
        {
            "policy_no": "POL-1001",
            "producer_code": "BRK-NY-01",
            "period": "2026-02",
            "premium": 130000,
            "channel": "broker",
            "commission": 15600,
        },
    ]

    summary = await analytics_block.process({"normalized_records": records}, {"action": "summary"})

    assert summary["status"] == "success"
    assert summary["metrics"]["total_gwp"] == 330000.0
    assert summary["metrics"]["gwp_by_channel"] == {
        "broker": 250000.0,
        "mga": 80000.0,
    }
    assert summary["metrics"]["commission_ratio"] == 0.1273
    assert summary["metrics"]["producer_productivity"]["average_gwp_per_producer"] == 165000.0
    assert summary["metrics"]["retention_proxy"] == {
        "value": 1.0,
        "basis": "renewal_premium_over_expiring_premium",
    }

    benchmark = await analytics_block.process(
        {"normalized_records": records, "benchmarks": {"commission_ratio": 0.12, "retention_proxy": 0.9}},
        {"action": "benchmark"},
    )
    assert benchmark["comparisons"]["commission_ratio"]["delta"] == 0.0073
    assert benchmark["comparisons"]["retention_proxy"]["meets_benchmark"] is True

    trend = await analytics_block.process({"normalized_records": records}, {"action": "trend"})
    assert [item["period"] for item in trend["series"]] == ["2026-01", "2026-02"]
    assert trend["trend"]["gwp_change"] == -70000.0
    assert trend["trend"]["gwp_direction"] == "down"
