#!/usr/bin/env bash
# Runs a step of the kernel's test on a Linux host again and again, and counts what went wrong: for a failure
# that shows only now and then.
#
#   many-times.sh <kernel out> <how often> <a folder to make> [first|full|counts]
#
#   first    the kernel's first program, once (the default)
#   full     the same with the guest's data on a volume of the host that is full, all three kernels of it
#   counts   a kernel that has nothing but threads write to pages while their process is copied, 100 times 100
#            copies in each run (dsx/kernel/linux/tests/traced.c)
#
# Run from the dsx/ of the commit in question, with its programs in target/release. linux-guest.sh there does
# each run of the first two, and says whether it is right. It ends well when every run did.
set -uo pipefail
out=$1
often=$2
said=$3
step=${4:-first}
run=$PWD/../.github/scripts/kernel/linux-guest.sh
kernel=$PWD/target/release/dsx-process-kernel

case $step in
first | full | counts) ;;
*)
  echo "no such step: $step" >&2
  exit 2
  ;;
esac
mkdir -p "$said"

# What an earlier run of the step left, which failed in the middle of it or not.
clear_full() {
  if mountpoint -q "$RUNNER_TEMP/full"; then
    sudo umount "$RUNNER_TEMP/full"
  fi
  rm -rf "$RUNNER_TEMP/full" "$RUNNER_TEMP/full.img" "$RUNNER_TEMP/roomy"
}

counts() {
  local status=0
  timeout 600 "$kernel" --memory 96 --first-files "$said/counts.cpio" "$out/vmlinux" \
    "rdinit=/traced -- counts 100" < /dev/null || status=$?
  echo "the kernel's program ended with $status (124: it was still running after ten minutes)"
  [ "$status" -eq 0 ]
}

once() {
  case $step in
  first) bash "$run" first "$out" ;;
  full)
    clear_full
    bash "$run" full "$out"
    ;;
  counts) counts && grep -q -a -F "traced: each word was what its thread wrote" "$said/$at.txt" ;;
  esac
}

if [ "$step" = counts ]; then
  (cd "$out/test-init" && printf 'traced\n' | cpio --quiet -o -H newc -R 0:0) > "$said/counts.cpio" || exit 2
fi
failed=0
for at in $(seq "$often"); do
  if once > "$said/$at.txt" 2>&1; then
    # A page that came too early did no harm, but who has it come is not known.
    came=$(grep -a -c "a page had come at" "$said/$at.txt" || true)
    [ "$came" -eq 0 ] || echo "== run $at was right, and a page came $came times before its address was looked after: $(grep -a -m 1 -o "a page had come at.*" "$said/$at.txt")"
    rm "$said/$at.txt"
  else
    failed=$((failed + 1))
    echo "== run $at failed"
    # Everything that is known of a page without what was written to it.
    grep -a -F "hosted_page: " "$said/$at.txt" || true
    grep -a -E "a page had come at|traced: (a|one|the|\.\.\.) |cannot run a thread|ended by itself|did not take its registers|as it could not|: (there are no addresses|it did not begin|it has not taken)|exitcode=" "$said/$at.txt" |
      grep -a -v "exitcode=0x00000700" | sort | uniq -c | head -n 12 || true
    tail -n 2 "$said/$at.txt"
  fi
done
[ "$step" != full ] || clear_full
echo "${COMMIT:-this commit}, $step: $failed of $often runs failed" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
[ "$failed" -eq 0 ]
