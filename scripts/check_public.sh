#!/usr/bin/env bash
# check_public.sh: read-only checks to run before this repository is made
# public, or before a release of a public repository.
#
#   scripts/check_public.sh [--denylist PATH] [--skip-github]
#
# Exit codes: 0 when every check passes; 1 when a check has a hit; 2 when
# the check cannot run or cannot see everything it should: a missing tool,
# a missing or empty denylist, a shallow clone, replace refs or grafts, a
# ref that is not a commit, a git, grep, gitleaks or gh failure, a GitHub
# ref or commit that no local ref reaches, or more GitHub items than one
# query reads. An error is never a pass.
#
# It reads the HEAD tree; the history of every local ref (merge commits as
# their diff against the first parent, root commits included); ref names
# and tag messages; and, through `gh`, the pull requests, reviews, issues,
# comments, commit comments, releases, Actions run titles and branches,
# and the edit history of pull request and issue text and their comments.
# Fetch refs/pull/*/head first: GitHub keeps those commits public after a
# squash merge.
#
# Checks:
#   1. gitleaks on the history and on the tracked files of HEAD;
#   2. authors and taggers are only the noreply identity below, committers
#      that identity or GitHub's own (web merges);
#   3. no Co-authored-by, Assisted-by or Claude-Session trailer, no
#      "generated with/by Claude" footer and no robot emoji;
#   4. no entry of the private denylist (kept outside the repository, one
#      entry per line, matched as text in any case; blank and # lines are
#      ignored);
#   5. no e-mail address, 12-digit account ID or AWS key ID outside short
#      allowlists of invented and documentation values; no IPv4 address
#      outside private, loopback, link-local and documentation ranges; no
#      URL host outside a list of public and example hosts; no host name
#      under .internal, .corp, .intranet, .lan, .localdomain or .home.arpa.
#      A bare host name outside a URL (db1.example-corp.io) is not caught:
#      put such names in the denylist;
#   6. no binary file, file with a binary-type extension (.svg included) or
#      NUL byte, in HEAD or in history, except docs/demo/demo.gif;
#   7. every ref GitHub lists is a local ref at the same commit, and every
#      force-pushed pull request head and Actions run commit is reached
#      from a local ref (GitHub's refs/pull/*/merge test merges excepted).
# Checks 3 to 5 also read the GitHub text. Not checked, and said so when it
# runs: Actions logs and artifacts, the wiki, Discussions, and the edit
# history of reviews, review comments and commit comments.
# It never prints the denylist, only matching lines, with control
# characters removed. --skip-github skips everything that reads GitHub and
# says so; it is for tests and offline runs, not for the check before
# going public.

set -Eeuo pipefail
export LC_ALL=C
# Read the objects GitHub has: a local `git replace` must not swap them.
export GIT_NO_REPLACE_OBJECTS=1

fail_setup() {
    echo "check_public: ERROR: $*" >&2
    exit 2
}
trap 'echo "check_public: ERROR: a command failed (line $LINENO)" >&2; exit 2' ERR

NOREPLY='Saif <75223488+Saif-Saleemi@users.noreply.github.com>'
GITHUB_COMMITTER='GitHub <noreply@github.com>'
ALLOWED_BINARY='docs/demo/demo.gif'
DENYLIST="${HOME}/.config/devops-agent-skills/denylist.txt"
SKIP_GITHUB=0

while (($#)); do
    case "$1" in
        --denylist) [[ $# -ge 2 ]] || fail_setup "--denylist needs a path"; DENYLIST="$2"; shift 2 ;;
        --skip-github) SKIP_GITHUB=1; shift ;;
        -h | --help) sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) fail_setup "unknown argument: $1" ;;
    esac
done

for tool in git grep sed awk sort comm cut tr wc tar env realpath gitleaks; do
    command -v "$tool" >/dev/null 2>&1 || fail_setup "$tool is not installed"
