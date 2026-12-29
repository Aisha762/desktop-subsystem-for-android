#!/usr/bin/env bash
# x_fr33_a_program_that_runs_itself_again_and_again_goes_on and
# x_fr23_children_in_a_row_have_one_process_of_the_hosts_and_nothing_of_each_other: runs a kernel whose
# first program starts many children one after another (dsx/kernel/linux/tests/children.c), and counts how
# often the next one had the process of a child that ended. It does so without being told to: only
# DSX_PROCESS_AHEAD could turn it off.
#
#   children.sh <kernel out> <file for what it says> <the kernel's program, after what limits its time>...
#
# The kernel's program and that of its guest processes are built with the feature settle-dump: they say
# what became of each process then.
set -euo pipefail
# Git Bash on Windows makes a path of its own of what looks like one, and this one is the guest's.
export MSYS2_ARG_CONV_EXCL="rdinit="
out=$1
said=$2
shift 2

status=0
env -u DSX_PROCESS_AHEAD "$@" --orders --memory 96 --first-files "$out/first.cpio" "$out/vmlinux" "rdinit=/children" < /dev/null > "$said" 2>&1 || status=$?
cat "$said"
bash "$(dirname "$0")/stands-still.sh" "$said"
echo "the kernel's program ended with $status (124: it was still running when its time was up)"
if ! grep -qaF "children: a program ran itself again and again" "$said"; then
  echo "a program that runs itself again and again did not go on" >&2
  exit 1
fi
if [ "$status" -ne 0 ] || ! grep -qaF "children: each child had only what was its own" "$said"; then
  echo "a child had something of another's, or did not run" >&2
  exit 1
fi
# Of 42 the first is not followed by one, five were ended by a signal and six were another user's. A
# maker on another processor may be so fast that its next child begins before the kernel is done with the
# last one: that child has a new process, so there may be fewer.
kept=$(grep -ac "process ahead .*: empty after" "$said" || true)
used=$(grep -ac "process ahead .*: used after" "$said" || true)
echo "$kept processes were kept for a next child, and $used were there for one"
if [ "$kept" -lt 18 ] || [ "$kept" -gt 30 ] || [ "$used" -lt 18 ]; then
  echo "the children did not run in the process of the one before, or one was kept that may not be" >&2
  exit 1
fi
# Each kind of child: of 14, at most 5 leave no process.
awk '
  /children: copies/ || /children: programs without/ { kind++ }
  /children: each child had/ { kind = 0 }
  kind && /process ahead .*: empty after/ { kept[kind]++ }
  END {
    printf "kept: %d of copies, %d of copies that run a program, %d of programs without a copy\n", kept[1], kept[2], kept[3]
    exit kept[1] < 5 || kept[2] < 5 || kept[3] < 5
  }
' "$said" || { echo "one kind of child leaves no process for the next one" >&2; exit 1; }
