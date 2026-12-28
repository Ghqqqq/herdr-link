#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
udid="${1:?Supply the specific isolated simulator UDID}"
case "$udid" in
    ????????-????-????-????-????????????) ;;
    *) print -u2 'An explicit simulator UDID is required'; exit 1;;
esac
suite="${2:-ui}"
mkdir -p _build/results
out="$PWD/_build/results/$suite-$(date +%Y%m%d-%H%M%S)"
filters=()
case "$suite" in
    unit) filters=(-only-testing:HerdrLinkTests);;
    ui) filters=(-only-testing:HerdrLinkUITests);;
    # The tests that begin with testReal need mac/qa/simhost.zsh. See UITests/TermUITests.swift for the variables.
    terminal) filters=(-only-testing:HerdrLinkUITests/TermUITests);;
    *) print "Unsupported suite";exit 1;;
esac
printf 'Results: %s\n' "$out"
statuscode=0
/usr/bin/xcodebuild -project HerdrLink.xcodeproj -scheme HerdrLink -configuration Debug \
    -destination "platform=iOS Simulator,id=$udid" -derivedDataPath "$PWD/_build/TestsData" \
    -disableAutomaticPackageResolution -parallel-testing-enabled NO -maximum-concurrent-test-simulator-destinations 1 \
    -resultBundlePath "$out.xcresult" "${filters[@]}" test >"$out.log" 2>&1 || statuscode=$?
if [[ -d "$out.xcresult" ]]; then
    /usr/bin/xcrun xcresulttool export attachments --path "$out.xcresult" --output-path "$out.screens" >/dev/null 2>&1 || true
fi
/usr/bin/grep -E 'error:|warning:|passed \(|failed \(|Skipped|skipped \(|TEST (SUCCEEDED|FAILED)|Executed ' "$out.log" |tail -26 || true
exit $statuscode
