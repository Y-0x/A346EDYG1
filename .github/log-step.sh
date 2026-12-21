# Shell helper sourced by the workflow: log start/end time and df per step.
log_step() {
  name=$1
  shift
  echo "step=$name start=$(date -Is)"
  df -h /
  status=0
  "$@" || status=$?
  echo "step=$name end=$(date -Is)"
  df -h /
  return "$status"
}
