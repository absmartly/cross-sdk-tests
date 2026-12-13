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
#   cpp-sdk        fix/cross-sdk-gaps-2026-12 @ cdc6e8b  cpp-sdk#11 (1.3.0: compressed context fetch, utf8_bytes) on the
#                                    released 1.2.0. Re-pin to its merge commit on main when #11 merges.
#   dotnet-sdk     main @ 048ac30    dotnet-sdk 1.6.1 (switchbacks #16 merged), tag v1.6.1.
#   elixir-sdk     main @ 00eb80a    elixir-sdk 1.1.0 (switchbacks #6 merged as 0cd740b), tag v1.1.0.
#   flutter-sdk    feat/switchbacks  flutter-sdk#13 (on #11 holdouts)
#   go-sdk         main @ 693ac79    go-sdk#17 (switchbacks) merge commit, tag v1.4.0.
#   java-sdk       next/major        java-sdk#27 (2.0.0); the `java` lane runs the 2.x wrapper.
#   javascript-sdk main @ 95fe105    javascript-sdk#69 merge commit; it carries the java-sdk shared-variable-key
#                                    rule, so the JS-family lanes require `sharedVariableKeys` (340-368).
#   php-sdk        main @ 7f68f86    php-sdk#13 (switchbacks) merge commit, tag v1.3.0.
#   python3-sdk    main @ f4fa6ec    python3-sdk#18 (switchbacks, on #17 holdouts) merge commit; not yet tagged.
#   ruby-sdk       main @ f0314d8    ruby-sdk#48 (switchbacks additive on released 1.4.0) merge commit; tag v1.5.0
#                                    (4b022af) adds only the dated CHANGELOG.
#   rust-sdk       main @ 85ef025    rust-sdk 0.3.0, tag v0.3.0; switchbacks and holdouts.
#   swift-sdk      main @ a3d8f05    swift-sdk 2.2.0 (switchbacks #19 merged), tag v2.2.0; the `swift` lane (2.x).
#   swift-sdk-v1   release/1.x @ ce06f74  swift-sdk 1.6.0 (switchbacks #15 merged), tag v1.6.0; the `swift-v1`
#                                    lane (swift-v1-wrapper, cloned from absmartly/swift-sdk) requires holdouts.
# SDK_REVISIONS pins a repo to an exact commit, so a later push to its branch cannot change
# what this commit tests.
# Flutter 2.2.0 compatibility is separate from flutter-sdk 3.x. The v2 checkout pins
# flutter-sdk#12's merge commit on main; do not replace the 3.x lane.
declare -A SDK_REVISIONS=(
  ["flutter-sdk-v2"]="5390f0bb9b6825785c0fc3cf3e783acc6a909dcf"
  ["cpp-sdk"]="cdc6e8b5599c0e3ca9f42576a2a2620bb2d2fde7"
  ["dotnet-sdk"]="048ac30e7ce3ea0f5a16e936e3796c7e7b4db7cb"
  ["php-sdk"]="7f68f8625b23f486e576d4e0cbc905d9a7ed68b2"
  ["go-sdk"]="693ac7929efcd9acdb520b222fec051c4a1af4a4"
  ["rust-sdk"]="85ef02527c26099e073a32ef82035d3c71f8438d"
  ["elixir-sdk"]="00eb80ae330d39507696be4ca1a5f21892964f42"
  ["javascript-sdk"]="95fe105b3a1855b2bba37171c2d4cdd212ab8c4f"
  ["swift-sdk-v1"]="ce06f74523cbcd8067f5b80a77395c24c0515ed8"
  ["swift-sdk"]="a3d8f05131f373c2102d13d1f4e8217733b10c32"
  ["ruby-sdk"]="f0314d8a8277a67fdf62ae85957de3ddca021552"
  ["python3-sdk"]="f4fa6ec062c4475e72e0c749aa8d8151e4c3d67f"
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
  ["cpp-sdk"]="fix/cross-sdk-gaps-2026-12"
  ["dotnet-sdk"]="main"
  ["elixir-sdk"]="main"
  ["flutter-sdk"]="feat/switchbacks"
  ["go-sdk"]="main"
  # java-sdk 2.0 (the open java-sdk next/major -> main PR): the `java` lane runs the 2.x wrapper on
  # next/major until it merges, then on main.
  ["java-sdk"]="next/major"
  # The 1.x line, for the `java-v1` lane (java-v1-wrapper): release/1.x once the owner cuts it, until then the
  # last 1.x tag. v1.9.0 predates switchback (on main since java-sdk#15), so java-v1 lists it as unsupported.
  ["java-sdk-v1"]="v1.9.0"
  ["javascript-sdk"]="main"
  ["kotlin-sdk"]="main"
  ["liquid-sdk"]="main"
  ["php-sdk"]="main"
  ["python3-sdk"]="main"
  ["react-sdk"]="feat/react-sdk-fixes-and-tests"
  ["ruby-sdk"]="main"
  ["rust-sdk"]="main"
  ["scala-sdk"]="main"
  ["swift-sdk"]="main"
  ["swift-sdk-v1"]="release/1.x"
  ["vue2-sdk"]="fix/all-tests-passing"
  ["vue3-sdk"]="fix/jest-config-vue3"
)
