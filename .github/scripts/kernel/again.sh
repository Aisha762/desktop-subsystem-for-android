#!/usr/bin/env bash
# x_fr33_the_first_program_runs_another_in_new_processes_again_and_again: runs the kernel's first program
# (dsx/kernel/linux/tests/init.S) as the job of the first programs does, many times from the beginning, and
# once with thousands of the processes in which it has a program run. What goes wrong there once in hundreds
# of them ended its run twice, with nobody to say how often it does.
#
#   again.sh <kernel out> <folder to work in> <how many whole runs> <the folder of the built programs>
#
# Each run is made, whatever became of the ones before, so that the number of those that failed says how
# often it is. It goes into the summary of the workflow's run. What is in the environment is as for
# first-run.sh.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$1
work=$2
runs=$3
built=$4
export PROCESSOR_TIME="$work/processor-time.txt"
failed=0
late=0

# run <name> <what looks at what it said> [<archive> <seconds>]
run() {
  local name=$1 looks=$2 said="$work/guest-$1.txt" passed=0
  shift 2
  # Each has its folder from the beginning. The host may not let go of one that a stopped run left.
  rm -rf "$work/shared" "$work/ended" 2> /dev/null || mv "$work/shared" "$work/left-before-$name"
  : > "$said"
  bash "$here/first-run.sh" "$out" "$work/shared" "$work/ended" "$said" "$built" "$@" > "$work/ran.txt" 2>&1 || passed=1
  "$looks" "$said" >> "$work/ran.txt" 2>&1 || passed=1
  late=$((late + $(grep -ac "a page fault of a program's came late" "$said" || true)))
  if [ "$passed" -ne 0 ]; then
    failed=$((failed + 1))
    echo "== run $name failed"
    grep -aE "cannot run|cannot leave|is gone|Kernel panic|init: failed" "$said" || true
    tail -n 5 "$work/ran.txt"
    if [ "$failed" -le 3 ]; then
      tail -n 60 "$said"
    fi
  fi
}

whole() {
  bash "$here/first-program.sh" first "$1" "$work/shared"
}

many() {
  bash "$here/stands-still.sh" "$1"
  grep -a "init: the same with a program run in it took" "$1"
}

began=$SECONDS
for ((number = 1; number <= runs; number++)); do
  run "$number" whole
done
short=$failed
echo "$short of $runs whole runs failed, in $((SECONDS - began)) s"
began=$SECONDS
run many many "$out/first-4000.cpio" 300
result="whole runs of the first program: $short of $runs failed; one with 4000 processes that run a program: $((failed - short)) failed, in $((SECONDS - began)) s; page faults that came late and were dropped, where the build says so: $late"
echo "$result"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  echo "$result" >> "$GITHUB_STEP_SUMMARY"
fi
[ "$failed" -eq 0 ]
