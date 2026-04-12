#!/usr/bin/env bash
# ScaleMind – AWS CLI examples for EC2 Auto Scaling (simulation / lab)
#
# This script does NOT require AWS credentials by default. It prints commands
# your automation would run after scale_predictor.py chooses an instance type.
#
# Environment (set by GitHub Actions from predictor outputs, or manually):
#   EC2_INSTANCE_TYPE       – e.g. t3.micro, c6i.xlarge
#   AWS_ASG_DESIRED_CAPACITY – suggested ASG desired capacity (integer string)
#   AWS_REGION              – default: us-east-1
#   AUTO_SCALING_GROUP_NAME – your ASG name (placeholder if unset)
#   LAUNCH_TEMPLATE_ID      – optional, for run-instances example
#   SCALEMIND_AWS_EXECUTE   – set to "true" to run aws sts get-caller-identity
#                              (requires OIDC or static keys in the environment)

set -euo pipefail

EC2_INSTANCE_TYPE="${EC2_INSTANCE_TYPE:-t3.micro}"
AWS_ASG_DESIRED_CAPACITY="${AWS_ASG_DESIRED_CAPACITY:-1}"
AWS_REGION="${AWS_REGION:-us-east-1}"
AUTO_SCALING_GROUP_NAME="${AUTO_SCALING_GROUP_NAME:-scalemind-demo-asg}"
LAUNCH_TEMPLATE_ID="${LAUNCH_TEMPLATE_ID:-lt-placeholder}"

echo "::group::ScaleMind – AWS EC2 Auto Scaling (CLI examples)"
echo "Predicted mapping → instance type: ${EC2_INSTANCE_TYPE}"
echo "Suggested ASG desired capacity: ${AWS_ASG_DESIRED_CAPACITY}"
echo "Region: ${AWS_REGION}"
echo ""

echo "=== 1) Scale an Auto Scaling group (preferred for fleets) ==="
echo "aws autoscaling set-desired-capacity \\"
echo "  --auto-scaling-group-name \"${AUTO_SCALING_GROUP_NAME}\" \\"
echo "  --desired-capacity ${AWS_ASG_DESIRED_CAPACITY} \\"
echo "  --honor-cooldown \\"
echo "  --region \"${AWS_REGION}\""
echo ""

echo "=== 2) Describe ASG to verify capacity (read-only) ==="
echo "aws autoscaling describe-auto-scaling-groups \\"
echo "  --auto-scaling-group-names \"${AUTO_SCALING_GROUP_NAME}\" \\"
echo "  --region \"${AWS_REGION}\" \\"
echo "  --query 'AutoScalingGroups[0].[AutoScalingGroupName,MinSize,MaxSize,DesiredCapacity]' \\"
echo "  --output table"
echo ""

echo "=== 3) Optional: single EC2 from launch template (labs; ASG is safer) ==="
echo "aws ec2 run-instances \\"
echo "  --launch-template \"LaunchTemplateId=${LAUNCH_TEMPLATE_ID}\" \\"
echo "  --instance-type \"${EC2_INSTANCE_TYPE}\" \\"
echo "  --min-count 1 --max-count 1 \\"
echo "  --region \"${AWS_REGION}\" \\"
echo "  --dry-run"
echo ""
echo "Remove --dry-run only after validating IAM, subnets, and security groups."
echo "Note: instance type in launch template may override --instance-type; align them."
echo ""

if [[ "${SCALEMIND_AWS_EXECUTE:-false}" == "true" ]]; then
  if command -v aws >/dev/null 2>&1; then
    echo "=== Live check (SCALEMIND_AWS_EXECUTE=true) ==="
    aws sts get-caller-identity --region "${AWS_REGION}" || {
      echo "AWS credentials not available or insufficient; skipping live call."
    }
  else
    echo "AWS CLI not installed in this environment."
  fi
else
  echo "Set SCALEMIND_AWS_EXECUTE=true and configure AWS credentials to run a live sts call."
fi

echo "::endgroup::"
