#!/usr/bin/env bash
# apply-tlh-update.sh - Thin launcher for the TLH external update helper.
# Exit TLH first. Default is dry-run; add --apply to replace files.
set -euo pipefail

plan=""
apply=0
rollback=0
no_restart=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --plan)
            if [ "$#" -lt 2 ]; then
                echo "--plan needs a path" >&2
                exit 2
            fi
            plan="$2"
            shift 2
            ;;
        --apply) apply=1; shift ;;
        --rollback) rollback=1; shift ;;
        --no-restart) no_restart=1; shift ;;
        -h|--help)
            echo "usage: $0 --plan PLAN.json [--apply|--rollback] [--no-restart]"
            exit 0
            ;;
        *)
            echo "unknown argument: $1" >&2
            exit 2
            ;;
    esac
done
if [ -z "$plan" ]; then
    echo "--plan is required" >&2
    exit 2
fi
if [ "$apply" -eq 1 ] && [ "$rollback" -eq 1 ]; then
    echo "use either --apply or --rollback, not both" >&2
    exit 2
fi
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
helper="$script_dir/apply-tlh-update.py"
if [ ! -f "$helper" ]; then
    echo "missing helper: $helper" >&2
    exit 2
fi
python_bin="${PYTHON:-python3}"
args=("$helper" --plan "$plan")
if [ "$apply" -eq 1 ]; then args+=(--apply); fi
if [ "$rollback" -eq 1 ]; then args+=(--rollback); fi
if [ "$no_restart" -eq 1 ]; then args+=(--no-restart); fi
exec "$python_bin" "${args[@]}"
