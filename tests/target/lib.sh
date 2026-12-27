# shellcheck shell=bash
# Sourced first by every script that changes the machine it runs on:
#   . "$(dirname "$0")/lib.sh"
# Refuses to run anywhere but on a throwaway CI machine (a GitHub-hosted runner, or
# a VM of the CircleCI trial, .circleci/config.yml), moves to the repo root
# and points Ansible at the test target. The runner is the server ("homeserver")
# and also the control node, in place of WSL.

throwaway() {
  case $(id -un) in
    runner) [ "${GITHUB_ACTIONS:-}" = true ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ] ;;
    circleci) [ "${CIRCLECI:-}" = true ] && [ "${CIRCLECI_TRIAL_VM:-}" = ubuntu-2604 ] ;;
    *) false ;;
  esac
}
if ! throwaway; then
  echo "$0 reconfigures the machine it runs on, so it runs only in CI." >&2
  exit 1
fi

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1

# Throwaway secrets, and the log and results of each playbook run.
export TARGET_STATE=${RUNNER_TEMP:-$HOME/ci-temp}/homeserver
mkdir -p "$TARGET_STATE"

# The server's address on the test LAN. inventory/ci.yml has it too.
export TARGET_ADDRESS=198.51.100.2

export ANSIBLE_INVENTORY=$PWD/inventory/hosts.yml,$PWD/inventory/ci.yml
export ANSIBLE_VAULT_PASSWORD_FILE=$TARGET_STATE/vault_pass
export ANSIBLE_CALLBACK_PLUGINS=$PWD/tests/target/callback_plugins
export ANSIBLE_CALLBACKS_ENABLED=results

# --- For the tests. The upgrade test also runs an older version's tests/target/apply:
# that uses its own lib.sh, not this one.

fail() { echo "FAILED: $*" >&2; exit 1; }
expect() { # expect <what> <wanted> <got>
  [ "$2" = "$3" ] || fail "$1: wanted '$2', got '$3'"
  echo "ok: $1"
}
# in_instance <container> <command>...: run it in the garage or db container.
in_instance() { ~/.local/bin/incus exec "homeserver:$1" -- "${@:2}"; }
in_db() { in_instance db "$@"; }
# The labels of the backups in the repository, oldest first.
backups() {
  in_db runuser -u postgres -- pgbackrest --stanza=main --output=json info | jq --raw-output '.[0].backup[].label'
}
# outcome <run> <task>: how a task or handler of a playbook run ended.
outcome() { awk -F'\t' -v name="$2" '$4 == name {print $1}' "$TARGET_STATE/$1.tsv"; }

# --- Playbook runs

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
