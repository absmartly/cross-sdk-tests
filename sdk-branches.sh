#!/bin/bash
# Single source of truth for per-SDK known-good branches, used by both
# setup-sdks.sh (local runs) and .github/workflows/cross-sdk.yml (CI).
# Edit branches here only — do not duplicate this map elsewhere.
# 2026-11 feature-parity round (cross-sdk-tests#21): every SDK ports from
# javascript-sdk the custom assignment rules (Experiment.assignmentRules), the
# semver_* JSON-expression operators, the javascript-sdk#68 system attributes
# (always-on application/environment in audience/rule evaluation, no app_version)
# and the `X-Agent: absmartly-<lang>-sdk/<version>` request header. Every parity
# PR is merged, so those SDKs are pinned to `main`; java-sdk main also carries
# switchback (java-sdk#15). javascript-sdk main has the same tree as PINNED_COMMIT
# in generate_sdk_round_2026_11_scenarios.py, the reference compute.js records.
# react-sdk, vue2-sdk and vue3-sdk stay on their open PR branches (react-sdk#31,
# vue2-sdk#17, vue3-sdk#13), which carry the wrapper fixes their lanes need.
# The JS-family wrappers (react/vue2/vue3/angular) build javascript-sdk from its
# pin; liquid wraps ruby-sdk. android-sdk has no wrapper.
#
# Holdouts / switchbacks / shared-variable-key round (one consolidated cross-sdk-tests PR):
# every lane that now requires `holdouts`/`holdout_arms` and `switchback` builds its SDK's
# open switchback PR branch (stacked on, or containing, that SDK's holdouts PR). Re-pin each
# to `main` in the change that merges its SDK PR(s), before the branch is deleted, or the
# lane's clone fails:
#   cpp-sdk        main @ 92de015    cpp-sdk 1.3.0 (cpp-sdk#11 merge commit: compressed context fetch, utf8_bytes); not yet tagged.
#   dotnet-sdk     main @ e50fd49    dotnet-sdk 1.6.3 (dotnet-sdk#25 merge commit: gzip/br context fetch, plain-notation
#                                    numeric operands).
#   elixir-sdk     main @ 55487fa    elixir-sdk 1.1.1 (gzip/br context fetch; elixir-sdk#10 merged as 55487fa).
#   flutter-sdk    feat/switchbacks  flutter-sdk#13 (on #11 holdouts)
#   go-sdk         fix/cross-sdk-gaps-2026-12 @ cb324ab  go-sdk#21 head (1.5.0: ReadyError, gzip/br context fetch, on
#                                    1.4.1). Re-pin to its merge commit on main when #21 merges.
#   java-sdk       next/major        java-sdk#27 (2.0.0); the `java` lane runs the 2.x wrapper.
#   javascript-sdk fix/cross-sdk-gaps-2026-12 @ 2d8711d  javascript-sdk#74 head (1.14.2) on main's v1.14.1 release
#                                    (ff23cbf): the java-sdk shared-variable-key rule (javascript-sdk#69), switchback and
#                                    X-Agent absmartly-javascript-sdk/<version>, so the JS-family lanes require
#                                    `sharedVariableKeys` (340-368) and `xAgentHeader`. Re-pin to its merge commit on main
#                                    when #74 merges.
#   php-sdk        main @ 5082bc2    php-sdk#16 (context GET gzip + br) merge commit, tag v1.3.1.
#   python3-sdk    fix/cross-sdk-gaps-2026-12 @ d79d246  python3-sdk#22 (0.5.1: Brotli context fetch) on the
#                                    python3-sdk#18 merge. Re-pin to its merge commit on main when #22 merges.
#   ruby-sdk       main @ 34a757d    ruby-sdk#50 (1.5.1, br on the context fetch) merge commit; on 1.5.0 (tag v1.5.0)
#                                    (4b022af) adds only the dated CHANGELOG.
#   rust-sdk       fix/cross-sdk-gaps-2026-12 @ 620091d  rust-sdk#16 head (0.3.1: opt-in gzip/br context fetch,
#                                    `accept_compressed`, which rust-wrapper enables) on v0.3.0. Re-pin to its merge
#                                    commit on main when #16 merges.
#   swift-sdk      main @ a3d8f05    swift-sdk 2.2.0 (switchbacks #19 merged), tag v2.2.0; the `swift` lane (2.x).
#   java-sdk-v1    v1.10.2 @ 19ecd84  java-sdk 1.10.2 (tag v1.10.2 on main: the java-sdk#30 merge 9d16778, gzip/br context
#                                    fetch, plus the dated CHANGELOG); the `java-v1` lane (1.x line). Carries switchback.
#   swift-sdk-v1   release/1.x @ ce06f74  swift-sdk 1.6.0 (switchbacks #15 merged), tag v1.6.0; the `swift-v1`
#                                    lane (swift-v1-wrapper, cloned from absmartly/swift-sdk) requires holdouts.
# SDK_REVISIONS pins a repo to an exact commit, so a later push to its branch cannot change
# what this commit tests.
# Flutter 2.2.0 compatibility is separate from flutter-sdk 3.x. The v2 checkout pins
# flutter-sdk#12's merge commit on main; do not replace the 3.x lane.
declare -A SDK_REVISIONS=(
  ["flutter-sdk-v2"]="5390f0bb9b6825785c0fc3cf3e783acc6a909dcf"
  ["cpp-sdk"]="92de015675515b29778461a7a57d9f8c95499868"
  ["dotnet-sdk"]="e50fd49bbb7a7348eed922a09acd2deddda15609"
  ["php-sdk"]="5082bc27c4f6a7b84a2530bab3db8e7d0b3aee86"
  ["go-sdk"]="cb324abead5cc47864966b6929073efe66461950"
  ["rust-sdk"]="620091da7457bca5995247a72ebf4c1459cb1a1c"
  ["elixir-sdk"]="55487fa19618f9d21de315b3842aa122332ec50f"
  ["javascript-sdk"]="2d8711d229ec45f0b503bd20216ca127c7b9346f"
  ["swift-sdk-v1"]="ce06f74523cbcd8067f5b80a77395c24c0515ed8"
  ["java-sdk-v1"]="19ecd84da24bd148a26f0d31f51046efdc005d5f"
  ["swift-sdk"]="a3d8f05131f373c2102d13d1f4e8217733b10c32"
  ["ruby-sdk"]="34a757d5a45acfa1dc884b02a8483beead1923f8"
  ["python3-sdk"]="d79d24618fef2d1147bae11c0849fd62432f6e28"
)

