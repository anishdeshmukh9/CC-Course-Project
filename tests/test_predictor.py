"""Unit tests for ScaleMind predictor logic (no GitHub network calls)."""

from __future__ import annotations

import scale_predictor as sm


def test_ec2_profile_small_is_free_tier_path():
    p = sm.ec2_profile_for_tier("small")
    assert p.instance_type == "t3.micro"
    assert p.free_tier_typical is True
    assert p.asg_desired_capacity == 1


def test_ec2_profile_medium_and_large():
    m = sm.ec2_profile_for_tier("medium")
    assert m.instance_type == "c6i.xlarge"
    assert m.free_tier_typical is False
    lg = sm.ec2_profile_for_tier("large")
    assert lg.instance_type == "c6i.2xlarge"
    assert lg.asg_desired_capacity == 2


def test_predict_without_history_is_regression_only():
    sig = sm.RepoSignals(
        owner="o",
        repo="r",
        size_kb=500,
        default_branch="main",
        file_count=100,
        test_file_count=10,
        tree_truncated=False,
        recent_run_durations_sec=[],
    )
    minutes, notes = sm.predict(sig)
    assert minutes >= 1.0
    assert "history_unavailable" in notes


def test_predict_blends_when_history_exists():
    sig = sm.RepoSignals(
        owner="o",
        repo="r",
        size_kb=500,
        default_branch="main",
        file_count=100,
        test_file_count=10,
        tree_truncated=False,
        recent_run_durations_sec=[120.0, 180.0, 240.0],
    )
    minutes, notes = sm.predict(sig)
    assert minutes >= 1.0
    assert "blended" in notes


def test_decide_small_tier_light_repo():
    sig = sm.RepoSignals(
        owner="o",
        repo="r",
        size_kb=400,
        default_branch="main",
        file_count=50,
        test_file_count=5,
        tree_truncated=False,
        recent_run_durations_sec=[],
    )
    pred, _ = sm.predict(sig)
    result = sm.decide(pred, sig)
    assert result.runner_tier == "small"
    assert result.ec2.instance_type == "t3.micro"
    assert result.runs_on == "ubuntu-latest"


def test_is_test_path_heuristic():
    assert sm._is_test_blob_path("tests/test_foo.py") is True
    assert sm._is_test_blob_path("src/main.py") is False
    assert sm._is_test_blob_path("pkg/spec/helper.spec.ts") is True
