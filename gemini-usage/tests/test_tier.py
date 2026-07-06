from gemini_usage.tier import (
    KIND_RPD,
    KIND_RPM,
    KIND_TPM,
    build_tier_report,
    max_limits_for_model,
)


def test_parses_free_tier_rpm_and_infers_free(make_quota_info):
    quotas = [
        make_quota_info(
            "GenerateContentFreeTierRequestsPerMinutePerProjectPerModel",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "1/min/{project}",
            dimension_values=[({"model": "gemini-2.5-flash"}, 10)],
        )
    ]
    report = build_tier_report(quotas, "proj")
    assert report.inferred_tier == "free"
    assert len(report.entries) == 1
    entry = report.entries[0]
    assert entry.tier == "free"
    assert entry.kind == KIND_RPM
    assert entry.model == "gemini-2.5-flash"
    assert entry.value == 10


def test_paid_tier_ranks_above_free(make_quota_info):
    quotas = [
        make_quota_info(
            "FreeTierRPM",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "1/min/{project}",
            dimension_values=[({"model": "m"}, 10)],
        ),
        make_quota_info(
            "Tier1RPM",
            "generativelanguage.googleapis.com/generate_content_tier_1_requests",
            "1/min/{project}",
            dimension_values=[({"model": "m"}, 150)],
        ),
    ]
    report = build_tier_report(quotas, "proj")
    assert report.inferred_tier == "tier_1"


def test_zero_value_tier_not_selected(make_quota_info):
    quotas = [
        make_quota_info(
            "Tier3RPM",
            "generativelanguage.googleapis.com/generate_content_tier_3_requests",
            "1/min/{project}",
            dimension_values=[({"model": "m"}, 0)],  # provisioned but zero -> not active
        ),
        make_quota_info(
            "FreeRPM",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "1/min/{project}",
            dimension_values=[({"model": "m"}, 10)],
        ),
    ]
    report = build_tier_report(quotas, "proj")
    assert report.inferred_tier == "free"


def test_kind_classification_tokens_and_days(make_quota_info):
    quotas = [
        make_quota_info(
            "TPM",
            "generativelanguage.googleapis.com/generate_content_free_tier_input_token_count",
            "1/min/{project}",
            dimension_values=[({}, 250000)],
        ),
        make_quota_info(
            "RPD",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests_per_day",
            "1/day/{project}",
            dimension_values=[({}, 250)],
        ),
    ]
    report = build_tier_report(quotas, "proj")
    kinds = {e.kind for e in report.entries}
    assert KIND_TPM in kinds
    assert KIND_RPD in kinds


def test_non_generate_metrics_filtered_out(make_quota_info):
    quotas = [
        make_quota_info(
            "SomethingElse",
            "generativelanguage.googleapis.com/embeddings_requests",
            "1/min/{project}",
            dimension_values=[({}, 100)],
        )
    ]
    report = build_tier_report(quotas, "proj")
    assert report.entries == []
    assert report.inferred_tier == "unknown"


def test_models_filter_keeps_only_requested(make_quota_info):
    quotas = [
        make_quota_info(
            "FlashRPM",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "1/min/{project}",
            dimension_values=[({"model": "gemini-3.1-flash-lite"}, 60)],
        ),
        make_quota_info(
            "BardRPM",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "1/min/{project}",
            dimension_values=[({"model": "chat-bard"}, 18000)],
        ),
    ]
    report = build_tier_report(quotas, "proj", models=["gemini-3.1-flash-lite"])
    assert {e.model for e in report.entries} == {"gemini-3.1-flash-lite"}
    # Inference still uses the full set (tier is project-global).
    assert report.inferred_tier == "free"


def test_models_filter_boundary_matching(make_quota_info):
    def q(model):
        return make_quota_info(
            "RPM",
            "generativelanguage.googleapis.com/generate_content_free_tier_requests",
            "1/min/{project}",
            dimension_values=[({"model": model}, 60)],
        )

    quotas = [q("gemini-3"), q("gemini-3.1-pro"), q("gemini-3.1-pro-image")]
    # "gemini-3.1-pro-preview" should match base "gemini-3.1-pro" only.
    report = build_tier_report(quotas, "proj", models=["gemini-3.1-pro-preview"])
    assert {e.model for e in report.entries} == {"gemini-3.1-pro"}


def test_max_limits_for_model_takes_highest_and_unlimited(make_quota_info):
    quotas = [
        make_quota_info(
            "t1rpm",
            "generativelanguage.googleapis.com/generate_content_tier_1_requests",
            "1/min/{project}",
            dimension_values=[({"model": "gemini-3.1-pro"}, 25)],
        ),
        make_quota_info(
            "t3rpm",
            "generativelanguage.googleapis.com/generate_content_tier_3_requests",
            "1/min/{project}",
            dimension_values=[({"model": "gemini-3.1-pro"}, 2000)],
        ),
        make_quota_info(
            "t1tpm",
            "generativelanguage.googleapis.com/generate_content_tier_1_input_token_count",
            "1/min/{project}",
            dimension_values=[({"model": "gemini-3.1-pro"}, 5000000)],
        ),
        make_quota_info(
            "t3rpd",
            "generativelanguage.googleapis.com/generate_content_tier_3_requests_per_day",
            "1/day/{project}",
            dimension_values=[({"model": "gemini-3.1-pro"}, -1)],
        ),
    ]
    report = build_tier_report(quotas, "proj")
    # Look up by the user-facing "-preview" id; matches base gemini-3.1-pro.
    limits = max_limits_for_model(report, "gemini-3.1-pro-preview")
    assert limits[KIND_RPM] == 2000  # highest across tiers
    assert limits[KIND_TPM] == 5000000
    assert limits[KIND_RPD] == -1  # unlimited beats finite


def test_quota_without_dimension_infos_yields_none_value(make_quota_info):
    quotas = [
        make_quota_info(
            "NoDims",
            "generativelanguage.googleapis.com/generate_content_requests",
            "1/min/{project}",
        )
    ]
    report = build_tier_report(quotas, "proj")
    assert len(report.entries) == 1
    assert report.entries[0].value is None
