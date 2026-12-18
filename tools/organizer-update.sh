#!/usr/bin/env bash
# organizer-update.sh — bring file_organizer on THIS computer up to the
# post-incident locked-down version, and clean the flooded ~/misc.
#
# Safe by default: the misc cleanup and the edit-conflict fixer are DRY
# RUNS unless you pass --apply.
#
# Usage:
#   ./organizer-update.sh                  # update + plan everything
#   ./organizer-update.sh --apply          # update + perform the cleanup
#   ./organizer-update.sh /path/to/organizer [--apply]
#
# What it does:
#   1. Gets the latest code: git pull if the organizer folder is a clone
#      of pdxrod/file_organizer, otherwise clones it fresh (an existing
#      non-clone folder is moved aside, NOT deleted).
#   2. Locks down config.yaml with tools/apply_config_guardrails.py
#      (backup made automatically).
#   3. Rebuilds the ./organize binary (packaging/build_macos.sh).
#   4. Plans (or with --apply performs) the safe ~/misc cleanup.
#   5. Plans (or with --apply performs) the '# Edit conflict' name fixes.
#   6. Checks nothing auto-runs the organizer (launchd / cron / processes).

set -u

GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RED=$'\033[31m'; NC=$'\033[0m'
say()  { printf "%s\n" "$1"; }
step() { printf "\n%b== %s ==%b\n" "$GREEN" "$1" "$NC"; }

ORGDIR="$HOME/dev/file_organizer"
APPLY=0
for a in "$@"; do
    case "$a" in
        --apply) APPLY=1 ;;
        *) ORGDIR="$a" ;;
    esac
done

REPO_SSH="git@github.com:pdxrod/file_organizer.git"
REPO_HTTPS="https://github.com/pdxrod/file_organizer.git"

command -v git >/dev/null 2>&1 || { say "${RED}git is not installed.${NC}"; exit 1; }
command -v python3 >/dev/null 2>&1 || { say "${RED}python3 is not installed.${NC}"; exit 1; }

# ── 1. latest code ─────────────────────────────────────────────────────
step "1/6  Getting the latest code"
STASHED=0
if [ -d "$ORGDIR/.git" ]; then
    say "Found a git clone at $ORGDIR — updating it."
    git -C "$ORGDIR" remote get-url origin >/dev/null 2>&1 ||
        git -C "$ORGDIR" remote add origin "$REPO_HTTPS"
    if [ -n "$(git -C "$ORGDIR" status --porcelain)" ]; then
        say "${YELLOW}Local changes detected — stashing before the update.${NC}"
        git -C "$ORGDIR" stash push -m "organizer-update $(date +%F)" >/dev/null && STASHED=1
    fi
    git -C "$ORGDIR" fetch origin >/dev/null 2>&1 || {
        git -C "$ORGDIR" remote set-url origin "$REPO_HTTPS"
        git -C "$ORGDIR" fetch origin >/dev/null 2>&1
    }
    if git -C "$ORGDIR" merge --ff-only origin/main 2>/dev/null; then
        say "Updated to: $(git -C "$ORGDIR" log --oneline -1)"
    else
        say "${YELLOW}Could not fast-forward (local commits or conflicts).${NC}"
        say "${YELLOW}Continuing with the files that are already on disk.${NC}"
    fi
    if [ "$STASHED" = 1 ]; then
        git -C "$ORGDIR" stash pop >/dev/null 2>&1 ||
            say "${YELLOW}Stash pop had conflicts — your local changes are kept in the stash.${NC}"
    fi
else
    STAMP="$(date +%Y%m%d-%H%M%S)"
    if [ -d "$ORGDIR" ]; then
        mv "$ORGDIR" "$ORGDIR.pre-$STAMP"
        say "${YELLOW}Moved the existing folder to $ORGDIR.pre-$STAMP (nothing deleted).${NC}"
    fi
    if git clone "$REPO_SSH" "$ORGDIR" 2>/dev/null ||
       git clone "$REPO_HTTPS" "$ORGDIR" 2>/dev/null; then
        say "Cloned the repo to $ORGDIR"
    else
        say "${RED}Clone failed. The repo is public, so this should work; check${NC}"
        say "${RED}your network. SSH fallback failed too.${NC}"
        exit 1
    fi
fi
cd "$ORGDIR" || exit 1