done
# Relative to where the script was started, before the cd below.
DENYLIST="$(realpath -m -- "$DENYLIST")"
ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || fail_setup "not inside a git repository"
cd "$ROOT"
HEAD_SHA="$(git rev-parse --verify -q HEAD)" || fail_setup "the repository has no commits"
[[ "$(git rev-parse --is-shallow-repository)" == false ]] \
    || fail_setup "a shallow clone hides history: run git fetch --unshallow first"
if [[ -n "$(git for-each-ref refs/replace)" || -e "$(git rev-parse --git-path info/grafts)" ]]; then
    fail_setup "replace refs or grafts change what git shows: remove them (git replace -d, info/grafts) first"
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# grep that tells "no match" (1) from an error (2+). -a: a NUL byte in a
# source must not make grep treat it as binary and print nothing.
search() {
    local rc=0
    grep -a "$@" || rc=$?
    ((rc <= 1)) || fail_setup "grep failed ($rc)"
}
# For conditions only: 0 when the pattern is found, 1 when not.
has_match() {
    local rc=0
    grep -a -q "$@" || rc=$?
    ((rc <= 1)) || fail_setup "grep failed ($rc)"
    return "$rc"
}
count_lines() { wc -l <"$1" | tr -d ' '; }

FAILED=0
CHECKS=0
pass() { CHECKS=$((CHECKS + 1)); echo "PASS $1"; }
fail() {
    local hits
    hits="$(count_lines "$2")"
    CHECKS=$((CHECKS + 1)); FAILED=$((FAILED + 1))
    echo "FAIL $1: $hits hit(s)"
    # Control characters (terminal escapes in strangers' text) are dropped;
    # sed -n reads to the end, so no writer dies of SIGPIPE.
    tr -d '\000-\010\013-\037\177' <"$2" | cut -c1-220 | sed -n 's/^/  /; 1,50p'
    if ((hits > 50)); then echo "  ... (first 50 shown)"; fi
}
# PASS or FAIL for $TMP/hits; $2 is the text for PASS.
verdict() { if [[ -s "$TMP/hits" ]]; then fail "$1" "$TMP/hits"; else pass "${2:-$1}"; fi; }

