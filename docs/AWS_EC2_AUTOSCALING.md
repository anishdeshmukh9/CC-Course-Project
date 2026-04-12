# AWS EC2 Auto Scaling and ScaleMind

ScaleMind predicts a workload **tier** (`small` | `medium` | `large`) from GitHub signals. The Python predictor maps each tier to a **concrete EC2 instance type** and a suggested **Auto Scaling group (ASG) desired capacity**. Your CI job or an external controller can turn that into **AWS CLI** (or SDK) calls.

## How EC2 Auto Scaling fits (IaaS)

1. **Launch template** — AMI, instance type (or overrides), IAM instance profile, user data (e.g. register a self-hosted GitHub runner), security groups, subnets.
2. **Auto Scaling group** — min / max / desired capacity across subnets; health checks; optional target tracking (CPU, ALB requests, custom metrics).
3. **Scaling policies** — scale out when queue depth or CPU is high; scale in when idle.

ScaleMind simulates the **decision** step (“which instance shape and how many instances?”). In production you would connect:

- **GitHub Actions** → webhook or workflow → Lambda / Step Functions → `SetDesiredCapacity` or **dynamic instance type** via **mixed instances policy** / multiple ASGs.

This repo stays **stateless**: no AWS calls inside `scale_predictor.py` (only `requests` + GitHub API). AWS integration is shown via **`scripts/aws_autoscaling_example.sh`** and optional workflow steps.

## Instance type mapping (ScaleMind)

| Tier   | EC2 type      | vCPU | RAM   | Free tier note        | ASG desired (hint) |
|--------|---------------|------|-------|------------------------|--------------------|
| small  | `t3.micro`    | 2    | 1 GiB | Often eligible\*       | 1                  |
| medium | `c6i.xlarge`  | 4    | 8 GiB | Not Free Tier          | 1                  |
| large  | `c6i.2xlarge` | 8    | 16 GiB| Not Free Tier          | 2 (scale-out demo) |

\* **AWS Free Tier** (for *new* AWS accounts): commonly includes **750 hours/month** of **t2.micro** or **t3.micro** (Linux) in **eligible regions** for the **first 12 months**, subject to [current AWS Free Tier terms](https://aws.amazon.com/free/). Always confirm in the Billing console and regional availability. **c6i** sizes are **not** Free Tier; use them only when you accept on-demand or Savings Plan cost.

## Using the Free Tier safely

- Use **one** `t3.micro` (or allowed free-tier type) in **one** region for learning.
- **ASG**: set `min=0`, `max=1`, `desired=0` when idle to avoid accidental 24/7 charges; scale to `desired=1` only when running a job.
- Enable **billing alerts** (AWS Budgets) even on Free Tier.
- **EBS**, **data transfer**, and **public IPv4** can incur charges outside compute free allowances—review the pricing pages.

## AWS CLI prerequisites

1. Install [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
2. Configure credentials (`aws configure`) or use **IAM Roles** (e.g. EC2 instance profile, or **GitHub OIDC** → IAM role for Actions).
3. Create resources in AWS (VPC, subnets, launch template, ASG) matching your org’s standards; replace placeholders in the shell script.

## GitHub Actions + AWS (optional)

To run **real** CLI calls from Actions, use [configure-aws-credentials](https://github.com/aws-actions/configure-aws-credentials) with **OIDC** (no long-lived keys). Store `AWS_ROLE_ARN` and region in secrets. This repo’s workflow **does not** require AWS secrets; it only prints CLI examples unless you set `SCALEMIND_AWS_EXECUTE=true` and provide credentials.

## References

- [Auto Scaling groups](https://docs.aws.amazon.com/autoscaling/ec2/userguide/auto-scaling-groups.html)
- [AWS CLI autoscaling](https://docs.aws.amazon.com/cli/latest/reference/autoscaling/index.html)
- [AWS CLI ec2 run-instances](https://docs.aws.amazon.com/cli/latest/reference/ec2/run-instances.html)
