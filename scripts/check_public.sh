#!/usr/bin/env bash
# check_public.sh: read-only checks to run before this repository is made
# public, or before a release of a public repository.
#
#   scripts/check_public.sh [--denylist PATH] [--skip-github]
#
# Exit codes: 0 when every check passes, 1 when any check has a hit, 2 when
# the check itself cannot run (missing tool, missing or empty denylist, a
# git, grep or gh failure). It fails closed: an error is never a pass.
#
# Checks, on the HEAD tree, the whole history of every local ref (fetch
# refs/pull/*/head first, so the commits that pull requests keep public are
# included), ref names and tags, and the repository's GitHub text:
#   1. gitleaks on the history and on the tracked files of HEAD;
#   2. authors and taggers are only the noreply identity below, committers
#      that identity or GitHub's own (web merges);
#   3. no AI attribution trailers or footers;
#   4. no entry of the private denylist (kept outside the repository, one
#      entry per line, matched as text in any case; blank and # lines are
#      ignored);
#   5. no e-mail address, 12-digit account ID, AWS key ID, IPv4 address or
#      host name outside short allowlists of invented and documentation
#      values;
#   6. no binary file in HEAD or in history except docs/demo/demo.gif;
#   7. every ref the GitHub remote lists is a local ref at the same commit
#      (otherwise the checks above cannot see it); GitHub's own
#      refs/pull/*/merge test merges are skipped;
#   8. pull requests, reviews, issues, comments, commit comments, releases
#      and the edit history of PR and issue text, through `gh` (read only),
#      with checks 3 to 5.
# It never prints the denylist, only the lines that match an entry, with
# control characters removed. Merge commits are read as their diff against
# the first parent.
# --skip-github skips checks 7 and 8 and says so; it is meant for tests and
# offline runs, not for the check before going public.

set -Eeuo pipefail
export LC_ALL=C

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

for tool in git grep sed awk sort tar gitleaks; do
    command -v "$tool" >/dev/null 2>&1 || fail_setup "$tool is not installed"