# ── 2. config lockdown ─────────────────────────────────────────────────
step "2/6  Locking down the config"
CFG=""
for c in "$ORGDIR/config.yaml" "$ORGDIR".pre-*/config.yaml; do
    [ -f "$c" ] && { CFG="$c"; break; }
done
if [ -z "$CFG" ]; then
    say "${YELLOW}No config.yaml found here. Run this instead, pointing at the${NC}"
    say "${YELLOW}config next to your organize binary:${NC}"
    say "  python3 $ORGDIR/tools/apply_config_guardrails.py /path/to/config.yaml"
else
    say "Using: $CFG"
    python3 tools/apply_config_guardrails.py "$CFG"
fi

# ── 3. rebuild the binary ──────────────────────────────────────────────
step "3/6  Rebuilding ./organize"
if [ -f packaging/build_macos.sh ]; then
    bash packaging/build_macos.sh
    for old in "$ORGDIR".pre-*; do
        [ -d "$old" ] || continue
        if [ -f "$old/organize" ] && [ -f organize ]; then
            cp "$old/organize" "$old/organize.pre-update"
            cp organize "$old/organize"
            say "Replaced the binary in $old (old binary kept as organize.pre-update)."
        fi
    done
else
    say "${YELLOW}No build script — run from source instead:${NC}"
    say "  cd $ORGDIR && python3 -m file_organizer"
fi

# ── 4. misc cleanup ────────────────────────────────────────────────────
step "4/6  Cleaning ~/misc"
python3 tools/misc_cleanup.py
if [ "$APPLY" = 1 ]; then
    python3 tools/misc_cleanup.py --apply
    say "${GREEN}Cleanup applied — see ~/quarantine-*/MOVES.tsv.${NC}"
else
    say "${YELLOW}Cleanup was a DRY RUN. Re-run with --apply to perform it.${NC}"
fi

# ── 4b. second-pass junk sweep ────────────────────────────────────────
step "4b/6  Second-pass junk sweep (docs leftovers, browser files)"
python3 tools/cleanup_pass2.py "$HOME/misc" "$HOME/dev/misc" "$HOME/dev/ml" "$HOME/dev" 2>/dev/null | tail -6
if [ "$APPLY" = 1 ]; then
    python3 tools/cleanup_pass2.py "$HOME/misc" "$HOME/dev/misc" "$HOME/dev/ml" "$HOME/dev" --apply
    say "${GREEN}Second-pass junk swept.${NC}"
else
    say "${YELLOW}Second pass was a DRY RUN. Re-run with --apply to perform it.${NC}"
fi

# ── 5. edit-conflict fixer ─────────────────────────────────────────────
step "5/6  Resolving '# Edit conflict' names"
python3 tools/fix_edit_conflicts.py "$HOME/dev" "$HOME/misc" "$HOME/pol" 2>/dev/null | tail -6
if [ "$APPLY" = 1 ]; then
    python3 tools/fix_edit_conflicts.py "$HOME/dev" "$HOME/misc" "$HOME/pol" --apply
    say "${GREEN}Edit-conflict fixes applied.${NC}"
else
    say "${YELLOW}Fixer was a DRY RUN. Re-run with --apply to perform it.${NC}"
fi

# ── 6. nothing auto-runs it ────────────────────────────────────────────
step "6/6  Checking nothing auto-runs the organizer"
RUNNING="$(pgrep -fl organize 2>/dev/null | grep -v pgrep || true)"
if [ -n "$RUNNING" ]; then
    say "${YELLOW}Organizer processes running right now:${NC}"
    say "$RUNNING"
else
    say "No organizer process running."
fi
LA="$(ls "$HOME/Library/LaunchAgents" 2>/dev/null | grep -i organiz || true)"
[ -n "$LA" ] && say "${YELLOW}LaunchAgents found:${NC} $LA" || say "No organizer LaunchAgents."
CRON="$(crontab -l 2>/dev/null | grep -i organiz || true)"
[ -n "$CRON" ] && say "${YELLOW}Cron entries:${NC} $CRON" || say "No organizer cron entries."

say ""
say "${GREEN}All done.${NC} Next time your phone is plugged in: clear its"
say "file_organizer_staging folder (everything in it was already pulled),"
say "or restrict what the phone daemon stages, so the flood stays stopped."