# Checkout directories that are not repository names: the directory a wrapper's Dockerfile COPYs, mapped to the
# absmartly/<repo> it is cloned from. Directories not listed are cloned from the repo of the same name.
declare -A SDK_REPO_SOURCES=(
  ["flutter-sdk-v2"]="flutter-sdk"
  ["java-sdk-v1"]="java-sdk"
  ["swift-sdk-v1"]="swift-sdk"
)
declare -A SDK_BRANCHES=(
  ["flutter-sdk-v2"]="main"
  ["angular-sdk"]="main"
  ["cpp-sdk"]="main"
  ["dotnet-sdk"]="main"
  ["elixir-sdk"]="main"
  ["flutter-sdk"]="feat/switchbacks"
  ["go-sdk"]="fix/cross-sdk-gaps-2026-12"
  # java-sdk 2.0 (the open java-sdk next/major -> main PR): the `java` lane runs the 2.x wrapper on
  # next/major until it merges, then on main.
  ["java-sdk"]="next/major"
  # The 1.x line, for the `java-v1` lane (java-v1-wrapper): release/1.x once the owner cuts it, until then the
  # last 1.x tag on main (pinned to its commit in SDK_REVISIONS).
  ["java-sdk-v1"]="v1.10.2"
  ["javascript-sdk"]="fix/cross-sdk-gaps-2026-12"
  ["kotlin-sdk"]="main"
  ["liquid-sdk"]="main"
  ["php-sdk"]="main"
  ["python3-sdk"]="fix/cross-sdk-gaps-2026-12"
  ["react-sdk"]="feat/react-sdk-fixes-and-tests"
  ["ruby-sdk"]="main"
  ["rust-sdk"]="fix/cross-sdk-gaps-2026-12"
  ["scala-sdk"]="main"
  ["swift-sdk"]="main"
  ["swift-sdk-v1"]="release/1.x"
  ["vue2-sdk"]="fix/all-tests-passing"
  ["vue3-sdk"]="fix/jest-config-vue3"
)