done
ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || fail_setup "not inside a git repository"
cd "$ROOT"
HEAD_SHA="$(git rev-parse --verify HEAD)" || fail_setup "the repository has no commits"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# ------------------------------------------------------------------ denylist
[[ -f "$DENYLIST" ]] || fail_setup "denylist not found: $DENYLIST (create it outside the repository)"
case "$(realpath "$DENYLIST")/" in
    "$(realpath "$ROOT")"/*) fail_setup "the denylist must live outside the repository" ;;
esac
# Strip CR (a file edited on Windows), edge spaces, blank and comment lines:
# a blank pattern would match every line.
tr -d '\r' <"$DENYLIST" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' >"$TMP/deny.raw"
awk 'length($0) > 0 && substr($0, 1, 1) != "#"' "$TMP/deny.raw" >"$TMP/deny"
[[ -s "$TMP/deny" ]] || fail_setup "the denylist has no entries (blank and # lines do not count)"

# --------------------------------------------------------------- text sources
# Every source becomes a file of "label: line" lines, so each check greps
# files and never stops a pipe early.
git grep -I -n -e '' "$HEAD_SHA" -- . | sed "s/^$HEAD_SHA:/HEAD:/" >"$TMP/head.txt" || true
[[ -s "$TMP/head.txt" ]] || fail_setup "could not read the HEAD tree"
git log --all -p --diff-merges=first-parent --format=fuller --no-decorate --no-color --no-ext-diff --no-textconv \
    | awk '$1 == "commit" && length($2) == 40 { c = $2 } { print c ": " $0 }' >"$TMP/history.txt"
git for-each-ref --format='ref: %(refname)' >"$TMP/refs.txt"
git for-each-ref refs/tags --format='%(objecttype) %(refname:short)%0a%(contents)' \
    | awk '{ print "tag: " $0 }' >>"$TMP/refs.txt"
: >"$TMP/github.txt"
SOURCES=("$TMP/head.txt" "$TMP/history.txt" "$TMP/refs.txt" "$TMP/github.txt")

FAILED=0
CHECKS=0
pass() { CHECKS=$((CHECKS + 1)); echo "PASS $1"; }
fail() {
    CHECKS=$((CHECKS + 1)); FAILED=$((FAILED + 1))
    echo "FAIL $1: $(wc -l <"$2" | tr -d ' ') hit(s)"
    # Control characters (terminal escapes in strangers' PR text) are
    # dropped; sed -n reads to the end, so no writer dies of SIGPIPE.
    tr -d '\000-\010\013-\037\177' <"$2" | cut -c1-220 | sed -n 's/^/  /; 1,50p'
    if (($(wc -l <"$2") > 50)); then echo "  ... (first 50 shown)"; fi
}
# grep that tells "no match" (1) from an error (2+).
search() {
    local rc=0
    grep "$@" || rc=$?
    ((rc <= 1)) || fail_setup "grep failed ($rc)"
}

# ------------------------------------------------------------- 1. gitleaks
mkdir "$TMP/tree"
git archive "$HEAD_SHA" | tar -x -C "$TMP/tree"
leaks_config=()
[[ -f "$TMP/tree/.gitleaks.toml" ]] && leaks_config=(--config "$TMP/tree/.gitleaks.toml")
gitleaks_run() {
    local rc=0
    gitleaks "$@" "${leaks_config[@]}" --redact --no-banner --log-level warn --exit-code 1 >"$TMP/leaks.out" 2>&1 || rc=$?
    case $rc in
        0) return 0 ;;
        1) return 1 ;;
        *) cat "$TMP/leaks.out" >&2; fail_setup "gitleaks failed ($rc)" ;;
    esac
}
: >"$TMP/hits"
gitleaks_run git . || echo "gitleaks git: leaks in history (run: gitleaks git --redact -v)" >>"$TMP/hits"
gitleaks_run dir "$TMP/tree" || echo "gitleaks dir: leaks in the HEAD tree (run: gitleaks dir --redact -v .)" >>"$TMP/hits"
if [[ -s "$TMP/hits" ]]; then fail "gitleaks" "$TMP/hits"; else pass "gitleaks (history and HEAD)"; fi

# ----------------------------------------------------------- 2. identities
{
    git log --all --format='author: %an <%ae>'
    git log --all --format='committer: %cn <%ce>'
    git for-each-ref refs/tags --format='%(objecttype) %(taggername) %(taggeremail)' \
        | awk '$1 == "tag" { $1 = "tagger:"; print }'
} | sort -u >"$TMP/identities"
search -v -x -F -e "author: $NOREPLY" -e "committer: $NOREPLY" -e "committer: $GITHUB_COMMITTER" \
    -e "tagger: $NOREPLY" "$TMP/identities" >"$TMP/hits"
if [[ -s "$TMP/hits" ]]; then fail "identities" "$TMP/hits"; else pass "identities"; fi

# ---------------------------------------------------------- 3. attribution
# Trailer-shaped only: the words alone appear in this repository's rules.
ROBOT=$'\xf0\x9f\xa4\x96'
ATTRIBUTION='(co-authored-by|assisted-by|claude-session)[[:space:]]*:|generated (with|by)[^[:alnum:]]{0,3}\[?claude'
search -i -h -E -e "$ATTRIBUTION" -e "$ROBOT" "${SOURCES[@]}" >"$TMP/hits"
if [[ -s "$TMP/hits" ]]; then fail "attribution" "$TMP/hits"; else pass "attribution"; fi

# ------------------------------------------------------------- 4. denylist
search -i -h -F -f "$TMP/deny" "${SOURCES[@]}" >"$TMP/hits"
if [[ -s "$TMP/hits" ]]; then fail "denylist" "$TMP/hits"; else pass "denylist ($(wc -l <"$TMP/deny" | tr -d ' ') entries)"; fi

# ------------------------------------------------------------- 5. patterns
# Each pattern finds candidate values; an allowlist of invented and
# documentation values removes the expected ones. A hit is shown with its
# source line.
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
# Print each finding with the start of its source line.
show_found() {
    local name value file line
    while IFS=$'\t' read -r name value file line; do
        printf '%s: %s | %s\n' "$name" "$value" "$(sed -n "${line}p" "$file" | cut -c1-140)"
    done <"$TMP/found" >>"$TMP/hits"
    : >"$TMP/found"
}
: >"$TMP/hits"
: >"$TMP/found"
patterns "email" '[[:alnum:]][[:alnum:]._%+-]*@[[:alnum:]-]+(\.[[:alnum:]-]+)*\.[[:alpha:]]{2,}' \
    '^(75223488\+saif-saleemi@users\.noreply\.github\.com|noreply@github\.com|[^@]+@([a-z0-9-]+\.)*(example\.(com|org|net)|[a-z0-9-]+\.(example|invalid|test)))$'
patterns "account id" '\b[0-9]{12}\b' '^123456789012$'
patterns "aws key" '\b(AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|APKA|AROA)[A-Z0-9]{16}\b' 'example$'
patterns "ipv4" '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b' \
    '^(0\.0\.0\.0|10\..*|127\..*|169\.254\..*|192\.168\..*|172\.(1[6-9]|2[0-9]|3[01])\..*|192\.0\.2\..*|198\.51\.100\..*|203\.0\.113\..*)$'
patterns "internal host" '\b[a-z0-9-]+(\.[a-z0-9-]+)*\.(internal|corp|intranet|lan|localdomain|home\.arpa)\b' ''
# URL hosts outside the public hosts this repository links to.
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
url_hosts
show_found
if [[ -s "$TMP/hits" ]]; then fail "patterns" "$TMP/hits"; else pass "patterns (e-mail, account ID, AWS key, IPv4, hosts)"; fi

# ------------------------------------------------------------ 6. binaries
BINARY_EXT='\.(png|jpe?g|gif|webp|bmp|ico|svg|pdf|zip|gz|tgz|bz2|xz|7z|tar|jar|war|exe|dll|so|dylib|bin|pyc|class|o|a|woff2?|ttf|otf|mp3|mp4|mov|webm|wasm)$'
{
    # HEAD: files git sees as binary (no text lines, not empty) ...
    git ls-tree -r -l "$HEAD_SHA" | awk '$4 != "0" { sub(/^[^\t]*\t/, ""); print }' | sort >"$TMP/nonempty"
    git grep -I -l -e '' "$HEAD_SHA" -- . | sed "s/^$HEAD_SHA://" | sort >"$TMP/textfiles"
    comm -23 "$TMP/nonempty" "$TMP/textfiles" | sed 's/^/HEAD binary: /'
    # ... and files with a binary-looking name, in HEAD and in history.
    git ls-tree -r --name-only "$HEAD_SHA" | grep -i -E "$BINARY_EXT" | sed 's/^/HEAD name: /' || true
    git log --all --diff-merges=first-parent --numstat --format= | awk -F'\t' '$1 == "-" && $2 == "-" { print "history binary: " $3 }'
    git log --all --diff-merges=first-parent --name-only --format= | grep -i -E "$BINARY_EXT" | sed 's/^/history name: /' || true
} | sort -u | search -v -E -e ": ${ALLOWED_BINARY//./\\.}\$" >"$TMP/hits"
if [[ -s "$TMP/hits" ]]; then fail "binaries" "$TMP/hits"; else pass "binaries (only $ALLOWED_BINARY allowed)"; fi

# ------------------------------------------------------- 7. and 8. GitHub
if ((SKIP_GITHUB)); then
    echo "SKIPPED remote refs and GitHub text (--skip-github): not a pre-public check"
else
    command -v gh >/dev/null 2>&1 || fail_setup "gh is not installed (or pass --skip-github)"
    gh auth status >/dev/null 2>&1 || fail_setup "gh is not logged in (run: gh auth login)"
    git remote get-url origin >/dev/null 2>&1 || fail_setup "no origin remote"

    # 7. every ref on GitHub must be a local ref at the same commit, so that
    # the history checks above reach it. refs/pull/*/head keep the commits
    # of every pull request public, even after a squash merge. GitHub's
    # refs/pull/*/merge are its own test merges of head and base, which are
    # both checked: they are skipped.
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
    pass "remote refs ($(wc -l <"$TMP/remote" | tr -d ' ') listed, all local; $skipped_merge GitHub test merge(s) skipped)"

    # 8. GitHub text, one "kind#number field: line" per line.
    REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner)" || fail_setup "gh repo view failed"
    OWNER="${REPO%%/*}"
    NAME="${REPO#*/}"
    lines='split("\n")[]'
    {
        gh pr list --state all --limit 1000 --json number,title,body,comments,reviews --jq \
            ".[] | .number as \$n | (\"pr#\(\$n) title: \" + .title), ((.body // \"\") | $lines | \"pr#\(\$n) body: \" + .),
             (.comments[]?.body // \"\" | $lines | \"pr#\(\$n) comment: \" + .),
             (.reviews[]?.body // \"\" | $lines | \"pr#\(\$n) review: \" + .)"
        gh issue list --state all --limit 1000 --json number,title,body,comments --jq \
            ".[] | .number as \$n | (\"issue#\(\$n) title: \" + .title), ((.body // \"\") | $lines | \"issue#\(\$n) body: \" + .),
             (.comments[]?.body // \"\" | $lines | \"issue#\(\$n) comment: \" + .)"
        gh api --paginate "repos/$REPO/pulls/comments" --jq \
            ".[] | (.body // \"\") | $lines | \"review comment: \" + ."
        gh api --paginate "repos/$REPO/issues/comments" --jq \
            ".[] | (.body // \"\") | $lines | \"issue comment: \" + ."
        gh api --paginate "repos/$REPO/comments" --jq \
            ".[] | (.body // \"\") | $lines | \"commit comment: \" + ."
        gh api --paginate "repos/$REPO/releases" --jq \
            ".[] | (\"release \(.tag_name) name: \" + (.name // \"\")), ((.body // \"\") | $lines | \"release \(.tag_name) body: \" + .)"
        # Edit history. Page sizes keep the query under GitHub's node limit;
        # anything they cut off is reported, and the check fails closed.
        for kind in pullRequests issues; do
            gh api graphql --paginate -F owner="$OWNER" -F name="$NAME" -f query="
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
    } >"$TMP/github.txt" || fail_setup "reading GitHub text with gh failed"
    search '^check_public-truncated: ' "$TMP/github.txt" >"$TMP/truncated"
    if [[ -s "$TMP/truncated" ]]; then
        cat "$TMP/truncated" >&2
        fail_setup "more edits or comments than one query reads; check those items by hand"
    fi
    echo "INFO GitHub text: $(wc -l <"$TMP/github.txt" | tr -d ' ') line(s) from $REPO, checked by 3 to 5"
    : >"$TMP/hits"
    search -i -h -E -e "$ATTRIBUTION" -e "$ROBOT" "$TMP/github.txt" >>"$TMP/hits"
    search -i -h -F -f "$TMP/deny" "$TMP/github.txt" >>"$TMP/hits"
    SOURCES=("$TMP/github.txt")
    : >"$TMP/found"
    patterns "email" '[[:alnum:]][[:alnum:]._%+-]*@[[:alnum:]-]+(\.[[:alnum:]-]+)*\.[[:alpha:]]{2,}' \
        '^(75223488\+saif-saleemi@users\.noreply\.github\.com|noreply@github\.com|[^@]+@([a-z0-9-]+\.)*(example\.(com|org|net)|[a-z0-9-]+\.(example|invalid|test)))$'
    patterns "account id" '\b[0-9]{12}\b' '^123456789012$'
    patterns "aws key" '\b(AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|APKA|AROA)[A-Z0-9]{16}\b' 'example$'
    patterns "ipv4" '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b' \
        '^(0\.0\.0\.0|10\..*|127\..*|169\.254\..*|192\.168\..*|172\.(1[6-9]|2[0-9]|3[01])\..*|192\.0\.2\..*|198\.51\.100\..*|203\.0\.113\..*)$'
    patterns "internal host" '\b[a-z0-9-]+(\.[a-z0-9-]+)*\.(internal|corp|intranet|lan|localdomain|home\.arpa)\b' ''
    url_hosts
    show_found
    if [[ -s "$TMP/hits" ]]; then fail "GitHub text" "$TMP/hits"; else pass "GitHub text"; fi
fi

echo "check_public: $FAILED of $CHECKS check(s) failed (HEAD ${HEAD_SHA:0:12})"
((FAILED == 0)) || exit 1
exit 0
