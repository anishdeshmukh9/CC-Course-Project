#!/usr/bin/env python3
"""
ScaleMind – AI-Driven CI/CD Auto-Scaling System (predictor)

This module implements a *stateless* workload estimator for GitHub Actions.
It uses only the GitHub REST API (via ``requests``) — no database, no local
persistence — aligning with ephemeral CI semantics.

Cloud model (IaaS) – why this matters
-------------------------------------
Infrastructure as a Service (IaaS) exposes virtual machines, networks, and
block storage as programmable resources. In GitHub Actions, each job runs on
a *fresh* compute instance (conceptually a short-lived VM) from a pool managed
by GitHub (or your own self-hosted runners). The predictor does not provision
VMs directly; instead it emits a **resource tier** that your pipeline (or an
external autoscaler) maps to a concrete SKU:

  • small  → fewer vCPUs / less RAM (lower cost, suitable for light builds)
  • medium → balanced profile for typical repos
  • large  → more vCPUs / RAM for heavy test matrices or big workspaces

That mapping is the *decision layer* on top of IaaS: you choose an instance type
(or runner label) based on predicted demand — the same pattern used by cloud
auto-scaling groups, where metrics drive scale-out/scale-in of VM fleets.

AWS EC2 Auto Scaling (how ScaleMind ties in)
--------------------------------------------
Amazon EC2 Auto Scaling maintains an **Auto Scaling group (ASG)** tied to a
**launch template** (AMI, instance type, security groups). ScaleMind does not
call the AWS API from Python (keeps the core stateless and dependency-light);
instead it emits an **EC2 instance type** and **desired capacity hint** that
your pipeline or an operator feeds to **AWS CLI** (or boto3 elsewhere), e.g.:

  • ``aws autoscaling set-desired-capacity`` — scale the ASG in/out
  • ``aws ec2 run-instances`` — ad-hoc VM launch (labs; ASG is preferred for fleets)

See ``docs/AWS_EC2_AUTOSCALING.md`` and ``scripts/aws_autoscaling_example.sh``.

Auto-scaling simulation
-----------------------
Real auto-scalers observe metrics (CPU, queue depth, job duration) and adjust
capacity. Here we *simulate* that loop by:
  1) Pulling signals from GitHub (repo size, file counts, recent run times).
  2) Estimating the next job duration with a lightweight model.
  3) Emitting a tier + human-readable “would provision” profile for logs.
  4) Mapping the tier to a **concrete EC2 instance type** and ASG **desired
     capacity** suggestion for AWS-style scale-out demos.

References: GitHub REST API https://docs.github.com/en/rest
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import datetime
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import requests

# ---------------------------------------------------------------------------
# Logging – structured, CI-friendly (timestamps + level)
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
log = logging.getLogger("scalemind")


# ---------------------------------------------------------------------------
# Configuration (environment variables)
# ---------------------------------------------------------------------------
def _require_env(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        log.error("Missing required environment variable: %s", name)
        sys.exit(2)
    return val


def _optional_env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


GITHUB_API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
REQUEST_TIMEOUT = float(os.environ.get("SCALEMIND_HTTP_TIMEOUT", "30"))
MAX_TREE_FILES = int(os.environ.get("SCALEMIND_MAX_TREE_NODES", "200000"))
WORKFLOW_RUNS_PAGE = int(os.environ.get("SCALEMIND_RUNS_PAGE_SIZE", "30"))


# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------
@dataclass
class RepoSignals:
    """Raw and derived signals used for prediction."""

    owner: str
    repo: str
    size_kb: int
    default_branch: str
    file_count: int
    test_file_count: int
    tree_truncated: bool = False
    recent_run_durations_sec: List[float] = field(default_factory=list)


@dataclass
class Ec2ScalingProfile:
    """
    Concrete EC2 SKU + ASG hint for AWS Auto Scaling demos.

    ``free_tier_typical``: True when the type is commonly covered by the
    AWS Free Tier for *new* accounts (e.g. t3.micro Linux in eligible regions
    for 12 months — always confirm in AWS docs for your account/region).
    """

    instance_type: str
    vcpu: int
    memory_gib: float
    free_tier_typical: bool
    asg_desired_capacity: int


@dataclass
class PredictionResult:
    """Outputs consumed by GitHub Actions (and operators)."""

    predicted_duration_min: float
    runner_tier: str  # small | medium | large
    runs_on: str  # concrete label for runs-on (portable default)
    simulated_vcpu: int
    simulated_memory_gb: float
    ec2: Ec2ScalingProfile
    model_notes: str


# ---------------------------------------------------------------------------
# HTTP client – GitHub REST with error handling
# ---------------------------------------------------------------------------
class GitHubApiError(RuntimeError):
    """Raised for unrecoverable GitHub API failures."""


def _github_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ScaleMind-Predictor/1.0",
    }


def github_get(
    session: requests.Session,
    url: str,
    headers: Dict[str, str],
    params: Optional[Dict[str, Any]] = None,
) -> Any:
    """
    Perform GET with retries on 429/5xx and clear error messages on 4xx.
    """
    backoff = 1.0
    last_exc: Optional[Exception] = None
    for attempt in range(4):
        try:
            resp = session.get(url, headers=headers, params=params, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as e:
            last_exc = e
            log.warning("HTTP error (attempt %s): %s", attempt + 1, e)
            time.sleep(backoff)
            backoff = min(backoff * 2, 16.0)
            continue

        if resp.status_code == 429:
            reset = resp.headers.get("X-RateLimit-Reset")
            log.warning("Rate limited; retrying. Reset hint: %s", reset)
            time.sleep(backoff)
            backoff = min(backoff * 2, 16.0)
            continue

        if 500 <= resp.status_code < 600:
            log.warning("Server error %s; retrying", resp.status_code)
            time.sleep(backoff)
            backoff = min(backoff * 2, 16.0)
            continue

        if resp.status_code == 401:
            raise GitHubApiError(
                "GitHub returned 401 Unauthorized. Check GITHUB_TOKEN scopes "
                "(needs repo or public_repo as appropriate) and secret wiring."
            )
        if resp.status_code == 403:
            raise GitHubApiError(
                "GitHub returned 403 Forbidden. Token may lack rights for this "
                "repository or SSO authorization may be required."
            )
        if resp.status_code == 404:
            raise GitHubApiError(
                "GitHub returned 404 Not Found. Verify GITHUB_REPOSITORY (owner/repo) "
                "and that the token can access this repo."
            )

        if not resp.ok:
            raise GitHubApiError(f"GitHub API error {resp.status_code}: {resp.text[:500]}")

        if resp.content and resp.headers.get("Content-Type", "").startswith("application/json"):
            return resp.json()
        return resp.text

    raise GitHubApiError(f"GitHub GET failed after retries: {url} ({last_exc})")


# ---------------------------------------------------------------------------
# Signal collection
# ---------------------------------------------------------------------------
_TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|test)/",
    re.IGNORECASE,
)


def _is_test_blob_path(path: str) -> bool:
    """Heuristic test-file detection across common ecosystems."""
    p = path.replace("\\", "/")
    name = p.rsplit("/", 1)[-1].lower()
    if _TEST_PATH_RE.search(p):
        return True
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    if name.endswith((".test.js", ".test.ts", ".test.tsx", ".spec.js", ".spec.ts", ".spec.tsx")):
        return True
    if name.startswith("test.") or name.endswith("_test.go"):
        return True
    return False


def parse_repository(full_name: str) -> Tuple[str, str]:
    parts = full_name.split("/", 1)
    if len(parts) != 2 or not all(parts):
        raise GitHubApiError(
            f"Invalid GITHUB_REPOSITORY='{full_name}'. Expected 'owner/repo'."
        )
    return parts[0], parts[1]


def collect_signals(session: requests.Session, token: str, full_name: str) -> RepoSignals:
    owner, repo = parse_repository(full_name)
    headers = _github_headers(token)
    repo_url = f"{GITHUB_API}/repos/{owner}/{repo}"

    repo_json = github_get(session, repo_url, headers)
    default_branch = repo_json.get("default_branch") or "main"
    size_kb = int(repo_json.get("size") or 0)

    ref_json = github_get(
        session,
        f"{GITHUB_API}/repos/{owner}/{repo}/git/ref/heads/{default_branch}",
        headers,
    )
    commit_sha = ref_json["object"]["sha"]
    commit_json = github_get(
        session,
        f"{GITHUB_API}/repos/{owner}/{repo}/git/commits/{commit_sha}",
        headers,
    )
    tree_sha = commit_json["tree"]["sha"]

    tree_json = github_get(
        session,
        f"{GITHUB_API}/repos/{owner}/{repo}/git/trees/{tree_sha}",
        headers,
        params={"recursive": "1"},
    )

    tree_truncated = bool(tree_json.get("truncated"))
    blobs = [t for t in tree_json.get("tree", []) if t.get("type") == "blob"]
    if len(blobs) > MAX_TREE_FILES:
        blobs = blobs[:MAX_TREE_FILES]
        tree_truncated = True

    paths = [b.get("path", "") for b in blobs]
    file_count = len(paths)
    test_file_count = sum(1 for p in paths if p and _is_test_blob_path(p))

    runs_json = github_get(
        session,
        f"{GITHUB_API}/repos/{owner}/{repo}/actions/runs",
        headers,
        params={"per_page": str(WORKFLOW_RUNS_PAGE)},
    )
    durations: List[float] = []
    for run in runs_json.get("workflow_runs", []):
        updated = run.get("updated_at")
        started = run.get("run_started_at") or run.get("created_at")
        if not started or not updated:
            continue
        try:
            s = started.replace("Z", "+00:00")
            u = updated.replace("Z", "+00:00")
            t0 = datetime.fromisoformat(s)
            t1 = datetime.fromisoformat(u)
            sec = max(0.0, (t1 - t0).total_seconds())
            if sec > 0:
                durations.append(sec)
        except ValueError:
            continue

    return RepoSignals(
        owner=owner,
        repo=repo,
        size_kb=size_kb,
        default_branch=default_branch,
        file_count=file_count,
        test_file_count=test_file_count,
        tree_truncated=tree_truncated,
        recent_run_durations_sec=durations,
    )


# ---------------------------------------------------------------------------
# ML / heuristic prediction
# ---------------------------------------------------------------------------
def _median(values: List[float]) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2:
        return float(s[mid])
    return (s[mid - 1] + s[mid]) / 2.0


def _linear_regression_duration_minutes(signals: RepoSignals) -> float:
    """
    Lightweight *interpretable* linear model (no sklearn).

    We treat repository metrics as proxies for compile/test/cache pressure:

      duration_min ≈ β0 + β1·files + β2·tests + β3·size_kb

    Coefficients are small, positive, and chosen for stable CI-like ranges on
    typical OSS repos. This is a *baseline regressor*; we blend it with
    historical run medians when available (see predict()).
    """
    b0 = 2.5
    b1 = 0.012  # marginal minutes per source file
    b2 = 0.18  # tests often dominate wall time
    b3 = 0.00015  # KB of repo footprint (rough proxy for I/O)

    raw = b0 + b1 * signals.file_count + b2 * signals.test_file_count + b3 * signals.size_kb
    # Soft cap: CI jobs rarely exceed this in the demo envelope
    return max(1.0, min(raw, 180.0))


def predict(signals: RepoSignals) -> Tuple[float, str]:
    """
    Combine regression estimate with empirical median of recent workflow runs.

    When history exists, we use a convex blend — mimicking online learning
    without storing state: recent executions act as a moving prior.

    Returns:
        (predicted_minutes, model_notes)
    """
    reg = _linear_regression_duration_minutes(signals)
    hist_sec = signals.recent_run_durations_sec
    med_sec = _median(hist_sec)
    if med_sec is None:
        notes = "history_unavailable: using regression-only estimate"
        return reg, notes

    hist_min = med_sec / 60.0
    # Blend: trust history more when we have several samples
    w_hist = min(0.75, 0.35 + 0.05 * len(hist_sec))
    blended = (1.0 - w_hist) * reg + w_hist * hist_min
    blended = max(1.0, min(blended, 180.0))
    notes = (
        f"blended(reg={reg:.2f}m, median_history={hist_min:.2f}m, "
        f"w_hist={w_hist:.2f}, n_runs={len(hist_sec)})"
    )
    return blended, notes


# ---------------------------------------------------------------------------
# AWS EC2 mapping – tier → instance type + ASG desired capacity (simulation)
# ---------------------------------------------------------------------------
def ec2_profile_for_tier(tier: str) -> Ec2ScalingProfile:
    """
    Map ScaleMind tier to an EC2 instance type suitable for CI/build workers.

    Instance specs are the *official* sizes for the chosen types (not burstable
    credits). For **small**, we pick **t3.micro** so demos can target **Free
    Tier** (750 hours/month for eligible new accounts, first 12 months, in
    supported regions — see AWS Free Tier documentation).

    medium / large use compute-optimized **c6i** families as a realistic
    “scale up for heavier jobs” story (not Free Tier).
    """
    if tier == "small":
        return Ec2ScalingProfile(
            instance_type="t3.micro",
            vcpu=2,
            memory_gib=1.0,
            free_tier_typical=True,
            asg_desired_capacity=1,
        )
    if tier == "medium":
        return Ec2ScalingProfile(
            instance_type="c6i.xlarge",
            vcpu=4,
            memory_gib=8.0,
            free_tier_typical=False,
            asg_desired_capacity=1,
        )
    # large
    return Ec2ScalingProfile(
        instance_type="c6i.2xlarge",
        vcpu=8,
        memory_gib=16.0,
        free_tier_typical=False,
        asg_desired_capacity=2,
    )


# ---------------------------------------------------------------------------
# Decision engine – map prediction → tier + simulated IaaS shape
# ---------------------------------------------------------------------------
def decide(
    predicted_minutes: float,
    signals: RepoSignals,
) -> PredictionResult:
    """
    Map predicted workload to a runner tier and a *simulated* VM profile.

    On GitHub-hosted runners, SKU choice is constrained by billing/org settings.
    We always emit ``runs_on=ubuntu-latest`` for maximum portability; the tier
    drives *documented* vCPU/RAM that a real IaaS autoscaler would request
    (e.g., AWS EC2 instance type, Azure VM size, or self-hosted runner label).
    """
    score = predicted_minutes
    # Push toward large if repo is broad or test-heavy (guardrails)
    if signals.file_count > 8000 or signals.test_file_count > 400:
        score *= 1.15
    if signals.tree_truncated:
        score *= 1.1

    if score < 8 and signals.file_count < 1500 and signals.test_file_count < 120:
        tier = "small"
        vcpu, mem = 2, 4.0
    elif score < 20 or (signals.file_count < 5000 and signals.test_file_count < 300):
        tier = "medium"
        vcpu, mem = 4, 8.0
    else:
        tier = "large"
        vcpu, mem = 8, 16.0

    runs_on = "ubuntu-latest"
    ec2 = ec2_profile_for_tier(tier)
    notes = (
        f"tier={tier} from predicted={predicted_minutes:.2f}m (adjusted_score={score:.2f}); "
        f"IaaS simulation: {vcpu} vCPU, {mem} GiB RAM; "
        f"AWS EC2: {ec2.instance_type} (ASG desired={ec2.asg_desired_capacity})"
    )
    return PredictionResult(
        predicted_duration_min=predicted_minutes,
        runner_tier=tier,
        runs_on=runs_on,
        simulated_vcpu=vcpu,
        simulated_memory_gb=mem,
        ec2=ec2,
        model_notes=notes,
    )


# ---------------------------------------------------------------------------
# GitHub Actions integration – GITHUB_OUTPUT
# ---------------------------------------------------------------------------
def write_github_output(result: PredictionResult, signals: RepoSignals, model_notes: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        log.info("GITHUB_OUTPUT not set; skipping workflow output file.")
        return
    # GitHub Actions output values should stay single-line; keep length bounded.
    safe_notes = model_notes.replace("\n", " ").strip()
    if len(safe_notes) > 512:
        safe_notes = safe_notes[:509] + "..."
    # Avoid '=' in values: some parsers treat every '=' as a delimiter (breaks job outputs).
    safe_notes = safe_notes.replace("=", ":")

    lines = {
        "predicted_duration_min": f"{result.predicted_duration_min:.4f}",
        "runner_tier": result.runner_tier,
        "runs_on": result.runs_on,
        "simulated_vcpu": str(result.simulated_vcpu),
        "simulated_memory_gb": f"{result.simulated_memory_gb:.1f}",
        "ec2_instance_type": result.ec2.instance_type,
        "ec2_vcpu": str(result.ec2.vcpu),
        "ec2_memory_gib": f"{result.ec2.memory_gib:.1f}",
        "aws_free_tier_typical": "true" if result.ec2.free_tier_typical else "false",
        "aws_asg_desired_capacity": str(result.ec2.asg_desired_capacity),
        "file_count": str(signals.file_count),
        "test_file_count": str(signals.test_file_count),
        "repo_size_kb": str(signals.size_kb),
        "model_notes": safe_notes,
    }
    with open(path, "a", encoding="utf-8") as fh:
        for k, v in lines.items():
            fh.write(f"{k}={v}\n")
    log.info("Appended %s keys to GITHUB_OUTPUT", len(lines))


def print_json_summary(signals: RepoSignals, result: PredictionResult, model_notes: str) -> None:
    payload = {
        "repository": f"{signals.owner}/{signals.repo}",
        "default_branch": signals.default_branch,
        "signals": {
            "size_kb": signals.size_kb,
            "file_count": signals.file_count,
            "test_file_count": signals.test_file_count,
            "tree_truncated": signals.tree_truncated,
            "recent_runs_sampled": len(signals.recent_run_durations_sec),
        },
        "prediction": {
            "predicted_duration_min": round(result.predicted_duration_min, 4),
            "runner_tier": result.runner_tier,
            "runs_on": result.runs_on,
            "simulated_iaas": {
                "vcpu": result.simulated_vcpu,
                "memory_gib": result.simulated_memory_gb,
            },
            "aws_ec2_autoscaling": {
                "instance_type": result.ec2.instance_type,
                "vcpu": result.ec2.vcpu,
                "memory_gib": result.ec2.memory_gib,
                "free_tier_typical": result.ec2.free_tier_typical,
                "asg_desired_capacity_suggestion": result.ec2.asg_desired_capacity,
            },
            "model_notes": model_notes,
        },
    }
    log.info("SUMMARY %s", json.dumps(payload, indent=2))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    token = _optional_env("GITHUB_TOKEN") or _optional_env("GH_TOKEN")
    if not token:
        log.error(
            "GITHUB_TOKEN (or GH_TOKEN) is required for private data and higher rate limits."
        )
        return 2

    repo_full = _optional_env("GITHUB_REPOSITORY")
    if not repo_full:
        log.error("GITHUB_REPOSITORY is required (e.g. octocat/Hello-World).")
        return 2

    session = requests.Session()
    try:
        signals = collect_signals(session, token, repo_full)
    except GitHubApiError as e:
        log.error("%s", e)
        return 1
    except Exception as e:
        log.exception("Unexpected failure collecting signals: %s", e)
        return 1

    log.info(
        "Collected signals: size_kb=%s files=%s tests=%s truncated=%s runs_hist=%s",
        signals.size_kb,
        signals.file_count,
        signals.test_file_count,
        signals.tree_truncated,
        len(signals.recent_run_durations_sec),
    )

    pred_min, model_notes = predict(signals)
    result = decide(pred_min, signals)

    print_json_summary(signals, result, model_notes)
    write_github_output(result, signals, model_notes)

    # Human-readable “sample log” style lines for operators
    log.info("--- Auto-scaling simulation (IaaS) ---")
    log.info(
        "Would provision ephemeral compute: %s vCPU, %.1f GiB RAM (tier=%s)",
        result.simulated_vcpu,
        result.simulated_memory_gb,
        result.runner_tier,
    )
    log.info("GitHub Actions runs-on mapping (portable): %s", result.runs_on)
    log.info(
        "AWS EC2 Auto Scaling (simulated): type=%s desired_capacity=%s free_tier_typical=%s",
        result.ec2.instance_type,
        result.ec2.asg_desired_capacity,
        result.ec2.free_tier_typical,
    )
    log.info("Model: %s | %s", model_notes, result.model_notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
