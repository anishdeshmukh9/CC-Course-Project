# ScaleMind – AI-Driven CI/CD Auto-Scaling System

ScaleMind is a **lightweight, stateless** GitHub Actions companion that estimates CI workload from live **GitHub REST API** signals, predicts job duration with a small interpretable model, and drives a **dynamic runner selection** pattern. It does **not** use a database or persistent local storage: every run re-fetches metrics and emits fresh decisions (aligned with ephemeral CI workers).

---

## 1. System architecture (text)

**Narrative flow**

1. A developer **pushes** code to GitHub.
2. **GitHub Actions** starts workflow `ScaleMind CI`.
3. Job **`predict`** checks out the repo (to read `scale_predictor.py` and `requirements.txt` only), installs **Python** + **`requests`**, and runs **`scale_predictor.py`**.
4. The script calls the **GitHub REST API** with `GITHUB_TOKEN` to collect:
   - Repository metadata (**size** in KB, **default branch**)
   - **Recursive git tree** at the default branch tip → **file count** and **test-file count** (heuristics)
   - Recent **Actions workflow runs** → approximate **durations** (start → update timestamps)
5. **Prediction**: a **linear regression** over repo metrics is **blended** with the **median** of recent run durations when history exists.
6. **Decision engine**: maps predicted minutes + repo pressure to **small / medium / large** and a **simulated IaaS shape** (vCPU / RAM).
7. Results are written to **`GITHUB_OUTPUT`** so the next job can consume them.
8. Job **`scaled_run`** uses **`runs-on: ${{ needs.predict.outputs.runs_on }}`** (portable default: `ubuntu-latest`) and prints an **IaaS allocation summary** — simulating what an autoscaler would request from a cloud provider or runner pool.

**ASCII diagram**

```
Developer push
      │
      ▼
┌─────────────────┐     GitHub REST API      ┌──────────────────────────┐
│ GitHub Actions  │ ───────────────────────► │ Repos, Git Trees,        │
│ job: predict    │   (repo size, files,     │ Actions workflow runs    │
│ scale_predictor │    tests, durations)     └──────────────────────────┘
└────────┬────────┘
         │ signals
         ▼
┌─────────────────┐
│ Blend: linear   │
│ model + median  │
│ history         │
└────────┬────────┘
         │ predicted_min, tier
         ▼
┌─────────────────┐     GITHUB_OUTPUT        ┌──────────────────────────┐
│ Decision:       │ ───────────────────────► │ job: scaled_run          │
│ small|medium|   │   runs_on, tier,       │ dynamic runs-on +        │
│ large + sim VM  │   simulated vCPU/RAM   │ “cloud allocation” logs  │
└─────────────────┘                          └──────────────────────────┘
```

**How this maps to the cloud (IaaS)**

- **IaaS** delivers **virtual machines**, networking, and storage APIs. You choose an instance **SKU** (vCPU/RAM) per workload.
- **GitHub-hosted runners** are **ephemeral compute** from GitHub’s pool — conceptually **short-lived VMs** dedicated to one job.
- ScaleMind’s **tier** is the **policy** you would wire to real infrastructure: e.g. map `large` → `c7.2xlarge`, `medium` → `c7.xlarge`, or to **self-hosted** runner labels / **larger GitHub-hosted runner** SKUs where enabled.

---

## 2. Folder structure

```text
cloud_proj/
├── .github/
│   └── workflows/
│       └── scalemind-ci.yml    # Orchestrates predict → scaled_run
├── sample_logs/
│   └── sample_execution.log    # Example predictor + job log excerpt
├── requirements.txt            # requests only
├── scale_predictor.py          # API client, ML blend, decision engine
└── README.md                   # This file
```

---

## 3. Setup

1. **Copy** this project into a Git repository (or use it as the repo root).
2. Ensure **GitHub Actions** is enabled for the repository.
3. Push to **`main`** or **`master`** (or run **Actions → ScaleMind CI → Run workflow** manually).
4. No database, no extra services — only **Python 3.11+**, **`requests`**, and **GitHub’s API**.

**Required environment variables (set automatically in Actions)**

| Variable | Purpose |
|----------|---------|
| `GITHUB_TOKEN` | Authenticates REST calls. In Actions use `secrets.GITHUB_TOKEN` (workflow sets `permissions`). |
| `GITHUB_REPOSITORY` | `owner/repo` slug (Actions provides `github.repository`). |

**Optional**

| Variable | Default | Purpose |
|----------|---------|---------|
| `GITHUB_API_URL` | `https://api.github.com` | Enterprise Server / custom API root. |
| `GH_TOKEN` | — | Alternative to `GITHUB_TOKEN` for local runs. |
| `SCALEMIND_HTTP_TIMEOUT` | `30` | Per-request timeout (seconds). |
| `SCALEMIND_RUNS_PAGE_SIZE` | `30` | Recent workflow runs to sample. |
| `SCALEMIND_MAX_TREE_NODES` | `200000` | Cap tree walk for huge repos. |

**Local dry-run (optional)**

```bash
pip install -r requirements.txt
set GITHUB_TOKEN=ghp_xxx
set GITHUB_REPOSITORY=owner/repo
python scale_predictor.py
```

(On Linux/macOS, use `export` instead of `set`.)

---

## 4. How the cloud is used

- The **predict** job always runs on a standard Linux runner to call the API and compute features.
- The **scaled_run** job demonstrates **dynamic `runs-on` wiring**: the label is taken from predictor output (`ubuntu-latest` in the default template for portability).
- The script logs a **simulated VM profile** (vCPU / GiB) per tier — that is what you would pass to a real **IaaS** API (create/resize instance) or to **runner registration** in a **self-hosted** pool.

---

## 5. How scaling works

1. **Signals**: repo **size**, **file count**, **test file count**, and **recent workflow durations** approximate how heavy the next CI job may be.
2. **Regression**: `predicted_minutes ≈ β0 + β1·files + β2·tests + β3·size_kb` (coefficients in code — no external ML stack).
3. **Blend**: if history exists, mix regression with **median** run time (weight grows slightly with more samples).
4. **Decision**: map blended duration + size/test pressure to **small / medium / large** and **simulated** vCPU/RAM.
5. **Auto-scaling simulation**: logs describe **what capacity would be provisioned** before your real build/test steps run — the same **observe → decide → act** loop as production autoscalers, without persisting state.

---

## 6. Error handling & token usage

`scale_predictor.py` handles:

- **Missing** `GITHUB_TOKEN` / `GITHUB_REPOSITORY` → exit code **2**, clear log message.
- **401 / 403 / 404** from GitHub → **`GitHubApiError`** with guidance on token scope / repo access.
- **429** rate limits and **5xx** → retries with exponential backoff.
- **Unexpected errors** → logged with stack trace, exit code **1**.

Use a token with at least **`contents: read`** and **`actions: read`** for private repos and workflow history. The included workflow sets:

```yaml
permissions:
  contents: read
  actions: read
```

For stricter org policies, replace `secrets.GITHUB_TOKEN` with a **PAT** or **fine-grained token** stored in **repository secrets** and keep the same env var name in the workflow.

---

## 7. Sample logs

See **`sample_logs/sample_execution.log`** for a representative predictor summary and a **`scaled_run`** excerpt after a successful decision.

---

## 8. Customization

- Replace the **placeholder step** in `scaled_run` with your real build/test commands.
- Map **`runner_tier`** to **self-hosted** labels or **larger GitHub-hosted runners** where your org allows it.
- Tune **β** coefficients in `_linear_regression_duration_minutes()` for your stack (e.g. JVM vs. Node).

---

## License

Use and modify freely for education and internal tooling.
