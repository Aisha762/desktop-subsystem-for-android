#!/usr/bin/env bash
# x_fr33_the_first_program_runs_another_in_new_processes_again_and_again: runs the kernel's first program
# (dsx/kernel/linux/tests/init.S) up to where it has a program run in new processes, with all that is
# there in its whole run: the disks, the key, the host's program that answers and the one that loses a
# file. Many times from the beginning, and once with many more processes. What goes wrong there once in
# hundreds of them ended a run of the whole program twice, with nobody to say how often it does.
#
#   again.sh <kernel out> <folder to work in> <how many runs from the beginning> <the folder of the built programs>
#
# Each run is made, whatever became of the ones before, so that the number of those that failed says how
# often it is. It goes into the summary of the workflow's run. DATA_KEY is the key of the data's disk, and
# ECHO_PIPE the pipe that the host's program answers at.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$1
work=$2
runs=$3
built=$4
mkdir -p "$work"
failed=0
late=0

# run <name> <archive> <seconds>
run() {
  local said="$work/$1.txt" shared="$work/shared-$1" status=0
  mkdir -p "$shared/inner" "$shared/contents"
  printf 'from the host\n' > "$shared/word.txt"
  head -c 4194304 /dev/zero > "$shared/spare.img"
  cp "$out/disk.erofs" "$out/data.img" "$out/data.cut" "$out/data.longer" "$out/data.broken" "$shared/"
  bash "$here/first-program.sh" cut "$out" "$shared"
  export PEER_ADDRESS="$shared/peer.addr"
  printf '%sdsx\n' "$DATA_KEY" | "$here/timed.sh" "$3" "$built/examples/lose.exe" "$shared" "$built/examples/echo.exe" dsx.test.echo "$built/dsx-process-kernel.exe" --disk-key data --link "echo=$ECHO_PIPE" --folder "shared=$shared" --memory 96 --first-files "$2" "$out/vmlinux" "hosted_disk=system=shared/disk.erofs hosted_disk_writable=spare=shared/spare.img hosted_disk_writable=data=shared/data.img" > "$said" 2>&1 || status=$?
  # A run that was stopped may leave a folder that the host does not let go of.
  rm -rf "$shared" 2> /dev/null || true
  late=$((late + $(grep -ac "a page fault of a program's came late" "$said" || true)))
  if [ "$status" -eq 0 ] && grep -qaF "init: the same with a program run in it took" "$said" && bash "$here/stands-still.sh" "$said"; then
    return
  fi
  failed=$((failed + 1))
  echo "== run $1 ended with $status (124: it was still running when its time was up)"
  grep -aE "cannot run|cannot leave|is gone|Kernel panic|init: failed" "$said" || true
  if [ "$failed" -le 3 ]; then
    tail -n 60 "$said"
  fi
}

began=$SECONDS
for ((number = 1; number <= runs; number++)); do
  run "$number" "$out/first-50.cpio" 60
done
short=$failed
echo "$short of $runs runs from the beginning failed, in $((SECONDS - began)) s"
began=$SECONDS
run many "$out/first-4000.cpio" 300
grep -a "init: the same with a program run in it took" "$work/many.txt" || true
result="the first program with 50 processes that run a program: $short of $runs runs failed; with 4000: $((failed - short)) of 1, in $((SECONDS - began)) s; page faults that came late and were dropped, where the build says so: $late"
echo "$result"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  echo "$result" >> "$GITHUB_STEP_SUMMARY"
fi
[ "$failed" -eq 0 ]
