# ScaleMind

Stateless GitHub Actions workflow that estimates CI workload from the **GitHub REST API**, predicts duration, maps tiers to **EC2 instance types** (simulated), and runs **pytest** on the predictor logic.

## What runs in CI

1. **predict** — `scale_predictor.py` (needs `GITHUB_TOKEN` + `GITHUB_REPOSITORY`).
2. **aws_ec2_demo** — prints AWS CLI examples from `scripts/aws_autoscaling_example.sh`.
3. **scaled_run** — logs allocation summary, then **`pytest tests/`**.

## Local setup

```bash
pip install -r requirements.txt pytest
pytest tests/ -q
```

Dry-run predictor (needs a token with repo + actions read):

```bash
export GITHUB_TOKEN=...
export GITHUB_REPOSITORY=owner/repo
python scale_predictor.py
```

## Docs

- `docs/AWS_EC2_AUTOSCALING.md` — Auto Scaling, Free Tier notes, CLI flow.

## Git hooks (optional)

After cloning:

```bash
git config core.hooksPath .githooks
```

This strips trailing `Made-with:` attribution lines from commit messages when present.

## Extending

Add your real build (Docker, `npm test`, etc.) after the pytest step in `.github/workflows/scalemind-ci.yml`.