# ------------------------------------------------------------------ denylist
[[ -f "$DENYLIST" ]] || fail_setup "denylist not found: $DENYLIST (create it outside the repository)"
case "$DENYLIST/" in
    "$(realpath "$ROOT")"/*) fail_setup "the denylist must live outside the repository" ;;
esac
# Strip CR (a file edited on Windows), edge spaces, blank and comment lines:
# a blank pattern would match every line.
tr -d '\r' <"$DENYLIST" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
    | awk 'length($0) > 0 && substr($0, 1, 1) != "#"' >"$TMP/deny"
[[ -s "$TMP/deny" ]] || fail_setup "the denylist has no entries (blank and # lines do not count)"

# ------------------------------------------------------------------- refs
# Every ref must lead to a commit: git log --all skips a ref to a blob or a
# tree, and its content would never be read.
git for-each-ref --format='%(objecttype)|%(*objecttype)|%(refname)' >"$TMP/reftypes"
awk -F'|' '{ t = ($1 == "tag") ? $2 : $1; if (t != "commit") print $3 " (" t ")" }' "$TMP/reftypes" >"$TMP/badrefs"
if [[ -s "$TMP/badrefs" ]]; then
    cat "$TMP/badrefs" >&2
    fail_setup "refs that are not commits cannot be read by these checks"
fi

# --------------------------------------------------------------- text sources
# Every source becomes a file of "label: line" lines, so each check greps
# files and never stops a pipe early. NUL bytes become a marker that check 6
# reports (built here, so this file does not contain it).
NUL_MARK="<NUL""BYTE>"
rc=0
git -c core.quotePath=false grep -I -n -e '' "$HEAD_SHA" -- . >"$TMP/head.raw" || rc=$?
((rc <= 1)) || fail_setup "git grep failed ($rc)"
tr '\000' '\001' <"$TMP/head.raw" | sed -e "s/^$HEAD_SHA:/HEAD:/" -e "s/\x01/$NUL_MARK/g" >"$TMP/head.txt"
[[ -s "$TMP/head.txt" ]] || fail_setup "could not read the HEAD tree"
git -c core.quotePath=false log --all --root -p --diff-merges=first-parent --format=fuller \
    --no-decorate --no-color --no-ext-diff --no-textconv >"$TMP/log.raw"
tr '\000' '\001' <"$TMP/log.raw" | sed -e "s/\x01/$NUL_MARK/g" \
    | awk '$1 == "commit" && length($2) == 40 { c = $2 } { print c ": " $0 }' >"$TMP/history.txt"
{
    git for-each-ref --format='ref: %(refname)'
    git for-each-ref refs/tags --format='%(objecttype) %(refname:short)%0a%(contents)' \
        | awk '{ print "tag: " $0 }'
} >"$TMP/refs.txt"
: >"$TMP/github.txt"
SOURCES=("$TMP/head.txt" "$TMP/history.txt" "$TMP/refs.txt" "$TMP/github.txt")

# ------------------------------------------------- 7. GitHub refs and text
if ((SKIP_GITHUB)); then
    echo "SKIPPED remote refs and GitHub text (--skip-github): not a pre-public check"
else
    command -v gh >/dev/null 2>&1 || fail_setup "gh is not installed (or pass --skip-github)"
    origin_url="$(git remote get-url origin 2>/dev/null)" || fail_setup "no origin remote"
    gh auth status >/dev/null 2>&1 || fail_setup "gh is not logged in (run: gh auth login)"
    REPO="$(gh repo view "$origin_url" --json nameWithOwner --jq .nameWithOwner 2>"$TMP/gh.err")" \
        || { cat "$TMP/gh.err" >&2; fail_setup "gh repo view failed"; }
    [[ "$REPO" == */* ]] || fail_setup "gh repo view gave no owner/name: $REPO"
    OWNER="${REPO%%/*}"
    NAME="${REPO#*/}"
    lines='split("\n")[]'
    # gh prints hints on stderr; they are shown only when a call fails.
    gh_run() {  # gh_run DESCRIPTION OUTPUT gh-arguments...: append to OUTPUT
        local what="$1" out="$2"
        shift 2
        gh "$@" >>"$out" 2>"$TMP/gh.err" || { cat "$TMP/gh.err" >&2; fail_setup "gh $what failed"; }
    }
    gh_text() { local what="$1"; shift; gh_run "$what" "$TMP/github.txt" "$@"; }

    # Every ref on GitHub must be a local ref at the same commit, so the
    # history checks reach it. refs/pull/*/merge are GitHub's own test
    # merges of head and base, which are both checked: skipped.
    git ls-remote origin >"$TMP/remote" || fail_setup "git ls-remote origin failed"
    : >"$TMP/hits"
    skipped_merge=0
    while read -r sha ref; do
        case "$ref" in
            HEAD) continue ;;
            refs/pull/*/merge) skipped_merge=$((skipped_merge + 1)); continue ;;
            refs/heads/*) local_ref="refs/remotes/origin/${ref#refs/heads/}" ;;
            *) local_ref="$ref" ;;
        esac
        here="$(git rev-parse --verify -q "$local_ref" 2>/dev/null || true)"
        [[ "$here" == "$sha" ]] || echo "not a local ref at the same commit: $ref $sha (local $local_ref: ${here:-none})" >>"$TMP/hits"
    done <"$TMP/remote"
    if [[ -s "$TMP/hits" ]]; then
        cat "$TMP/hits" >&2
        fail_setup "fetch them first: git fetch origin '+refs/pull/*/head:refs/pull/*/head' '+refs/heads/*:refs/remotes/origin/*' '+refs/tags/*:refs/tags/*'"
    fi

    # Commits GitHub still serves without a ref: pull request heads replaced
    # by a force push, and the commits of Actions runs.
    : >"$TMP/extra"
    gh_run "force-push history" "$TMP/extra" api graphql --paginate -F owner="$OWNER" -F name="$NAME" -f query='
        query($owner: String!, $name: String!, $endCursor: String) {
          repository(owner: $owner, name: $name) {
            pullRequests(first: 50, after: $endCursor) {
              pageInfo { hasNextPage endCursor }
              nodes { number
                timelineItems(itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT], first: 100) { totalCount
                  nodes { ... on HeadRefForcePushedEvent { beforeCommit { oid } afterCommit { oid } } } } } } } }' \
        --jq '.data.repository.pullRequests.nodes[] | .number as $n |
              (if .timelineItems.totalCount > 100 then "check_public-truncated: pr#\($n) force pushes" else empty end),
              (.timelineItems.nodes[] | (.beforeCommit.oid // empty), (.afterCommit.oid // empty) | "pr#\($n) force-pushed " + .)'
    : >"$TMP/runs"
    gh_run "actions runs" "$TMP/runs" api --paginate "repos/$REPO/actions/runs?per_page=100" --jq \
        '.workflow_runs[] | "actions run \(.id) commit \(.head_sha)", "actions run \(.id) title: \(.display_title // "")", "actions run \(.id) branch: \(.head_branch // "")"'
    search -E ' commit [0-9a-f]{40}$' "$TMP/runs" >>"$TMP/extra"
    search -v -E ' commit [0-9a-f]{40}$' "$TMP/runs" >>"$TMP/github.txt"
    git rev-list --all >"$TMP/reachable"
    awk 'NR == FNR { r[$1] = 1; next } /^check_public-truncated: / { print; next } !($NF in r) { print }' \
        "$TMP/reachable" "$TMP/extra" >"$TMP/hits"
    if [[ -s "$TMP/hits" ]]; then
        cat "$TMP/hits" >&2
        fail_setup "commits GitHub serves that no local ref reaches: fetch each into a ref (git fetch origin SHA:refs/keep/SHA) or have GitHub purge them"
    fi
    pass "remote refs ($(count_lines "$TMP/remote") listed, $skipped_merge GitHub test merge(s) skipped; $(count_lines "$TMP/extra") force-push and Actions commit(s) reached)"

    # GitHub text, one "kind#number field: line" per line.
    gh_text "pr list" pr list --state all --limit 1001 --json number,title,body --jq \
        ".[] | .number as \$n | (\"pr#\(\$n) title: \" + .title), ((.body // \"\") | $lines | \"pr#\(\$n) body: \" + .)"
    gh_text "issue list" issue list --state all --limit 1001 --json number,title,body --jq \
        ".[] | .number as \$n | (\"issue#\(\$n) title: \" + .title), ((.body // \"\") | $lines | \"issue#\(\$n) body: \" + .)"
    for kind in pr issue; do
        if (($(search -c -E "^$kind#[0-9]+ title: " "$TMP/github.txt") > 1000)); then
            fail_setup "more than 1000 ${kind}s: check the rest by hand"
        fi
    done
    search -o -E '^pr#[0-9]+ title: ' "$TMP/github.txt" | sed -e 's/^pr#//' -e 's/ title: $//' >"$TMP/prs"
    while read -r n; do
        gh_text "reviews of #$n" api --paginate "repos/$REPO/pulls/$n/reviews" --jq \
            ".[] | (.body // \"\") | $lines | \"pr#$n review: \" + ."
    done <"$TMP/prs"
    gh_text "review comments" api --paginate "repos/$REPO/pulls/comments" --jq \
        ".[] | (.body // \"\") | $lines | \"review comment: \" + ."
    gh_text "issue comments" api --paginate "repos/$REPO/issues/comments" --jq \
        ".[] | (.body // \"\") | $lines | \"issue comment: \" + ."
    gh_text "commit comments" api --paginate "repos/$REPO/comments" --jq \
        ".[] | (.body // \"\") | $lines | \"commit comment: \" + ."
    gh_text "releases" api --paginate "repos/$REPO/releases" --jq \
        ".[] | .tag_name as \$t | (\"release \(\$t) name: \" + (.name // \"\")), ((.body // \"\") | $lines | \"release \(\$t) body: \" + .)"
    # Edit history. Page sizes keep the query under GitHub's node limit;
    # anything they cut off stops the check.
    for kind in pullRequests issues; do
        gh_text "$kind edit history" api graphql --paginate -F owner="$OWNER" -F name="$NAME" -f query="
            query(\$owner: String!, \$name: String!, \$endCursor: String) {
              repository(owner: \$owner, name: \$name) {
                $kind(first: 20, after: \$endCursor) {
                  pageInfo { hasNextPage endCursor }
                  nodes { number
                    userContentEdits(first: 20) { totalCount nodes { diff } }
                    comments(first: 50) { totalCount
                      nodes { userContentEdits(first: 20) { totalCount nodes { diff } } } } } } } }" \
            --jq ".data.repository.$kind.nodes[] | .number as \$n |
                 (if .userContentEdits.totalCount > 20 or .comments.totalCount > 50
                     or ([.comments.nodes[].userContentEdits.totalCount] | any(. > 20))
                  then \"check_public-truncated: $kind#\(\$n)\" else empty end),
                 (((.userContentEdits.nodes[].diff // \"\"), (.comments.nodes[].userContentEdits.nodes[].diff // \"\"))
                  | $lines | \"$kind#\(\$n) edit: \" + .)"
    done
    search '^check_public-truncated: ' "$TMP/github.txt" >"$TMP/truncated"
    if [[ -s "$TMP/truncated" ]]; then
        cat "$TMP/truncated" >&2
        fail_setup "more edits or comments than one query reads; check those items by hand"
    fi
    echo "INFO GitHub text: $(count_lines "$TMP/github.txt") line(s) from $REPO, read by checks 3 to 5"
    echo "INFO not checked: Actions logs and artifacts, the wiki, Discussions, and the edit history of reviews, review comments and commit comments"
fi

# ------------------------------------------------------------- 1. gitleaks
mkdir "$TMP/tree"
git archive "$HEAD_SHA" | tar -x -C "$TMP/tree"
# Always an explicit configuration and ignore file from HEAD, never from the
# working tree or the environment.
leaks_config="$TMP/tree/.gitleaks.toml"
if [[ ! -f "$leaks_config" ]]; then
    leaks_config="$TMP/gitleaks-default.toml"
    printf '[extend]\nuseDefault = true\n' >"$leaks_config"
fi
gitleaks_run() {  # returns 0 when clean, 1 for leaks; any other result stops the check
    local rc=0
    env -u GITLEAKS_CONFIG -u GITLEAKS_CONFIG_TOML NO_COLOR=1 gitleaks "$@" --config "$leaks_config" \
        --gitleaks-ignore-path "$TMP/tree" --redact --no-banner --log-level warn --exit-code 99 \
        >"$TMP/leaks.out" 2>&1 || rc=$?
    # gitleaks exits 1 for its own errors, and 0 after logging some. Its
    # log may be coloured even in a file, so escapes are removed first.
    if ((rc == 99)); then return 1; fi
    sed 's/\x1b\[[0-9;]*m//g' "$TMP/leaks.out" >"$TMP/leaks.plain"
    if ((rc != 0)) || has_match -E '(^|[[:space:]])(ERR|FTL)([[:space:]]|$)' "$TMP/leaks.plain"; then
        cat "$TMP/leaks.out" >&2
        fail_setup "gitleaks failed ($rc)"
    fi
}
: >"$TMP/hits"
gitleaks_run git . || echo "gitleaks git: leaks in history (run: gitleaks git --redact -v)" >>"$TMP/hits"
gitleaks_run dir "$TMP/tree" || echo "gitleaks dir: leaks in the HEAD tree (run: gitleaks dir --redact -v .)" >>"$TMP/hits"
verdict "gitleaks" "gitleaks (history and HEAD)"

# ----------------------------------------------------------- 2. identities
{
    git log --all --format='author: %an <%ae>'
    git log --all --format='committer: %cn <%ce>'
    git for-each-ref refs/tags --format='%(objecttype) %(taggername) %(taggeremail)' \
        | awk '$1 == "tag" { $1 = "tagger:"; print }'
} | sort -u >"$TMP/identities"
search -v -x -F -e "author: $NOREPLY" -e "committer: $NOREPLY" -e "committer: $GITHUB_COMMITTER" \
    -e "tagger: $NOREPLY" "$TMP/identities" >"$TMP/hits"
verdict "identities"

# ---------------------------------------------------------- 3. attribution
# Trailer-shaped only: the words alone appear in this repository's rules.
ROBOT=$'\xf0\x9f\xa4\x96'
ATTRIBUTION='(co-authored-by|assisted-by|claude-session)[[:space:]]*:|generated (with|by)[^[:alnum:]]{0,3}\[?claude'
search -i -h -E -e "$ATTRIBUTION" -e "$ROBOT" "${SOURCES[@]}" >"$TMP/hits"
verdict "attribution"

# ------------------------------------------------------------- 4. denylist
# UTF-8 case folding, so a name with an accent matches in any case.
rc=0
LC_ALL=C.UTF-8 grep -a -i -h -F -f "$TMP/deny" "${SOURCES[@]}" >"$TMP/hits" || rc=$?
((rc <= 1)) || fail_setup "grep failed ($rc)"
verdict "denylist" "denylist ($(count_lines "$TMP/deny") entries)"

# ------------------------------------------------------------- 5. patterns
# Each pattern finds candidate values; an allowlist of invented and
# documentation values removes the expected ones. A hit is shown with the
# start of its source line.
patterns() {
    local name="$1" find="$2" allow="$3"
    search -i -o -n -H -E -e "$find" "${SOURCES[@]}" >"$TMP/cand"
    # "file:line:value": the value is checked against the allowlist, which
    # goes through the environment (awk -v would rewrite its backslashes).
    ALLOW="$allow" NAME="$name" awk '
        { value = $0; sub(/^[^:]*:[0-9]+:/, "", value)
          if (ENVIRON["ALLOW"] != "" && tolower(value) ~ ENVIRON["ALLOW"]) next
          split($0, at, ":"); print ENVIRON["NAME"] "\t" value "\t" at[1] "\t" at[2] }' "$TMP/cand" >>"$TMP/found"
}
url_hosts() {
    search -i -o -n -H -E -e '[a-z][a-z0-9+.-]*://[^/[:space:]"'"'"'<>)`]+' "${SOURCES[@]}" >"$TMP/cand"
    awk 'BEGIN {
            allow = "^(github\\.com|[a-z0-9-]+\\.github\\.com|[a-z0-9-]+\\.github\\.io|githubusercontent\\.com|[a-z0-9.-]+\\.githubusercontent\\.com|" \
                    "code\\.claude\\.com|anthropic\\.com|agentskills\\.io|keepachangelog\\.com|semver\\.org|docs\\.zizmor\\.sh|" \
                    "www\\.checkov\\.io|trivy\\.dev|releases\\.hashicorp\\.com|registry\\.terraform\\.io|" \
                    "([a-z0-9-]+\\.)*example\\.(com|org|net)|[a-z0-9.-]+\\.(example|invalid|test)|localhost|127\\.0\\.0\\.1|" \
                    "example-[a-z0-9-]+|\\.\\.\\.)$" }
        { value = $0; sub(/^[^:]*:[0-9]+:/, "", value); host = tolower(value)
          sub(/^[a-z][a-z0-9+.-]*:\/\//, "", host); sub(/^.*@/, "", host); sub(/:[0-9]*$/, "", host)
          if (host ~ allow) next
          split($0, at, ":"); print "url host\t" host "\t" at[1] "\t" at[2] }' "$TMP/cand" >>"$TMP/found"
}
: >"$TMP/found"
patterns "email" '[[:alnum:]][[:alnum:]._%+-]*@[[:alnum:]-]+(\.[[:alnum:]-]+)*\.[[:alpha:]]{2,}' \
    '^(75223488\+saif-saleemi@users\.noreply\.github\.com|noreply@github\.com|[^@]+@([a-z0-9-]+\.)*(example\.(com|org|net)|[a-z0-9-]+\.(example|invalid|test)))$'
patterns "account id" '\b[0-9]{12}\b' '^123456789012$'
patterns "aws key" '\b(AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|APKA|AROA)[A-Z0-9]{16}\b' 'example$'
patterns "ipv4" '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b' \
    '^(0\.0\.0\.0|10\..*|127\..*|169\.254\..*|192\.168\..*|172\.(1[6-9]|2[0-9]|3[01])\..*|192\.0\.2\..*|198\.51\.100\..*|203\.0\.113\..*)$'
patterns "internal host" '\b[a-z0-9-]+(\.[a-z0-9-]+)*\.(internal|corp|intranet|lan|localdomain|home\.arpa)\b' ''
url_hosts
: >"$TMP/hits"
while IFS=$'\t' read -r name value file line; do
    printf '%s: %s | %s\n' "$name" "$value" "$(sed -n "${line}p" "$file" | cut -c1-140)"
done <"$TMP/found" >>"$TMP/hits"
verdict "patterns" "patterns (e-mail, account ID, AWS key, IPv4, hosts)"

# ------------------------------------------------------------ 6. binaries
BINARY_EXT='\.(png|jpe?g|gif|webp|bmp|ico|svg|pdf|zip|gz|tgz|bz2|xz|7z|tar|jar|war|exe|dll|so|dylib|bin|pyc|class|o|a|woff2?|ttf|otf|mp3|mp4|mov|webm|wasm)$'
git -c core.quotePath=false ls-tree -r -l "$HEAD_SHA" >"$TMP/lstree"
rc=0
git -c core.quotePath=false grep -I -l -e '' "$HEAD_SHA" -- . >"$TMP/textfiles.raw" || rc=$?
((rc <= 1)) || fail_setup "git grep failed ($rc)"
git -c core.quotePath=false log --all --root --diff-merges=first-parent --numstat --format= >"$TMP/numstat"
git -c core.quotePath=false log --all --root --diff-merges=first-parent --name-only --format= >"$TMP/names"
awk '$4 != "0" { sub(/^[^\t]*\t/, ""); print }' "$TMP/lstree" | sort >"$TMP/nonempty"
sed "s/^$HEAD_SHA://" "$TMP/textfiles.raw" | sort >"$TMP/textfiles"
{
    # HEAD: files git sees as binary (no text lines, not empty) ...
    comm -23 "$TMP/nonempty" "$TMP/textfiles" | sed 's/^/HEAD binary: /'
    # ... files with a binary-type name, in HEAD and in history ...
    awk '{ sub(/^[^\t]*\t/, ""); print }' "$TMP/lstree" | search -i -E "$BINARY_EXT" | sed 's/^/HEAD name: /'
    awk -F'\t' '$1 == "-" && $2 == "-" { print "history binary: " $3 }' "$TMP/numstat"
    search -i -E "$BINARY_EXT" "$TMP/names" | sed 's/^/history name: /'
    # ... and NUL bytes in files that git reads as text.
    search -F "$NUL_MARK" "$TMP/head.txt" | awk -F: '{ print "HEAD NUL byte: " $2 }'
    search -F "$NUL_MARK" "$TMP/history.txt" | awk -F': ' '{ print "history NUL byte in commit " $1 }'
} | sort -u | search -v -x -F -e "HEAD binary: $ALLOWED_BINARY" -e "HEAD name: $ALLOWED_BINARY" \
    -e "history binary: $ALLOWED_BINARY" -e "history name: $ALLOWED_BINARY" >"$TMP/hits"
verdict "binaries" "binaries (only $ALLOWED_BINARY allowed)"

echo "check_public: $FAILED of $CHECKS check(s) failed (HEAD ${HEAD_SHA:0:12})"
((FAILED == 0)) || exit 1
exit 0
