# shellcheck shell=bash
# Sourced first by every script that changes the machine it runs on:
#   . "$(dirname "$0")/lib.sh"
# Refuses to run anywhere but on a GitHub-hosted runner, moves to the repo root
# and points Ansible at the test target. The runner is the server ("homeserver")
# and also the control node, in place of WSL.

if [ "${GITHUB_ACTIONS:-}" != true ] || [ "${RUNNER_ENVIRONMENT:-}" != github-hosted ] \
  || [ "$(id -un)" != runner ]; then
  echo "$0 reconfigures the machine it runs on, so it runs only in CI." >&2
  exit 1
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1

# Throwaway secrets, and the log and results of each playbook run.
export TARGET_STATE=$RUNNER_TEMP/homeserver
mkdir -p "$TARGET_STATE"

# The server's address on the test LAN. inventory/ci.yml has it too.
export TARGET_ADDRESS=198.51.100.2

export ANSIBLE_INVENTORY=$PWD/inventory/hosts.yml,$PWD/inventory/ci.yml
export ANSIBLE_VAULT_PASSWORD_FILE=$TARGET_STATE/vault_pass
export ANSIBLE_CALLBACK_PLUGINS=$PWD/tests/target/callback_plugins
export ANSIBLE_CALLBACKS_ENABLED=results

# Copy stdin to stdout, with each secret replaced by its name. For output that
# isn't a playbook's: Garage, for one, logs the ID of the key in every request.
hide_secrets() {
  local names=/dev/null
  [ ! -e "$TARGET_STATE/secrets" ] || names=$TARGET_STATE/secrets
  sed --unbuffered --file <(sed 's/^\([^ ]*\) \(.*\)$/s|\2|<\1>|g/' "$names")
}

# playbook <name> <ansible-playbook arguments>: run it, keeping the output in
# $TARGET_STATE/<name>.log and each task's outcome in <name>.tsv (columns:
# see callback_plugins/results.py). Fails if a secret was printed.
playbook() {
  local name=$1 status=0 secret value
  shift
  echo "::group::ansible-playbook $*"
  TARGET_RESULTS=$TARGET_STATE/$name.tsv ansible-playbook "$@" 2>&1 \
    | tee "$TARGET_STATE/$name.log" || status=$?
  echo "::endgroup::"
  [ "$status" -eq 0 ] || echo "ansible-playbook $* failed ($status)"
  while read -r secret value; do
    if grep -qF -e "$value" "$TARGET_STATE/$name.log"; then
      echo "The output of ansible-playbook $* contains $secret"
      status=1
    fi
  done <"$TARGET_STATE/secrets"
  return "$status"
}
