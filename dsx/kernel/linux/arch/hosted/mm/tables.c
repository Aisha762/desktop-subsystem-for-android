// SPDX-License-Identifier: GPL-2.0-only OR Apache-2.0
/*
 * Page tables that say nothing but where pages of files are go when nobody looks at the guest (let_go.c).
 *
 * A page table is a page of the kernel's memory for each 2 MiB in which a program has something. One of a
 * file's pages alone holds nothing that is not known otherwise: a page that is touched again is found in
 * its file, and the table is made again with it. Linux frees such a table only with the mapping, or with
 * the file's last page, and a program that sleeps keeps both.
 *
 * Only a table that goes as a whole is worth the faults that follow. So one is left alone when a mapping
 * in its 2 MiB has, or may have, anything of the program's own, is locked, or is a driver's. A page that a
 * program changes meanwhile stays, and its table with it.
 *
 * No process is woken for it. It finds what was taken from it in its queue before its code goes on.
 */

#include <linux/dax.h>
#include <linux/ktime.h>
#include <linux/mm.h>
#include <linux/mmap_lock.h>
#include <linux/pgtable.h>
#include <linux/pid.h>
#include <linux/pid_namespace.h>
#include <linux/printk.h>
#include <linux/rcupdate.h>
#include <linux/sched/mm.h>
#include <linux/userfaultfd_k.h>

#include <asm/report.h>
#include <asm/tlb.h>

#include "../../../mm/internal.h"

/* Whether each page of `vma` is one of its file, and comes from there when it is touched again. */
static bool comes_again(struct vm_area_struct *vma)
{
	if (!vma->vm_file || !vma->vm_ops || vma->anon_vma || userfaultfd_armed(vma))
		return false;
	if (vma->vm_flags & (VM_LOCKED | VM_SPECIAL | VM_HUGETLB))
		return false;
	/* Only what has its pages in the cache of a file brings those around the one that was touched. */
	return vma_is_dax(vma) || vma->vm_ops->map_pages;
}

/* Lets the table of the 2 MiB at `from` go, and says whether it did. With the lock of the address space. */
static bool table_goes(struct mm_struct *mm, unsigned long from)
{
	/* What a program changed stays. */
	struct zap_details details = { .even_cows = false };
	unsigned long end = from + PMD_SIZE;
	pmd_t *pmd = mm_find_pmd(mm, from);
	struct vm_area_struct *vma;
	struct mmu_gather tlb;
	struct vma_iterator at;
	bool went;

	/* A huge page has no table. */
	if (!pmd || pmd_none(pmdp_get_lockless(pmd)) || pmd_leaf(pmdp_get_lockless(pmd)))
		return false;
	vma_iter_init(&at, mm, from);
	for_each_vma_range(at, vma, end)
		if (!comes_again(vma))
			return false;
	tlb_gather_mmu(&tlb, mm);
	vma_iter_init(&at, mm, from);
	for_each_vma_range(at, vma, end) {
		unsigned long first = max(vma->vm_start, from);

		zap_page_range_single_batched(&tlb, vma, first, min(vma->vm_end, end) - first, &details);
	}
	/* It looks once more, with the locks of the table, whether nothing is in it. */
	try_to_free_pte(mm, pmd, from, &tlb);
	went = pmd_none(pmdp_get_lockless(pmd));
	tlb_finish_mmu(&tlb);
	return went;
}

unsigned long hosted_tables_of(struct mm_struct *mm)
{
	unsigned long from = 0, gone = 0;
	struct vm_area_struct *vma;

	/* A driver of the host's may hold pages that this kernel knows nothing of. */
	if (READ_ONCE(mm->context.device_holds))
		return 0;
	/* Who has it does something now. The next word finds what is left. */
	if (!mmap_read_trylock(mm))
		return 0;
	while ((vma = find_vma(mm, from))) {
		if (comes_again(vma)) {
			from = max(from, vma->vm_start & PMD_MASK);
			gone += table_goes(mm, from);
			from += PMD_SIZE;
		} else {
			/* Nor can the table that its end is in go. */
			from = ALIGN(vma->vm_end, PMD_SIZE);
		}
		cond_resched();
	}
	mmap_read_unlock(mm);
	return gone;
}

void hosted_tables_let_go(void)
{
	unsigned long gone = 0, processes = 0;
	u64 start = ktime_get_ns();
	int number;

	for (number = 1;; number++) {
		struct task_struct *task;
		struct mm_struct *mm = NULL;
		struct pid *pid;

		rcu_read_lock();
		pid = find_ge_pid(number, &init_pid_ns);
		if (!pid) {
			rcu_read_unlock();
			break;
		}
		number = pid_nr(pid);
		task = pid_task(pid, PIDTYPE_TGID);
		if (task)
			get_task_struct(task);
		rcu_read_unlock();
		if (task) {
			mm = get_task_mm(task);
			put_task_struct(task);
		}
		if (mm) {
			gone += hosted_tables_of(mm);
			processes++;
			/* The last of a space may go here, which takes long. */
			mmput_async(mm);
		}
		cond_resched();
	}
	/* Whoever still read one is done then, and it is free. */
	if (gone)
		rcu_barrier();
	pr_info("hosted_tables: nobody looks: %lu page tables of files alone went, of %lu processes, in %llu us\n",
		gone, processes, (ktime_get_ns() - start) / NSEC_PER_USEC);
}
